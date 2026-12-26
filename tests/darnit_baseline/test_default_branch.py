"""Default branch detection across the audit entry points."""

import subprocess
from pathlib import Path

import pytest

from darnit import cli
from darnit.core.utils import detect_default_branch
from darnit.tools import audit_org
from darnit_baseline import tools
from darnit_baseline.remediation.orchestrator import _apply_control_remediation


@pytest.mark.parametrize("remote_branch", [None, "main", "release/1.x"])
def test_audit_default_branch(temp_git_repo: Path, remote_branch: str | None) -> None:
    if remote_branch is not None:
        ref = f"refs/remotes/origin/{remote_branch}"
        subprocess.run(["git", "update-ref", ref, "HEAD"], cwd=temp_git_repo, check=True)
        subprocess.run(["git", "symbolic-ref", "refs/remotes/origin/HEAD", ref], cwd=temp_git_repo, check=True)

    expected = remote_branch or subprocess.run(
        ["git", "symbolic-ref", "--short", "HEAD"],
        cwd=temp_git_repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert cli._detect_default_branch(temp_git_repo) == expected
    assert audit_org._detect_default_branch(str(temp_git_repo)) == expected
    assert tools._detect_default_branch(temp_git_repo) == expected


def test_generated_workflows_use_master_as_default_branch(temp_git_repo: Path) -> None:
    subprocess.run(["git", "branch", "-M", "master"], cwd=temp_git_repo, check=True)
    (temp_git_repo / "package.json").write_text(
        '{"name":"demo","version":"1.0.0","scripts":{"test":"node --test"}}\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "package.json"], cwd=temp_git_repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "init"],
        cwd=temp_git_repo,
        check=True,
        capture_output=True,
    )

    assert detect_default_branch(temp_git_repo) == "master"

    for control_id in ("OSPS-QA-06.01", "OSPS-VM-05.02", "OSPS-VM-06.02"):
        result = _apply_control_remediation(
            control_id=control_id,
            local_path=str(temp_git_repo),
            dry_run=False,
        )
        assert result["status"] not in ("error", "needs_confirmation"), result

    for workflow in ("ci.yml", "sca.yml", "sast.yml"):
        content = (temp_git_repo / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        assert "branches: [ master ]" in content
        assert "branches: [ main ]" not in content
