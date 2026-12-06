"""Preparation runs nothing the audited repository controls, and runs exactly the approved commit (#824; framework-design 16.4).

Each hostile-repository test first shows, with plain git, that its plant
does execute or does substitute content (a positive control), and is skipped
when this git does not exhibit that behavior; then it shows the gate neither
triggers it nor exports the substituted content. The runner is always a
fake, so no repository code runs in any test.
"""

from __future__ import annotations

import os
import subprocess
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from darnit.execution import git_objects, run_execution
from darnit.execution.record import load_record
from tests.darnit.execution.conftest import (
    REPOSITORY,
    FakeApprover,
    FakeRunner,
    blob,
    commit_tree,
    git,
    head,
    host_request,
    init_repo,
    loose_object_path,
    policy,
)


def run(repo: Path, request, runner: FakeRunner | None = None, **kwargs):
    runner = runner if runner is not None else FakeRunner()
    outcome = run_execution(
        request,
        checkout=repo,
        repository=REPOSITORY,
        policy=policy(),
        runner=runner,
        approver=kwargs.pop("approver", FakeApprover(True)),
        **kwargs,
    )
    return outcome, runner


def shell_path(path: Path) -> str:
    return path.as_posix()


@pytest.mark.integration
class TestExportedFiles:
    def test_only_the_commits_files_are_exported(self, repo: Path) -> None:
        (repo / "run.sh").write_text("echo uncommitted\n")
        (repo / "untracked.txt").write_text("secret\n")

        outcome, runner = run(repo, host_request())

        assert outcome.kind == "executed"
        [call] = runner.calls
        assert call.files == {"README.md": b"readme\n", "run.sh": b"echo experiment\n", "src/app.py": b"print('v1')\n"}
        assert not call.git_dir_present
        assert not call.root.resolve().is_relative_to(repo.resolve())

    def test_the_export_is_discarded_after_the_run(self, repo: Path) -> None:
        outcome, runner = run(repo, host_request())

        assert outcome.kind == "executed"
        assert not runner.calls[0].root.exists()

    def test_the_checkout_is_not_changed(self, repo: Path) -> None:
        before = git(repo, "status", "--porcelain", "--untracked-files=all")

        run(repo, host_request())

        assert git(repo, "status", "--porcelain", "--untracked-files=all") == before == ""

    def test_a_named_commit_is_exported_rather_than_head(self, repo: Path) -> None:
        first = head(repo)
        (repo / "src" / "app.py").write_text("print('v2')\n")
        git(repo, "commit", "-qam", "v2")

        outcome, runner = run(repo, host_request(commit=first))

        assert outcome.kind == "executed"
        assert outcome.plan.commit == first
        assert runner.calls[0].files["src/app.py"] == b"print('v1')\n"

    def test_workdir_is_inside_the_export(self, repo: Path) -> None:
        outcome, runner = run(repo, host_request(workdir="src"))

        assert outcome.kind == "executed"
        assert runner.calls[0].workdir == runner.calls[0].root / "src"

    @pytest.mark.parametrize("workdir", ["missing", "run.sh"])
    def test_a_workdir_that_is_not_a_directory_in_the_commit_runs_nothing(self, repo: Path, workdir: str) -> None:
        outcome, runner = run(repo, host_request(workdir=workdir))

        assert outcome.kind == "error"
        assert runner.calls == []
        assert load_record(REPOSITORY, outcome.record_id).state == "failed"

    def test_the_child_gets_exactly_the_requests_environment(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GH_TOKEN", "ghp_secret")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")

        _, with_env = run(repo, host_request(env={"SEED": "7"}))
        _, without_env = run(repo, host_request())

        assert with_env.calls[0].env == {"SEED": "7"}
        assert without_env.calls[0].env == {}

    def test_timeout_and_output_directory_are_passed(self, repo: Path, tmp_path: Path) -> None:
        out = tmp_path / "plugin-bundle"
        out.mkdir()

        _, runner = run(repo, host_request(timeout_s=90), output_dir=out)

        assert runner.calls[0].timeout_s == 90
        assert runner.calls[0].output_dir == out.resolve()


