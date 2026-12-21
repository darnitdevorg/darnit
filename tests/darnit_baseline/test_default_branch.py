"""Default branch detection across the audit entry points."""

import subprocess
from pathlib import Path

import pytest

from darnit import cli
from darnit.tools import audit_org
from darnit_baseline import tools


@pytest.mark.parametrize("remote_branch", [None, "main", "release/1.x"])
def test_audit_default_branch(temp_git_repo: Path, remote_branch: str | None) -> None:
    if remote_branch is not None:
        ref = f"refs/remotes/origin/{remote_branch}"
        subprocess.run(["git", "update-ref", ref, "HEAD"], cwd=temp_git_repo, check=True)
        subprocess.run(["git", "symbolic-ref", "refs/remotes/origin/HEAD", ref], cwd=temp_git_repo, check=True)

    expected = remote_branch or "main"
    assert cli._detect_default_branch(temp_git_repo) == expected
    assert audit_org._detect_default_branch(str(temp_git_repo)) == expected
    assert tools._detect_default_branch(temp_git_repo) == expected


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=test@example.com", "-c", "user.name=Test", *args],
        cwd=cwd,
        capture_output=True,
        check=True,
    )


def test_single_ref_checkout_asks_the_remote(tmp_path: Path) -> None:
    """A checkout made like actions/checkout has no origin/HEAD; the remote's HEAD is used (#1274)."""
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-b", "master")
    _git(source, "commit", "--allow-empty", "-m", "init")
    remote = tmp_path / "remote.git"
    _git(tmp_path, "clone", "--bare", str(source), str(remote))

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _git(checkout, "init")
    _git(checkout, "remote", "add", "origin", str(remote))
    _git(checkout, "fetch", "--depth=1", "origin", "+refs/heads/master:refs/remotes/origin/master")
    _git(checkout, "checkout", "-B", "master", "refs/remotes/origin/master")
    no_origin_head = subprocess.run(
        ["git", "symbolic-ref", "refs/remotes/origin/HEAD"], cwd=checkout, capture_output=True
    )
    assert no_origin_head.returncode != 0

    assert cli._detect_default_branch(checkout) == "master"
    assert audit_org._detect_default_branch(str(checkout)) == "master"
    assert tools._detect_default_branch(checkout) == "master"


def test_unreachable_remote_falls_back_to_main(temp_git_repo: Path, tmp_path: Path) -> None:
    _git(temp_git_repo, "remote", "add", "origin", str(tmp_path / "missing.git"))

    assert cli._detect_default_branch(temp_git_repo) == "main"
