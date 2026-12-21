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
