"""Regression and AST invariant tests for UTF-8 subprocess text decoding (issue #904)."""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

# Modules updated by this PR; each must pass explicit encoding="utf-8" and
# errors="replace" to every subprocess.run(..., text=True) call.
COVERED_MODULES = [
    "packages/darnit/src/darnit/context/auto_detect.py",
    "packages/darnit/src/darnit/context/dot_project_org.py",
    "packages/darnit/src/darnit/context/sieve.py",
    "packages/darnit/src/darnit/core/audit_cache.py",
    "packages/darnit/src/darnit/server/tools/git_operations.py",
    "packages/darnit/src/darnit/server/tools/test_repository.py",
    "packages/darnit/src/darnit/tools/audit_org.py",
    "packages/darnit/src/darnit/trust/ci.py",
    "packages/darnit-amber/src/darnit_amber/witness_attestation.py",
    "packages/darnit-baseline/src/darnit_baseline/attestation/git.py",
    "packages/darnit-baseline/src/darnit_baseline/threat_model/opengrep_runner.py",
    "packages/darnit-baseline/src/darnit_baseline/threat_model/renderers/common.py",
    "packages/darnit-gittuf/src/darnit_gittuf/handlers.py",
    "packages/darnit-gittuf/src/darnit_gittuf/setup.py",
]


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


class TestSubprocessUtf8AstInvariant:
    """Ensure every text-mode subprocess.run() in covered modules specifies UTF-8."""

    @pytest.mark.parametrize("rel_path", COVERED_MODULES)
    def test_text_mode_subprocess_run_specifies_utf8_and_replace(self, rel_path: str) -> None:
        source = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel_path)

        checked = 0
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (
                isinstance(func, ast.Attribute)
                and func.attr == "run"
                and isinstance(func.value, ast.Name)
                and func.value.id == "subprocess"
            ):
                continue

            kws = {kw.arg: kw.value for kw in node.keywords if kw.arg}
            if "text" in kws or "universal_newlines" in kws:
                checked += 1
                enc = _const_str(kws.get("encoding"))
                errs = _const_str(kws.get("errors"))
                assert enc == "utf-8", f"{rel_path}:{node.lineno} missing encoding='utf-8'"
                assert errs == "replace", f"{rel_path}:{node.lineno} missing errors='replace'"

        assert checked > 0, f"Expected at least one text-mode subprocess.run in {rel_path}"