@pytest.mark.integration
class TestStale:
    def test_a_plan_shown_before_the_checkout_moved_is_stale(self, repo: Path) -> None:
        shown, _ = run(repo, host_request(), approver=None)
        (repo / "src" / "app.py").write_text("print('v2')\n")
        git(repo, "commit", "-qam", "v2")
        approver = FakeApprover(True)

        outcome, runner = run(repo, host_request(), approver=approver, expected_digest=shown.plan.digest)

        assert outcome.kind == "stale"
        assert outcome.plan.digest != shown.plan.digest
        assert approver.asked == [] and runner.calls == []

    def test_the_approved_commit_runs_even_if_head_moves_later(self, repo: Path) -> None:
        first = head(repo)

        class MovingApprover(FakeApprover):
            def approve_execution(self, plan, reasons):
                (repo / "src" / "app.py").write_text("print('v2')\n")
                git(repo, "commit", "-qam", "v2")
                return super().approve_execution(plan, reasons)

        outcome, runner = run(repo, host_request(), approver=MovingApprover(True))

        assert outcome.kind == "executed"
        assert outcome.plan.commit == first
        assert runner.calls[0].files["src/app.py"] == b"print('v1')\n"


@pytest.mark.integration
class TestHostileRepository:
    def test_a_planted_fsmonitor_does_not_run(self, repo: Path, tmp_path: Path) -> None:
        marker = tmp_path / "fsmonitor-ran"
        git(repo, "config", "core.fsmonitor", f'touch "{shell_path(marker)}" #')
        subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, check=False)
        if not marker.exists():
            pytest.skip("this git does not run core.fsmonitor from git status")
        marker.unlink()

        outcome, runner = run(repo, host_request())

        assert outcome.kind == "executed"
        assert not marker.exists()

    def test_a_planted_filter_driver_does_not_run(self, tmp_path: Path) -> None:
        repo = init_repo(tmp_path / "filtered", {".gitattributes": "* filter=evil\n", "run.sh": "echo experiment\n"})
        marker = tmp_path / "filter-ran"
        git(repo, "config", "filter.evil.smudge", f'touch "{shell_path(marker)}"; cat')
        git(repo, "config", "filter.evil.clean", "cat")
        subprocess.run(["git", "cat-file", "--filters", "HEAD:run.sh"], cwd=repo, capture_output=True, check=False)
        if not marker.exists():
            pytest.skip("this git does not run a smudge filter from cat-file --filters")
        marker.unlink()

        outcome, runner = run(repo, host_request())

        assert outcome.kind == "executed"
        assert not marker.exists()
        assert runner.calls[0].files["run.sh"] == b"echo experiment\n"

    def test_replace_refs_cannot_substitute_content(self, repo: Path) -> None:
        original = git(repo, "rev-parse", "HEAD:run.sh")
        git(repo, "replace", original, blob(repo, b"echo substituted\n"))
        assert git(repo, "cat-file", "-p", "HEAD:run.sh") == "echo substituted"

        outcome, runner = run(repo, host_request())

        assert outcome.kind == "executed"
        assert runner.calls[0].files["run.sh"] == b"echo experiment\n"

    def test_an_altered_object_store_runs_nothing(self, repo: Path) -> None:
        oid = git(repo, "rev-parse", "HEAD:run.sh")
        path = loose_object_path(repo, oid)
        if not path.is_file():
            pytest.skip("the blob is not stored as a loose object")
        evil = b"echo altered\n"
        os.chmod(path, 0o644)
        path.write_bytes(zlib.compress(b"blob %d\0" % len(evil) + evil))

        outcome, runner = run(repo, host_request())

        assert outcome.kind == "error"
        assert runner.calls == []
        assert load_record(REPOSITORY, outcome.record_id).state == "failed"

    def test_git_environment_of_the_caller_cannot_redirect_the_read(
        self, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        other = init_repo(tmp_path / "other", {"run.sh": "echo other\n"})
        expected = head(repo)
        monkeypatch.setenv("GIT_DIR", str(other / ".git"))
        monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(other / ".git" / "objects"))
        assert git(repo, "rev-parse", "HEAD") == head(other) != expected

        outcome, runner = run(repo, host_request())

        assert outcome.kind == "executed"
        assert outcome.plan.commit == expected
        assert runner.calls[0].files["run.sh"] == b"echo experiment\n"


