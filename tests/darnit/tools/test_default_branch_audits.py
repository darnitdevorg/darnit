"""Audit entry points use the checkout's origin/HEAD default branch, not hardcoded main."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from darnit.core.utils import detect_repo_from_git
from darnit.tools.audit import prepare_audit

BRANCH = "release/1.x"


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/example/app.git"], cwd=repo, check=True
    )
    subprocess.run(
        ["git", "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{BRANCH}"],
        cwd=repo,
        check=True,
    )
    return repo


@pytest.mark.unit
def test_detect_repo_from_git_falls_back_to_origin_head(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    monkeypatch.setattr("darnit.core.utils._gh_enrich", lambda owner, name, cwd: {})

    result = detect_repo_from_git(str(repo))

    assert result is not None
    assert result["default_branch"] == BRANCH


@pytest.mark.unit
@pytest.mark.parametrize(("owner", "repo_name"), [("example", "app"), (None, None)])
def test_prepare_audit_uses_origin_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owner: str | None, repo_name: str | None
) -> None:
    repo = _repo(tmp_path)
    monkeypatch.setattr("darnit.core.utils._gh_enrich", lambda owner, name, cwd: {})

    resolved_owner, resolved_repo, _path, branch, error = prepare_audit(owner, repo_name, str(repo))

    assert error is None
    assert (resolved_owner, resolved_repo) == ("example", "app")
    assert branch == BRANCH


@pytest.mark.unit
def test_builtin_audit_passes_the_origin_head_branch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    from darnit.config.operator.loader import LaunchOptions
    from darnit.server.tools.builtin_audit import builtin_audit

    module = importlib.import_module("darnit.server.tools.builtin_audit")
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(module, "detect_default_branch", lambda path: BRANCH)
    monkeypatch.setattr("darnit.config.operator.loader.user_config_dir", lambda: tmp_path / "no-config")
    monkeypatch.setattr("darnit.config.operator.loader.get_launch_options", lambda: LaunchOptions())
    captured: dict[str, object] = {}

    def fake_run_sieve_audit(**kwargs):
        captured.update(kwargs)
        return [], {"PASS": 0, "FAIL": 0, "WARN": 0, "N/A": 0, "ERROR": 0, "PENDING": 0, "total": 0}

    monkeypatch.setattr("darnit.tools.audit.run_sieve_audit", fake_run_sieve_audit)

    asyncio.run(builtin_audit(local_path=str(repo), output_format="json", _framework_name="hello"))

    assert captured["default_branch"] == BRANCH
