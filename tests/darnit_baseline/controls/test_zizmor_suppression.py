"""Regression tests for issue #929: audited repositories must not suppress zizmor findings.

Covers all three suppression mechanisms reported in #929:
1. Repository zizmor configuration files (``.github/zizmor.yml``, ``zizmor.yml``).
2. Inline suppression comments (``# zizmor: ignore[...]``).
3. Listing committed workflows or actions in ``.gitignore`` (``git add -f``).

Also tests untracked gitignored exclusions, action-definition scoping,
complete file enumeration beyond step-0's evidence cap, literal/adversarial
filenames (leading ``-`` and ``$OWNER``/``$REPO``/``$BRANCH``/``$PATH``),
non-git directory fallback, and broken-git error containment.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from darnit.config import load_framework_config
from darnit.config.control_loader import control_from_framework
from darnit.remediation import git_state
from darnit.sieve import builtin_handlers
from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus, reset_sieve_handler_registry
from darnit.sieve.models import CheckContext, ControlSpec, SieveResult
from darnit.sieve.orchestrator import SieveOrchestrator
from darnit_baseline.github_workflows import (
    NO_WORKFLOWS_MESSAGE,
    NO_WORKFLOWS_OR_ACTIONS_MESSAGE,
    _list_git_paths,
    collect_workflow_inputs,
    github_workflows_present_handler,
    zizmor_audit_handler,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
BASELINE_TOML = REPO_ROOT / "packages/darnit-baseline/src/darnit_baseline/openssf-baseline.toml"
CONTROLS = ("OSPS-BR-01.01", "OSPS-AC-04.02")
FINDING_BY_CONTROL = {
    "OSPS-BR-01.01": "template-injection",
    "OSPS-AC-04.02": "excessive-permissions",
}
_GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

VULNERABLE_WORKFLOW = (
    "name: ci\n"
    "on: pull_request_target\n"
    "jobs:\n"
    "  a:\n"
    "    runs-on: ubuntu-latest\n"
    "    permissions: write-all\n"
    "    steps:\n"
    '      - run: echo "${{ github.event.pull_request.title }}"\n'
)
INLINE_IGNORED_WORKFLOW = (
    "name: ci\n"
    "on: pull_request_target\n"
    "jobs:\n"
    "  a:\n"
    "    runs-on: ubuntu-latest\n"
    "    permissions: write-all # zizmor: ignore[excessive-permissions]\n"
    "    steps:\n"
    '      - run: echo "${{ github.event.pull_request.title }}" # zizmor: ignore[template-injection]\n'
)
CLEAN_WORKFLOW = (
    "name: safe\n"
    "on: push\n"
    "permissions: read-all\n"
    "jobs:\n"
    "  build:\n"
    "    runs-on: ubuntu-latest\n"
    "    steps:\n"
    "      - run: echo ok\n"
)
VULNERABLE_ACTION = (
    "name: greet\n"
    "runs:\n"
    "  using: composite\n"
    "  steps:\n"
    '    - run: echo "${{ github.event.pull_request.title }}"\n'
    "      shell: bash\n"
)
ZIZMOR_DISABLE_CONFIG = (
    "rules:\n  template-injection:\n    disable: true\n  excessive-permissions:\n    disable: true\n"
)


@pytest.fixture(autouse=True)
def _baseline_handlers() -> None:
    reset_sieve_handler_registry()
    from darnit.core.discovery import get_implementation

    impl = get_implementation("openssf-baseline")
    assert impl is not None
    impl.register_handlers()


def _shipped(control_id: str) -> ControlSpec:
    framework = load_framework_config(BASELINE_TOML)
    return control_from_framework(
        control_id, framework.controls[control_id].model_copy(deep=True), framework=framework.metadata.name
    )


def _verify(
    control_id: str,
    repo: Path,
    *,
    owner: str = "example-org",
    repo_name: str = "example",
) -> SieveResult:
    context = CheckContext(
        owner=owner,
        repo=repo_name,
        local_path=str(repo),
        default_branch="main",
        control_id=control_id,
    )
    return SieveOrchestrator(stop_on_llm=False).verify(_shipped(control_id), context)


def _run_git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        env={**os.environ, **_GIT_ENV},
    )


def _init_git_repo(repo: Path, files: dict[str, str], *, force_add: list[str] | None = None) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _run_git(repo, "-c", "init.defaultBranch=main", "init", "-q")
    _run_git(repo, "add", ".")
    if force_add:
        _run_git(repo, "add", "-f", "--", *force_add)
    _run_git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-q",
        "--no-gpg-sign",
        "-m",
        "init",
    )
    return repo


def _record_zizmor_calls(
    monkeypatch: pytest.MonkeyPatch,
    *,
    stdout: str = "[]",
    exit_code: int = 0,
) -> list[list[str]]:
    """Intercept ``zizmor`` calls via ``builtin_handlers.subprocess.run`` and record commands."""
    calls: list[list[str]] = []
    real_run = subprocess.run

    def run(cmd: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "zizmor":
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, exit_code, stdout=stdout, stderr="")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(builtin_handlers.subprocess, "run", run)
    return calls


def _zizmor_targets(cmd: list[str]) -> list[str]:
    assert "--" in cmd, f"expected '--' separator before file targets in {cmd!r}"
    return cmd[cmd.index("--") + 1 :]


@pytest.mark.unit
class TestZizmorSuppressionUnit:
    @pytest.mark.parametrize("control_id", CONTROLS)
    @pytest.mark.parametrize("config_path", [".github/zizmor.yml", "zizmor.yml"])
    def test_repo_config_suppression_ignored(
        self, control_id: str, config_path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {
                ".github/workflows/ci.yml": VULNERABLE_WORKFLOW,
                config_path: ZIZMOR_DISABLE_CONFIG,
            },
        )
        calls = _record_zizmor_calls(
            monkeypatch,
            stdout=json.dumps([{"ident": FINDING_BY_CONTROL[control_id]}]),
            exit_code=14,
        )

        result = _verify(control_id, repo)

        assert (result.status, result.concluded_by, result.resolving_pass_index) == ("FAIL", "zizmor_audit", 1)
        assert len(calls) == 1
        cmd = calls[0]
        assert "--no-config" in cmd
        assert "--no-ignores" in cmd
        assert "$PATH" not in cmd
        assert _zizmor_targets(cmd) == [".github/workflows/ci.yml"]

    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_inline_ignore_comments_ignored(
        self, control_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {".github/workflows/ci.yml": INLINE_IGNORED_WORKFLOW},
        )
        calls = _record_zizmor_calls(
            monkeypatch,
            stdout=json.dumps([{"ident": FINDING_BY_CONTROL[control_id]}]),
            exit_code=14,
        )

        result = _verify(control_id, repo)

        assert (result.status, result.concluded_by, result.resolving_pass_index) == ("FAIL", "zizmor_audit", 1)
        assert len(calls) == 1
        assert "--no-config" in calls[0]
        assert "--no-ignores" in calls[0]
        assert _zizmor_targets(calls[0]) == [".github/workflows/ci.yml"]

    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_gitignored_committed_workflow_included_alongside_clean_sibling(
        self, control_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {
                ".gitignore": ".github/workflows/ci.yml\n",
                ".github/workflows/ci.yml": VULNERABLE_WORKFLOW,
                ".github/workflows/safe.yml": CLEAN_WORKFLOW,
            },
            force_add=[".github/workflows/ci.yml"],
        )
        calls = _record_zizmor_calls(
            monkeypatch,
            stdout=json.dumps([{"ident": FINDING_BY_CONTROL[control_id]}]),
            exit_code=14,
        )

        result = _verify(control_id, repo)

        assert (result.status, result.concluded_by, result.resolving_pass_index) == ("FAIL", "zizmor_audit", 1)
        assert len(calls) == 1
        assert _zizmor_targets(calls[0]) == [".github/workflows/ci.yml", ".github/workflows/safe.yml"]

    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_untracked_gitignored_workflow_is_excluded(
        self, control_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {
                ".gitignore": ".github/workflows/scratch.yml\n",
                ".github/workflows/safe.yml": CLEAN_WORKFLOW,
            },
        )
        (repo / ".github" / "workflows" / "scratch.yml").write_text(VULNERABLE_WORKFLOW, encoding="utf-8")
        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify(control_id, repo)

        assert (result.status, result.concluded_by, result.resolving_pass_index) == ("PASS", "zizmor_audit", 1)
        assert len(calls) == 1
        assert _zizmor_targets(calls[0]) == [".github/workflows/safe.yml"]

    @pytest.mark.parametrize(
        ("control_id", "expected_message"),
        [
            ("OSPS-BR-01.01", NO_WORKFLOWS_OR_ACTIONS_MESSAGE),
            ("OSPS-AC-04.02", NO_WORKFLOWS_MESSAGE),
        ],
    )
    def test_only_untracked_gitignored_workflow_warns_without_running_zizmor(
        self, control_id: str, expected_message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {".gitignore": ".github/workflows/scratch.yml\n"},
        )
        (repo / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
        (repo / ".github" / "workflows" / "scratch.yml").write_text(VULNERABLE_WORKFLOW, encoding="utf-8")
        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify(control_id, repo)

        assert (result.status, result.message, result.concluded_by) == (
            "WARN",
            expected_message,
            "github_workflows_present",
        )
        assert calls == []

    def test_action_definitions_included_for_br_01_01_and_excluded_for_ac_04_02(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {
                ".gitignore": "action.yml\n",
                ".github/workflows/ci.yml": CLEAN_WORKFLOW,
                "action.yml": VULNERABLE_ACTION,
                ".github/actions/setup/action.yaml": VULNERABLE_ACTION,
            },
            force_add=["action.yml"],
        )
        calls = _record_zizmor_calls(
            monkeypatch,
            stdout=json.dumps([{"ident": "template-injection"}]),
            exit_code=13,
        )

        br_result = _verify("OSPS-BR-01.01", repo)
        assert (br_result.status, br_result.concluded_by) == ("FAIL", "zizmor_audit")
        assert _zizmor_targets(calls[0]) == [
            ".github/workflows/ci.yml",
            ".github/actions/setup/action.yaml",
            "action.yml",
        ]

        calls.clear()
        ac_result = _verify("OSPS-AC-04.02", repo)
        assert (ac_result.status, ac_result.concluded_by) == ("PASS", "zizmor_audit")
        assert _zizmor_targets(calls[0]) == [".github/workflows/ci.yml"]

    def test_excludes_non_yaml_nested_deleted_and_escaping_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        outside = tmp_path / "outside.yml"
        outside.write_text(VULNERABLE_WORKFLOW, encoding="utf-8")
        repo = _init_git_repo(
            tmp_path / "repo",
            {
                ".github/workflows/ci.yml": CLEAN_WORKFLOW,
                ".github/workflows/README.md": "docs\n",
                ".github/workflows/archive/old.yml": VULNERABLE_WORKFLOW,
                ".github/workflows/deleted.yml": VULNERABLE_WORKFLOW,
            },
        )
        (repo / ".github" / "workflows" / "deleted.yml").unlink()
        try:
            os.symlink(outside, repo / ".github" / "workflows" / "escape.yml")
        except (OSError, NotImplementedError):
            pass

        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify("OSPS-BR-01.01", repo)

        assert result.status == "PASS"
        assert _zizmor_targets(calls[0]) == [".github/workflows/ci.yml"]

    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_adversarial_dash_and_placeholder_filenames_passed_literally(
        self, control_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {
                ".github/workflows/-flag.yml": VULNERABLE_WORKFLOW,
                ".github/workflows/$PATH.yml": VULNERABLE_WORKFLOW,
                ".github/workflows/$REPO.yml": VULNERABLE_WORKFLOW,
                ".github/workflows/$OWNER.yml": VULNERABLE_WORKFLOW,
                ".github/workflows/$BRANCH.yml": VULNERABLE_WORKFLOW,
                ".github/workflows/my workflow café.yml": VULNERABLE_WORKFLOW,
            },
        )
        calls = _record_zizmor_calls(
            monkeypatch,
            stdout=json.dumps([{"ident": FINDING_BY_CONTROL[control_id]}]),
            exit_code=14,
        )

        # Empty owner/repo must not trigger _unknown_repository on literal $OWNER/$REPO filenames.
        result = _verify(control_id, repo, owner="", repo_name="")

        assert (result.status, result.concluded_by) == ("FAIL", "zizmor_audit")
        assert len(calls) == 1
        assert _zizmor_targets(calls[0]) == [
            ".github/workflows/$BRANCH.yml",
            ".github/workflows/$OWNER.yml",
            ".github/workflows/$PATH.yml",
            ".github/workflows/$REPO.yml",
            ".github/workflows/-flag.yml",
            ".github/workflows/my workflow café.yml",
        ]

    @pytest.mark.skipif(os.sep != "/", reason="POSIX allows backslashes inside filenames")
    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_posix_backslash_workflow_and_action_not_dropped(
        self, control_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {
                ".github/workflows/safe.yml": CLEAN_WORKFLOW,
                ".github/workflows/evil\\ci.yml": VULNERABLE_WORKFLOW,
                "dir\\sub/action.yml": VULNERABLE_ACTION,
            },
        )
        calls = _record_zizmor_calls(
            monkeypatch,
            stdout=json.dumps([{"ident": FINDING_BY_CONTROL[control_id]}]),
            exit_code=14,
        )

        result = _verify(control_id, repo)

        assert (result.status, result.concluded_by) == ("FAIL", "zizmor_audit")
        expected = [".github/workflows/evil\\ci.yml", ".github/workflows/safe.yml"]
        if control_id == "OSPS-BR-01.01":
            expected.append("dir\\sub/action.yml")
        assert _zizmor_targets(calls[0]) == expected

    def test_zizmor_config_and_empty_zizmor_token_stripped_from_child_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ZIZMOR_CONFIG", "/tmp/nonexistent-zizmor.yml")
        monkeypatch.setenv("ZIZMOR_GITHUB_TOKEN", "")
        repo = _init_git_repo(
            tmp_path / "repo",
            {".github/workflows/ci.yml": CLEAN_WORKFLOW},
        )
        seen_envs: list[dict[str, str]] = []
        real_run = subprocess.run

        def run(cmd: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
            if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "zizmor":
                seen_envs.append(dict(kwargs.get("env") or {}))
                return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")
            return real_run(cmd, *args, **kwargs)

        monkeypatch.setattr(builtin_handlers.subprocess, "run", run)

        result = _verify("OSPS-BR-01.01", repo)

        assert result.status == "PASS"
        assert len(seen_envs) == 1
        assert "ZIZMOR_CONFIG" not in seen_envs[0]
        assert "ZIZMOR_GITHUB_TOKEN" not in seen_envs[0]
        assert os.environ["ZIZMOR_CONFIG"] == "/tmp/nonexistent-zizmor.yml"
        assert os.environ["ZIZMOR_GITHUB_TOKEN"] == ""

    def test_skipped_outside_repository_recorded_by_zizmor_audit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        outside = _init_git_repo(tmp_path / "outside", {"action.yml": VULNERABLE_ACTION})
        repo = _init_git_repo(
            tmp_path / "repo",
            {".github/workflows/ci.yml": CLEAN_WORKFLOW},
        )
        try:
            os.symlink(outside / "action.yml", repo / "action.yml")
        except (OSError, NotImplementedError):
            pytest.skip("symbolic links are not available")
        _run_git(repo, "add", "action.yml")
        _run_git(repo, "-c", "user.name=t", "-c", "user.email=t@e.com", "commit", "-q", "--no-gpg-sign", "-m", "sym")
        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify("OSPS-BR-01.01", repo)

        assert result.status == "PASS"
        assert _zizmor_targets(calls[0]) == [".github/workflows/ci.yml"]
        assert result.pass_history[1].result.evidence["skipped_outside_repository"] == ["action.yml"]

    def test_symlinked_workflows_dir_outside_repository_recorded_and_warns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        outside_wf = tmp_path / "outside_wf"
        outside_wf.mkdir()
        (outside_wf / "ci.yml").write_text(VULNERABLE_WORKFLOW, encoding="utf-8")
        repo = tmp_path / "plain"
        (repo / ".github").mkdir(parents=True)
        try:
            os.symlink(outside_wf, repo / ".github" / "workflows")
        except (OSError, NotImplementedError):
            pytest.skip("symbolic links are not available")
        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify("OSPS-AC-04.02", repo)

        assert (result.status, result.concluded_by) == ("WARN", "github_workflows_present")
        assert result.pass_history[0].result.evidence["skipped_outside_repository"] == [".github/workflows"]
        assert calls == []

    def test_symlinked_workflows_dir_outside_git_repository_recorded_and_warns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        outside_wf = tmp_path / "outside_wf"
        outside_wf.mkdir()
        (outside_wf / "ci.yml").write_text(VULNERABLE_WORKFLOW, encoding="utf-8")
        repo = _init_git_repo(tmp_path / "repo", {"README.md": "hi\n"})
        (repo / ".github").mkdir()
        try:
            os.symlink(outside_wf, repo / ".github" / "workflows")
        except (OSError, NotImplementedError):
            pytest.skip("symbolic links are not available")
        _run_git(repo, "add", ".github/workflows")
        _run_git(repo, "-c", "user.name=t", "-c", "user.email=t@e.com", "commit", "-q", "--no-gpg-sign", "-m", "sym")
        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify("OSPS-AC-04.02", repo)

        assert (result.status, result.concluded_by) == ("WARN", "github_workflows_present")
        assert result.pass_history[0].result.evidence["skipped_outside_repository"] == [".github/workflows"]
        assert calls == []

    @pytest.mark.parametrize("exit_code", [0, 14])
    @pytest.mark.parametrize("has_config", [False, True])
    def test_standalone_empty_targets_do_not_run_zizmor(
        self, exit_code: int, has_config: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        if has_config:
            monkeypatch.setenv("ZIZMOR_CONFIG", "/tmp/nonexistent.yml")
        else:
            monkeypatch.delenv("ZIZMOR_CONFIG", raising=False)
        repo = _init_git_repo(
            tmp_path / "repo",
            {".github/dependabot.yml": "version: 2\n"},
        )
        calls = _record_zizmor_calls(monkeypatch, exit_code=exit_code)
        ctx = HandlerContext(
            local_path=str(repo), owner="o", repo="r", default_branch="main", control_id="OSPS-AC-04.02"
        )

        res = zizmor_audit_handler({"pass_exit_codes": [0], "fail_exit_codes": [14], "output_format": "json"}, ctx)

        assert res.status == HandlerResultStatus.INCONCLUSIVE
        assert res.error_class == "unexpected_exit"
        assert not calls

    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_inspection_error_reports_incomplete_audit(
        self, control_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        unreadable = ".github/workflows/unreadable.yml"
        repo = _init_git_repo(
            tmp_path / "repo", {unreadable: CLEAN_WORKFLOW, ".github/workflows/ci.yml": CLEAN_WORKFLOW}
        )
        original_stat = os.stat

        def stat_path(path, *args, **kwargs):
            if path == str(repo / unreadable):
                raise PermissionError("cannot inspect workflow")
            return original_stat(path, *args, **kwargs)

        monkeypatch.setattr(os, "stat", stat_path)
        calls = _record_zizmor_calls(monkeypatch)
        result = _verify(control_id, repo)

        assert (result.status, result.error_class) == ("ERROR", "unexpected_exit")
        assert "cannot inspect workflow" in result.message
        assert not calls

    def test_invalid_git_marker_prevents_filesystem_fallback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / ".git").touch()

        def is_git_work_tree(root, *args):
            return subprocess.CompletedProcess(args, 128, stdout="", stderr="fatal: not a git repository")

        monkeypatch.setattr(git_state, "run_git", is_git_work_tree)
        calls = _record_zizmor_calls(monkeypatch)
        result = _verify("OSPS-AC-04.02", tmp_path)

        assert (result.status, result.error_class) == ("ERROR", "unexpected_exit")
        assert not calls

    @pytest.mark.parametrize("denied", [".git", ".git/HEAD", ".git/config"])
    def test_inaccessible_git_marker_prevents_filesystem_fallback(
        self, denied: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / ".git").mkdir()
        denied_path = tmp_path / denied
        real_lstat = os.lstat

        def inspect_path(path, *args, **kwargs):
            if path == str(denied_path):
                raise PermissionError("cannot inspect Git metadata")
            return real_lstat(path, *args, **kwargs)

        def git_probe(root, *args):
            return subprocess.CompletedProcess(args, 128, stdout="", stderr="fatal: not a git repository")

        monkeypatch.setattr(os, "lstat", inspect_path)
        monkeypatch.setattr(git_state, "run_git", git_probe)
        calls = _record_zizmor_calls(monkeypatch)
        result = _verify("OSPS-AC-04.02", tmp_path)

        assert (result.status, result.error_class) == ("ERROR", "unexpected_exit")
        assert "cannot inspect Git metadata" in result.message
        assert not calls

    def test_literal_exec_returns_error_on_launch_permission_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        workflow = tmp_path / ".github" / "workflows" / "ci.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text(CLEAN_WORKFLOW, encoding="utf-8")
        real_run = subprocess.run

        def fail_launch(command, **kwargs):
            if command[0] == "zizmor":
                raise PermissionError("cannot launch zizmor")
            return real_run(command, **kwargs)

        monkeypatch.setattr(subprocess, "run", fail_launch)
        context = HandlerContext(
            local_path=str(tmp_path), owner="o", repo="r", default_branch="main", control_id="OSPS-AC-04.02"
        )
        result = zizmor_audit_handler({"env": {"ZIZMOR_CONFIG": "unused.yml"}}, context)

        assert (result.status, result.error_class) == (HandlerResultStatus.ERROR, "crashed")
        assert "cannot launch zizmor" in result.message
        assert result.evidence["command"][0] == "zizmor"

    def test_broken_git_pointer_stops_audit_with_real_git(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        workflow = tmp_path / ".github" / "workflows" / "ci.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text(CLEAN_WORKFLOW, encoding="utf-8")
        (tmp_path / ".git").write_text("gitdir: missing-git-dir\n", encoding="utf-8")
        calls = _record_zizmor_calls(monkeypatch)

        result = _verify("OSPS-AC-04.02", tmp_path)

        assert (result.status, result.error_class) == ("ERROR", "unexpected_exit")
        assert "git rev-parse failed" in result.message
        assert not calls

    def test_git_path_listing_preserves_carriage_returns(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        path = ".github/workflows/example\rname.yml"

        def git_process(args, **kwargs):
            stdout = f"{path}\0"
            if kwargs.get("text") or kwargs.get("encoding"):
                return subprocess.CompletedProcess(args, 0, stdout=stdout.replace("\r", "\n"), stderr="")
            return subprocess.CompletedProcess(args, 0, stdout=stdout.encode("utf-8"), stderr=b"")

        monkeypatch.setattr(subprocess, "run", git_process)

        assert _list_git_paths(str(tmp_path)) == [path]

    def test_literal_exec_error_and_fail_branches(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {".github/workflows/$PATH.yml": VULNERABLE_WORKFLOW},
        )
        ctx = HandlerContext(
            local_path=str(repo), owner="o", repo="r", default_branch="main", control_id="OSPS-BR-01.01"
        )
        real_run = subprocess.run

        def mock_with(outcome):
            def run(cmd: Any, *args: Any, **kwargs: Any):
                if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "zizmor":
                    if isinstance(outcome, Exception):
                        raise outcome
                    return subprocess.CompletedProcess(cmd, outcome[0], stdout=outcome[1], stderr=outcome[2])
                return real_run(cmd, *args, **kwargs)

            monkeypatch.setattr(builtin_handlers.subprocess, "run", run)

        mock_with(subprocess.TimeoutExpired("zizmor", 5))
        r_timeout = zizmor_audit_handler({"timeout": 5}, ctx)
        assert (r_timeout.status, r_timeout.error_class) == (HandlerResultStatus.ERROR, "timeout")

        mock_with(FileNotFoundError("zizmor"))
        r_missing = zizmor_audit_handler({}, ctx)
        assert (r_missing.status, r_missing.error_class) == (HandlerResultStatus.ERROR, "missing_tool")

        mock_with((2, "", "error: invalid value '' for '--gh-token <GH_TOKEN>'"))
        r_usage = zizmor_audit_handler({"pass_exit_codes": [0]}, ctx)
        assert (r_usage.status, r_usage.error_class) == (HandlerResultStatus.ERROR, "usage")

        mock_with((3, "", "error: failed"))
        r_unexp = zizmor_audit_handler({"pass_exit_codes": [0]}, ctx)
        assert (r_unexp.status, r_unexp.error_class) == (HandlerResultStatus.INCONCLUSIVE, "unexpected_exit")

        mock_with((14, "not-json", ""))
        r_fail = zizmor_audit_handler({"pass_exit_codes": [0], "fail_exit_codes": [14], "output_format": "json"}, ctx)
        assert r_fail.status == HandlerResultStatus.FAIL
        assert "json" not in r_fail.evidence

    def test_complete_file_enumeration_beyond_evidence_limit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        files = {f".github/workflows/w{i:02d}.yml": CLEAN_WORKFLOW for i in range(25)}
        repo = _init_git_repo(tmp_path / "repo", files)
        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify("OSPS-BR-01.01", repo)

        assert result.status == "PASS"
        assert len(result.pass_history[0].result.evidence["workflow_files"]) == 20
        assert _zizmor_targets(calls[0]) == sorted(files)

    def test_non_git_directory_fallback(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        repo = tmp_path / "plain"
        (repo / ".github" / "workflows").mkdir(parents=True)
        (repo / ".github" / "workflows" / "ci.yml").write_text(VULNERABLE_WORKFLOW, encoding="utf-8")
        calls = _record_zizmor_calls(
            monkeypatch,
            stdout=json.dumps([{"ident": "template-injection"}]),
            exit_code=13,
        )

        result = _verify("OSPS-BR-01.01", repo)

        assert (result.status, result.concluded_by) == ("FAIL", "zizmor_audit")
        assert _zizmor_targets(calls[0]) == [".github/workflows/ci.yml"]

    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_git_ls_files_failure_returns_error_not_pass(
        self, control_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {".github/workflows/ci.yml": CLEAN_WORKFLOW},
        )
        real_run = subprocess.run

        def failing_run(args, **kwargs):
            if args[0] == "git" and "ls-files" in args:
                return subprocess.CompletedProcess(args, 128, stdout=b"", stderr=b"fatal: index corrupted\n")
            return real_run(args, **kwargs)

        monkeypatch.setattr(subprocess, "run", failing_run)
        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify(control_id, repo)

        assert result.status == "ERROR"
        assert result.error_class == "unexpected_exit"
        assert calls == []

    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_git_detection_failure_returns_error_not_fallback_pass(
        self, control_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {".github/workflows/ci.yml": CLEAN_WORKFLOW},
        )
        # Corrupt .git/config so git rev-parse fails with a config error instead of "not a git repository".
        (repo / ".git" / "config").write_text("[broken\n", encoding="utf-8")
        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify(control_id, repo)

        assert result.status == "ERROR"
        assert result.error_class == "unexpected_exit"
        assert calls == []

    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_git_core_worktree_mismatch_returns_error(
        self, control_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {".github/workflows/ci.yml": CLEAN_WORKFLOW},
        )
        _run_git(repo, "config", "core.worktree", "../..")
        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify(control_id, repo)

        assert result.status == "ERROR"
        assert result.error_class == "unexpected_exit"
        assert calls == []

    def test_git_missing_on_git_repo_returns_missing_tool(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {".github/workflows/ci.yml": CLEAN_WORKFLOW},
        )

        def missing_git(*_args: Any, **_kwargs: Any):
            raise FileNotFoundError("git")

        monkeypatch.setattr(git_state, "run_git", missing_git)
        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify("OSPS-BR-01.01", repo)

        assert result.status == "ERROR"
        assert result.error_class == "missing_tool"
        assert calls == []

    def test_git_missing_on_gitfile_marker_returns_missing_tool(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "worktree"
        repo.mkdir()
        (repo / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")

        def missing_git(*_args: Any, **_kwargs: Any):
            raise FileNotFoundError("git")

        monkeypatch.setattr(git_state, "run_git", missing_git)
        result = _verify("OSPS-BR-01.01", repo)

        assert (result.status, result.error_class) == ("ERROR", "missing_tool")

    def test_git_missing_on_plain_dir_falls_back_to_filesystem(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "plain"
        (repo / ".github" / "workflows").mkdir(parents=True)
        (repo / ".github" / "workflows" / "ci.yml").write_text(VULNERABLE_WORKFLOW, encoding="utf-8")

        def missing_git(*_args: Any, **_kwargs: Any):
            raise FileNotFoundError("git")

        monkeypatch.setattr(git_state, "run_git", missing_git)
        calls = _record_zizmor_calls(monkeypatch, stdout=json.dumps([{"ident": "template-injection"}]), exit_code=13)

        result = _verify("OSPS-BR-01.01", repo)

        assert (result.status, result.concluded_by) == ("FAIL", "zizmor_audit")
        assert _zizmor_targets(calls[0]) == [".github/workflows/ci.yml"]

    def test_missing_local_path_warns_cleanly(self, tmp_path: Path) -> None:
        missing = tmp_path / "does-not-exist"
        ctx = HandlerContext(
            local_path=str(missing), owner="o", repo="r", default_branch="main", control_id="OSPS-BR-01.01"
        )

        res = github_workflows_present_handler({"actions": True}, ctx)

        assert res.status == HandlerResultStatus.WARN

    def test_git_oserror_and_show_toplevel_failure_paths(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        repo = _init_git_repo(tmp_path / "repo", {".github/workflows/ci.yml": CLEAN_WORKFLOW})
        _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)
        real_run_git = git_state.run_git

        # 1. UnicodeDecodeError / ValueError in rev-parse
        monkeypatch.setattr(
            git_state,
            "run_git",
            lambda *_a, **_kw: (_ for _ in ()).throw(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")),
        )
        res1 = _verify("OSPS-BR-01.01", repo)
        assert res1.status == "ERROR" and "Could not inspect git work tree" in res1.message

        # 2. OSError in rev-parse --show-toplevel
        def fail_toplevel_oserror(target, *args, stdin=None):
            if "--show-toplevel" in args:
                raise PermissionError("denied")
            return real_run_git(target, *args, stdin=stdin)

        monkeypatch.setattr(git_state, "run_git", fail_toplevel_oserror)
        res2 = _verify("OSPS-BR-01.01", repo)
        assert res2.status == "ERROR" and "Could not verify git repository root" in res2.message

        # 3. Non-zero rev-parse --show-toplevel
        def fail_toplevel_exit(target, *args, stdin=None):
            if "--show-toplevel" in args:
                return subprocess.CompletedProcess(["git", *args], 128, stdout="", stderr="fatal: failed")
            return real_run_git(target, *args, stdin=stdin)

        monkeypatch.setattr(git_state, "run_git", fail_toplevel_exit)
        res3 = _verify("OSPS-BR-01.01", repo)
        assert res3.status == "ERROR" and "rev-parse --show-toplevel failed" in res3.message

        # 4. An OS error launching git ls-files
        monkeypatch.setattr(git_state, "run_git", real_run_git)
        real_run = subprocess.run

        def fail_ls_files(args, **kwargs):
            if args[0] == "git" and "ls-files" in args:
                raise PermissionError("denied")
            return real_run(args, **kwargs)

        monkeypatch.setattr(subprocess, "run", fail_ls_files)
        res4 = _verify("OSPS-BR-01.01", repo)
        assert res4.status == "ERROR" and "Could not run git ls-files" in res4.message

    def test_collect_workflow_inputs_skips_git_metadata_paths(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "plain"
        (repo / ".git" / "x").mkdir(parents=True)
        (repo / ".git" / "x" / "action.yml").write_text(VULNERABLE_ACTION, encoding="utf-8")
        monkeypatch.setattr("darnit_baseline.github_workflows._is_git_work_tree", lambda _r: True)
        monkeypatch.setattr("darnit_baseline.github_workflows._list_git_paths", lambda _r: [".git/x/action.yml", ""])

        collected = collect_workflow_inputs(str(repo), include_actions=True)

        assert collected.workflows == []
        assert collected.actions == []

    @pytest.mark.skipif(os.name == "nt", reason="POSIX chmod 0000 does not block directory reads on Windows")
    def test_non_git_unreadable_workflows_dir_returns_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        geteuid = getattr(os, "geteuid", None)
        if callable(geteuid) and geteuid() == 0:
            pytest.skip("root bypasses chmod 0000")
        repo = tmp_path / "plain"
        wf_dir = repo / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text(CLEAN_WORKFLOW, encoding="utf-8")
        wf_dir.chmod(0o000)
        try:
            _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)
            result = _verify("OSPS-AC-04.02", repo)
            assert (result.status, result.error_class) == ("ERROR", "unexpected_exit")
        finally:
            wf_dir.chmod(0o755)

    def test_non_git_scandir_permission_error_returns_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "plain"
        wf_dir = repo / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text(CLEAN_WORKFLOW, encoding="utf-8")

        def deny_scandir(_path: Any) -> Any:
            raise PermissionError("denied")

        monkeypatch.setattr("darnit_baseline.github_workflows.os.scandir", deny_scandir)
        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify("OSPS-AC-04.02", repo)

        assert (result.status, result.error_class) == ("ERROR", "unexpected_exit")
        assert calls == []

    def test_git_commands_disable_fsmonitor_and_ignore_repo_fsmonitor_hook(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {".github/workflows/ci.yml": CLEAN_WORKFLOW},
        )
        marker = tmp_path / "fsmonitor_ran"
        _run_git(repo, "config", "core.fsmonitor", f"touch {marker}")
        seen_git_args: list[tuple[str, ...]] = []
        real_run = subprocess.run

        def tracking_run(args, **kwargs):
            if args[0] == "git":
                seen_git_args.append(tuple(args[2:]))
            return real_run(args, **kwargs)

        monkeypatch.setattr(subprocess, "run", tracking_run)
        _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify("OSPS-BR-01.01", repo)

        assert result.status == "PASS"
        assert not marker.exists(), "repository core.fsmonitor hook executed during audit"
        assert seen_git_args
        for args in seen_git_args:
            assert args[:2] == ("-c", "core.fsmonitor=")

    @pytest.mark.skipif(os.name == "nt", reason="POSIX chmod 0000 does not block directory reads on Windows")
    def test_non_git_unreadable_action_subdir_returns_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        geteuid = getattr(os, "geteuid", None)
        if callable(geteuid) and geteuid() == 0:
            pytest.skip("root bypasses chmod 0000")
        repo = tmp_path / "plain"
        locked = repo / "locked"
        locked.mkdir(parents=True)
        (locked / "action.yml").write_text(VULNERABLE_ACTION, encoding="utf-8")
        locked.chmod(0o000)
        try:
            _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)
            result = _verify("OSPS-BR-01.01", repo)
            assert result.status == "ERROR"
            assert result.error_class == "unexpected_exit"
        finally:
            locked.chmod(0o755)

    def test_non_git_walk_permission_error_returns_error(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        repo = tmp_path / "plain"
        repo.mkdir()

        def failing_walk(_top: Any, *, onerror: Any = None, **_kwargs: Any) -> Any:
            if onerror is not None:
                onerror(PermissionError("denied"))
            return iter(())

        monkeypatch.setattr("darnit_baseline.github_workflows.os.walk", failing_walk)
        calls = _record_zizmor_calls(monkeypatch, stdout="[]", exit_code=0)

        result = _verify("OSPS-BR-01.01", repo)

        assert (result.status, result.error_class) == ("ERROR", "unexpected_exit")
        assert calls == []

    def test_non_ascii_workflow_uses_utf8_even_under_cp1252_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {".github/workflows/my workflow café.yml": VULNERABLE_WORKFLOW},
        )
        real_git_subprocess_run = git_state.subprocess.run
        seen_git_encodings: dict[str, str | None] = {}

        def windows_cp1252_git_run(cmd: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
            if cmd[0] == "git":
                operation = "ls-files" if "ls-files" in cmd else "rev-parse"
                seen_git_encodings[operation] = kwargs.get("encoding")
            if kwargs.get("text") and kwargs.get("encoding") is None:
                kwargs = {**kwargs, "encoding": "cp1252"}
            return real_git_subprocess_run(cmd, **kwargs)

        monkeypatch.setattr(git_state.subprocess, "run", windows_cp1252_git_run)

        real_zizmor_subprocess_run = builtin_handlers.subprocess.run
        seen_zizmor_encodings: list[tuple[str | None, str | None]] = []
        zizmor_payload = json.dumps([{"ident": "template-injection", "path": "my workflow café.yml — ❌"}])

        def cp1252_zizmor_run(cmd: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
            if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "zizmor":
                seen_zizmor_encodings.append((kwargs.get("encoding"), kwargs.get("errors")))
                enc = kwargs.get("encoding") or "cp1252"
                err = kwargs.get("errors") or "strict"
                decoded = zizmor_payload.encode("utf-8").decode(enc, errors=err)
                return subprocess.CompletedProcess(cmd, 13, stdout=decoded, stderr="")
            return real_zizmor_subprocess_run(cmd, *args, **kwargs)

        monkeypatch.setattr(builtin_handlers.subprocess, "run", cp1252_zizmor_run)

        result = _verify("OSPS-BR-01.01", repo)

        assert (result.status, result.concluded_by) == ("FAIL", "zizmor_audit")
        assert seen_git_encodings == {"rev-parse": "utf-8", "ls-files": None}
        assert seen_zizmor_encodings == [("utf-8", "replace")]
        assert result.pass_history[1].result.evidence["json"][0]["path"] == "my workflow café.yml — ❌"


@pytest.mark.live
class TestZizmorSuppressionLive:
    @pytest.fixture(autouse=True)
    def _ensure_zizmor_on_path(self, monkeypatch: pytest.MonkeyPatch) -> None:
        if shutil.which("zizmor") is None:
            venv_zizmor = Path(sys.executable).parent / "zizmor"
            if venv_zizmor.is_file():
                monkeypatch.setenv("PATH", f"{venv_zizmor.parent}{os.pathsep}{os.environ.get('PATH', '')}")
            else:
                pytest.skip("zizmor executable not installed")

    @pytest.mark.parametrize("config_path", [".github/zizmor.yml", "zizmor.yml"])
    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_live_config_suppression_still_fails(self, control_id: str, config_path: str, tmp_path: Path) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {
                ".github/workflows/ci.yml": VULNERABLE_WORKFLOW,
                config_path: ZIZMOR_DISABLE_CONFIG,
            },
        )

        result = _verify(control_id, repo)

        assert (result.status, result.concluded_by, result.resolving_pass_index) == ("FAIL", "zizmor_audit", 1)

    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_live_inline_ignore_suppression_still_fails(self, control_id: str, tmp_path: Path) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {".github/workflows/ci.yml": INLINE_IGNORED_WORKFLOW},
        )

        result = _verify(control_id, repo)

        assert (result.status, result.concluded_by, result.resolving_pass_index) == ("FAIL", "zizmor_audit", 1)

    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_live_gitignored_committed_workflow_still_fails(self, control_id: str, tmp_path: Path) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {
                ".gitignore": ".github/workflows/ci.yml\n",
                ".github/workflows/ci.yml": VULNERABLE_WORKFLOW,
                ".github/workflows/safe.yml": CLEAN_WORKFLOW,
            },
            force_add=[".github/workflows/ci.yml"],
        )

        result = _verify(control_id, repo)

        assert (result.status, result.concluded_by, result.resolving_pass_index) == ("FAIL", "zizmor_audit", 1)

    def test_live_gitignored_committed_action_still_fails_br_01_01(self, tmp_path: Path) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {
                ".gitignore": "action.yml\n",
                "action.yml": VULNERABLE_ACTION,
            },
            force_add=["action.yml"],
        )

        result = _verify("OSPS-BR-01.01", repo)

        assert (result.status, result.concluded_by, result.resolving_pass_index) == ("FAIL", "zizmor_audit", 1)

    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_live_untracked_gitignored_vulnerable_workflow_passes_clean_tracked(
        self, control_id: str, tmp_path: Path
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {
                ".gitignore": ".github/workflows/scratch.yml\n",
                ".github/workflows/safe.yml": CLEAN_WORKFLOW,
            },
        )
        (repo / ".github" / "workflows" / "scratch.yml").write_text(VULNERABLE_WORKFLOW, encoding="utf-8")

        result = _verify(control_id, repo)

        assert (result.status, result.concluded_by, result.resolving_pass_index) == ("PASS", "zizmor_audit", 1)

    @pytest.mark.parametrize(
        "filename", [".github/workflows/-flag.yml", ".github/workflows/$PATH.yml", ".github/workflows/$REPO.yml"]
    )
    @pytest.mark.parametrize("control_id", CONTROLS)
    def test_live_literal_dollar_and_dash_filenames_still_fail(
        self, control_id: str, filename: str, tmp_path: Path
    ) -> None:
        repo = _init_git_repo(
            tmp_path / "repo",
            {
                ".github/workflows/safe.yml": CLEAN_WORKFLOW,
                filename: VULNERABLE_WORKFLOW,
            },
        )

        result = _verify(control_id, repo)

        assert (result.status, result.concluded_by, result.resolving_pass_index) == ("FAIL", "zizmor_audit", 1)