@pytest.mark.unit
class TestLinkTargetRule:
    """One rule for link targets on every platform, judged by the strictest one (R2-1).

    A target with ``:`` is a drive or stream reference on Windows, so it is
    refused on Linux and macOS too: the same commit exports the same links
    everywhere. ``sys.platform`` is replaced inside the module only.
    """

    @pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
    @pytest.mark.parametrize("target", ["C:/Windows", "C:x", "a:b", "/etc/passwd", "a\\b", "..", "a/../../x", ""])
    def test_targets_any_platform_reads_differently_or_outside_are_refused(
        self, monkeypatch: pytest.MonkeyPatch, platform: str, target: str
    ) -> None:
        monkeypatch.setattr(git_objects, "sys", SimpleNamespace(platform=platform))

        assert git_objects._link_stays_inside("link", target) is False

    @pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
    @pytest.mark.parametrize("target", ["sibling", "../run.sh", "./sub/file"])
    def test_relative_targets_inside_the_tree_are_accepted(
        self, monkeypatch: pytest.MonkeyPatch, platform: str, target: str
    ) -> None:
        monkeypatch.setattr(git_objects, "sys", SimpleNamespace(platform=platform))

        assert git_objects._link_stays_inside("dir/link", target) is True


def _commit_with(repo: Path, entries: list[tuple[str, str, bytes | str]]) -> str:
    resolved = [(mode, name, value if isinstance(value, str) else blob(repo, value)) for mode, name, value in entries]
    return commit_tree(repo, resolved)


