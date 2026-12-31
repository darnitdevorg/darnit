"""prepare_audit treats a non-GitHub remote as a checkout name, not a GitHub repo."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from darnit.tools.audit import prepare_audit


def _checkout(tmp_path: Path, remote: str | None) -> Path:
    repo = tmp_path / "checkout"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    if remote:
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", remote], check=True)
    return repo


@pytest.mark.unit
def test_gitlab_remote_uses_the_directory_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _checkout(tmp_path, "https://gitlab.com/group/sub/proj.git")

    def fail_enrich(*_args, **_kwargs):
        raise AssertionError("gh must not be called for a GitLab remote")

    monkeypatch.setattr("darnit.core.utils._gh_enrich", fail_enrich)

    owner, name, path, _branch, error = prepare_audit(None, None, str(repo))

    assert error is None
    assert owner == ""
    assert name == "checkout"
    assert path == str(repo.resolve())


@pytest.mark.unit
def test_github_remote_still_supplies_owner_and_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _checkout(tmp_path, "https://github.com/octo/hello.git")
    monkeypatch.setattr("darnit.core.utils._gh_enrich", lambda *_args, **_kwargs: {})

    owner, name, _path, _branch, error = prepare_audit(None, None, str(repo))

    assert error is None
    assert (owner, name) == ("octo", "hello")


@pytest.mark.unit
def test_no_remote_still_asks_for_owner_and_repo(tmp_path: Path) -> None:
    repo = _checkout(tmp_path, None)

    owner, _name, _path, _branch, error = prepare_audit(None, None, str(repo))

    assert owner is None
    assert error is not None
    assert "Could not auto-detect" in error