class TestSubprocessUtf8Behavior:
    """Verify modules pass encoding='utf-8' and errors='replace' at runtime."""

    def test_audit_org_enumerate_repos_passes_utf8(self) -> None:
        from darnit.tools.audit_org import enumerate_org_repos

        seen_kwargs: list[dict] = []

        def _fake_run(args, **kwargs):
            seen_kwargs.append(dict(kwargs))
            if args[:3] == ["gh", "auth", "status"]:
                return subprocess.CompletedProcess(args, 0, "Logged in", "")
            payload = json.dumps([{"name": "café-repo", "isArchived": False}])
            return subprocess.CompletedProcess(args, 0, payload, "")

        with patch("darnit.tools.audit_org.subprocess.run", side_effect=_fake_run):
            repos, err = enumerate_org_repos("my-org")

        assert err is None
        assert repos == ["café-repo"]
        assert len(seen_kwargs) == 2
        for kw in seen_kwargs:
            assert kw["encoding"] == "utf-8"
            assert kw["errors"] == "replace"

    def test_audit_cache_git_helpers_pass_utf8(self, tmp_path: Path) -> None:
        from darnit.core.audit_cache import _get_head_commit, _is_working_tree_dirty

        seen_kwargs: list[dict] = []

        def _fake_run(args, **kwargs):
            seen_kwargs.append(dict(kwargs))
            if "rev-parse" in args:
                return subprocess.CompletedProcess(args, 0, "abc123\n", "")
            return subprocess.CompletedProcess(args, 0, "?? résumé.txt\n", "")

        with patch("darnit.core.audit_cache.subprocess.run", side_effect=_fake_run):
            commit = _get_head_commit(str(tmp_path))
            dirty = _is_working_tree_dirty(str(tmp_path))

        assert commit == "abc123"
        assert dirty is True
        assert len(seen_kwargs) == 2
        for kw in seen_kwargs:
            assert kw["encoding"] == "utf-8"
            assert kw["errors"] == "replace"

    def test_dot_project_org_passes_utf8(self) -> None:
        from darnit.context.dot_project_org import OrgProjectResolver

        seen_kwargs: list[dict] = []

        def _fake_run(args, **kwargs):
            seen_kwargs.append(dict(kwargs))
            return subprocess.CompletedProcess(args, 0, "", "")

        resolver = OrgProjectResolver()
        with patch("darnit.context.dot_project_org.subprocess.run", side_effect=_fake_run):
            assert resolver._is_gh_available() is True
            assert resolver._repo_exists("my-org") is True

        assert len(seen_kwargs) == 2
        for kw in seen_kwargs:
            assert kw["encoding"] == "utf-8"
            assert kw["errors"] == "replace"

    def test_ci_checkout_sha_passes_utf8(self, tmp_path: Path) -> None:
        from darnit.trust.ci import checkout_head

        seen_kwargs: list[dict] = []

        def _fake_run(args, **kwargs):
            seen_kwargs.append(dict(kwargs))
            return subprocess.CompletedProcess(args, 0, "deadbeef\n", "")

        with patch("darnit.trust.ci.subprocess.run", side_effect=_fake_run):
            sha = checkout_head(tmp_path)

        assert sha == "deadbeef"
        assert seen_kwargs[0]["encoding"] == "utf-8"
        assert seen_kwargs[0]["errors"] == "replace"

    def test_baseline_attestation_git_passes_utf8(self, tmp_path: Path) -> None:
        from darnit_baseline.attestation.git import get_git_commit, get_git_ref

        seen_kwargs: list[dict] = []

        def _fake_run(args, **kwargs):
            seen_kwargs.append(dict(kwargs))
            if "--abbrev-ref" in args:
                return subprocess.CompletedProcess(args, 0, "HEAD\n", "")
            return subprocess.CompletedProcess(args, 0, "v1.0.0-café\n", "")

        with patch("darnit_baseline.attestation.git.subprocess.run", side_effect=_fake_run):
            assert get_git_commit(str(tmp_path)) == "v1.0.0-café"
            assert get_git_ref(str(tmp_path)) == "v1.0.0-café"

        assert len(seen_kwargs) == 3
        for kw in seen_kwargs:
            assert kw["encoding"] == "utf-8"
            assert kw["errors"] == "replace"

    def test_opengrep_runner_passes_utf8(self, tmp_path: Path) -> None:
        from darnit_baseline.threat_model.opengrep_runner import _capture_version, run_opengrep

        seen_kwargs: list[dict] = []
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()

        def _fake_run(args, **kwargs):
            seen_kwargs.append(dict(kwargs))
            if "--version" in args:
                return subprocess.CompletedProcess(args, 0, "1.0.0\n", "")
            return subprocess.CompletedProcess(args, 0, '{"results": [], "errors": []}', "")

        with (
            patch("darnit_baseline.threat_model.opengrep_runner._detect_binary", return_value=("opengrep", "opengrep")),
            patch("darnit_baseline.threat_model.opengrep_runner.subprocess.run", side_effect=_fake_run),
        ):
            assert _capture_version("opengrep") == "1.0.0"
            run_opengrep(tmp_path, rules_dir)

        assert len(seen_kwargs) == 3
        for kw in seen_kwargs:
            assert kw["encoding"] == "utf-8"
            assert kw["errors"] == "replace"

    def test_gittuf_handlers_and_setup_pass_utf8(self, tmp_path: Path) -> None:
        from darnit_gittuf.handlers import _has_signature_header
        from darnit_gittuf.setup import run as gittuf_run

        seen_kwargs: list[dict] = []

        def _fake_run(args, **kwargs):
            seen_kwargs.append(dict(kwargs))
            return subprocess.CompletedProcess(
                args, 0, "author José <j@example.com>\ngpgsig -----BEGIN PGP SIGNATURE-----\n\nmsg", ""
            )

        with (
            patch("darnit_gittuf.handlers.subprocess.run", side_effect=_fake_run),
            patch("darnit_gittuf.setup.subprocess.run", side_effect=_fake_run),
        ):
            assert _has_signature_header(str(tmp_path), "abc123") is True
            gittuf_run(str(tmp_path), "gittuf", "version")

        assert len(seen_kwargs) == 2
        for kw in seen_kwargs:
            assert kw["encoding"] == "utf-8"
            assert kw["errors"] == "replace"

    def test_amber_witness_attestation_passes_utf8(self, tmp_path: Path) -> None:
        from darnit_amber.witness_attestation import _head_commit, _run_gh

        seen_kwargs: list[dict] = []
        valid_sha = "a" * 40

        def _fake_run(args, **kwargs):
            seen_kwargs.append(dict(kwargs))
            return subprocess.CompletedProcess(args, 0, f"{valid_sha}\n", "")

        with patch("darnit_amber.witness_attestation.subprocess.run", side_effect=_fake_run):
            sha, err = _head_commit(str(tmp_path))
            assert err is None
            assert sha == valid_sha
            _run_gh(["api", "/user"])

        assert len(seen_kwargs) == 2
        for kw in seen_kwargs:
            assert kw["encoding"] == "utf-8"
            assert kw["errors"] == "replace"