@pytest.mark.integration
class TestTreesThatCannotBeReproduced:
    def test_a_symbolic_link_out_of_the_tree_runs_nothing(self, repo: Path) -> None:
        commit = _commit_with(repo, [("100644", "run.sh", b"echo x\n"), ("120000", "link", b"../../outside")])

        outcome, runner = run(repo, host_request(commit=commit))

        assert outcome.kind == "error"
        assert "outside" in outcome.reason
        assert runner.calls == []

    @pytest.mark.parametrize("target", [b"/etc/passwd", b"C:/Windows", b"..", b"a/../../x", b"a\\..\\..\\x"])
    def test_absolute_parent_or_backslash_link_targets_are_refused(self, repo: Path, target: bytes) -> None:
        commit = _commit_with(repo, [("100644", "run.sh", b"echo x\n"), ("120000", "link", target)])

        outcome, runner = run(repo, host_request(commit=commit))

        assert outcome.kind == "error"
        assert runner.calls == []

    def test_a_link_inside_the_tree_is_reproduced_or_refused(self, repo: Path, tmp_path: Path) -> None:
        commit = _commit_with(repo, [("100644", "run.sh", b"echo x\n"), ("120000", "alias", b"run.sh")])
        probe = tmp_path / "probe-link"
        try:
            os.symlink("target", probe)
            can_link = True
        except OSError:
            can_link = False

        outcome, runner = run(repo, host_request(commit=commit))

        if can_link:
            assert outcome.kind == "executed"
            assert runner.calls[0].files["alias"] is None
        else:
            assert outcome.kind == "error"
            assert runner.calls == []

    def test_a_submodule_runs_nothing(self, repo: Path) -> None:
        commit = _commit_with(repo, [("100644", "run.sh", b"echo x\n"), ("160000", "sub", "3" * 40)])

        outcome, runner = run(repo, host_request(commit=commit))

        assert outcome.kind == "error"
        assert "submodule" in outcome.reason
        assert runner.calls == []

    @pytest.mark.parametrize(
        "name",
        [".git", ".GIT", ".Git", ".git.", ".git ", ".git. .", "git~1", "GIT~1", "git~2", "Git~9", "git~", "a\\b"],
    )
    def test_names_that_can_alias_git_metadata_or_separators_are_refused_everywhere(
        self, repo: Path, name: str
    ) -> None:
        commit = _commit_with(repo, [("100644", "run.sh", b"echo x\n"), ("100644", name, b"planted\n")])

        outcome, runner = run(repo, host_request(commit=commit))

        assert outcome.kind == "error"
        assert "unsafe file name" in outcome.reason
        assert runner.calls == []

    @pytest.mark.parametrize("name", [".git", "GIT~1", "git~2"])
    def test_unsafe_directory_names_are_refused(self, repo: Path, name: str) -> None:
        inner = git(repo, "mktree", stdin=f"100644 blob {blob(repo, b'x')}\thooks-post-checkout\n".encode())
        commit = _commit_with(repo, [("100644", "run.sh", b"echo x\n"), ("40000", name, inner)])

        outcome, runner = run(repo, host_request(commit=commit))

        assert outcome.kind == "error"
        assert runner.calls == []

    @pytest.mark.parametrize("name", ["a:b", "stream.txt:hidden", "trailing.", "trailing "])
    def test_names_windows_would_alter_are_refused_on_windows(self, repo: Path, name: str) -> None:
        commit = _commit_with(repo, [("100644", "run.sh", b"echo x\n"), ("100644", name, b"x\n")])

        outcome, runner = run(repo, host_request(commit=commit))

        if sys.platform == "win32":
            assert outcome.kind == "error"
            assert runner.calls == []
        else:
            assert outcome.kind == "executed"
            assert runner.calls[0].files[name] == b"x\n"

    def test_names_that_collide_on_this_file_system_are_refused(self, repo: Path, tmp_path: Path) -> None:
        commit = _commit_with(
            repo, [("100644", "README", b"upper\n"), ("100644", "readme", b"lower\n"), ("100644", "run.sh", b"x\n")]
        )
        (tmp_path / "CaseProbe").write_text("x")
        case_insensitive = (tmp_path / "caseprobe").exists()

        outcome, runner = run(repo, host_request(commit=commit))

        if case_insensitive:
            assert outcome.kind == "error"
            assert "collides" in outcome.reason
            assert runner.calls == []
        else:
            assert outcome.kind == "executed"
            assert runner.calls[0].files["README"] == b"upper\n"
            assert runner.calls[0].files["readme"] == b"lower\n"

    def test_a_windows_short_name_alias_never_overwrites_a_file(self, repo: Path, tmp_path: Path) -> None:
        """On NTFS with 8.3 names, ``longfi~1.txt`` can name ``longfilename_example.txt``; it must not overwrite it."""
        long_name, alias = "longfilename_example.txt", "longfi~1.txt"
        probe = tmp_path / "short-name-probe"
        probe.mkdir()
        (probe / long_name).write_text("x")
        short_names = (probe / alias).exists()
        commit = _commit_with(
            repo, [("100644", long_name, b"long\n"), ("100644", alias, b"alias\n"), ("100644", "run.sh", b"x\n")]
        )

        outcome, runner = run(repo, host_request(commit=commit))

        if short_names:
            assert outcome.kind == "error"
            assert "collides" in outcome.reason
            assert runner.calls == []
        else:
            assert outcome.kind == "executed"
            assert runner.calls[0].files[long_name] == b"long\n"
            assert runner.calls[0].files[alias] == b"alias\n"

    def test_an_unsupported_mode_is_refused(self, repo: Path) -> None:
        commit = _commit_with(repo, [("100644", "run.sh", b"echo x\n"), ("100664", "group-writable", b"x\n")])

        outcome, runner = run(repo, host_request(commit=commit))

        assert outcome.kind == "error"
        assert runner.calls == []
