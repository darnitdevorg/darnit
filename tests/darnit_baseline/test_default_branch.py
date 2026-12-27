"""Default branch detection across the audit entry points."""

import subprocess
from pathlib import Path

import pytest

from darnit import cli
from darnit.core import utils
from darnit.core.utils import detect_default_branch
from darnit.tools import audit_org
from darnit.tools.audit import prepare_audit
from darnit_baseline import tools
from darnit_baseline.remediation.orchestrator import _apply_control_remediation


@pytest.mark.parametrize("remote_branch", [None, "main", "release/1.x"])
def test_audit_default_branch(temp_git_repo: Path, remote_branch: str | None) -> None:
    if remote_branch is not None:
        ref = f"refs/remotes/origin/{remote_branch}"
        subprocess.run(["git", "update-ref", ref, "HEAD"], cwd=temp_git_repo, check=True)
        subprocess.run(["git", "symbolic-ref", "refs/remotes/origin/HEAD", ref], cwd=temp_git_repo, check=True)

    expected = remote_branch
    assert detect_default_branch(temp_git_repo) == expected
    assert cli._detect_default_branch(temp_git_repo) == expected
    assert audit_org._detect_default_branch(str(temp_git_repo)) == expected
    assert tools._detect_default_branch(temp_git_repo) == expected


def test_default_branch_uses_origin_head_not_checked_out_feature_branch(temp_git_repo: Path) -> None:
    subprocess.run(["git", "branch", "-M", "feature/update-security"], cwd=temp_git_repo, check=True)
    subprocess.run(
        ["git", "update-ref", "refs/remotes/origin/master", "HEAD"],
        cwd=temp_git_repo,
        check=True,
    )
    subprocess.run(
        ["git", "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master"],
        cwd=temp_git_repo,
        check=True,
    )

    assert detect_default_branch(temp_git_repo) == "master"


def test_default_branch_is_unknown_on_feature_branch_without_origin_head(temp_git_repo: Path) -> None:
    subprocess.run(["git", "branch", "-M", "feature/update-security"], cwd=temp_git_repo, check=True)

    assert detect_default_branch(temp_git_repo) is None


def test_prepare_audit_with_explicit_owner_repo_keeps_unknown_default_branch(temp_git_repo: Path) -> None:
    owner, repo, _, default_branch, error = prepare_audit(
        "explicit-owner", "explicit-repo", str(temp_git_repo)
    )

    assert (owner, repo, default_branch, error) == ("explicit-owner", "explicit-repo", "", None)


def test_default_branch_is_unknown_when_head_is_detached(temp_git_repo: Path) -> None:
    subprocess.run(["git", "checkout", "--detach", "HEAD"], cwd=temp_git_repo, check=True)

    assert detect_default_branch(temp_git_repo) is None


@pytest.mark.parametrize(
    "result",
    [
        subprocess.CompletedProcess([], 0, "refs/heads/main\n", ""),
        subprocess.CompletedProcess([], 1, "", "not found"),
    ],
)
def test_default_branch_is_unknown_for_invalid_or_missing_origin_head(
    temp_git_repo: Path, monkeypatch: pytest.MonkeyPatch, result: subprocess.CompletedProcess
) -> None:
    monkeypatch.setattr(utils.subprocess, "run", lambda *_args, **_kwargs: result)

    assert detect_default_branch(temp_git_repo) is None


def test_default_branch_is_unknown_when_origin_head_cannot_be_read(
    temp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(*_args, **_kwargs):
        raise OSError("git unavailable")

    monkeypatch.setattr(utils.subprocess, "run", unavailable)

    assert detect_default_branch(temp_git_repo) is None


def test_generated_workflows_use_master_as_default_branch(temp_git_repo: Path) -> None:
    subprocess.run(["git", "branch", "-M", "master"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "update-ref", "refs/remotes/origin/master", "HEAD"], cwd=temp_git_repo, check=True)
    subprocess.run(
        ["git", "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master"],
        cwd=temp_git_repo,
        check=True,
    )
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


def test_generated_workflows_are_unfiltered_when_default_branch_is_unknown(temp_git_repo: Path) -> None:
    subprocess.run(["git", "branch", "-M", "feature/update-security"], cwd=temp_git_repo, check=True)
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

    assert detect_default_branch(temp_git_repo) is None
    for control_id in ("OSPS-QA-06.01", "OSPS-VM-05.02", "OSPS-VM-06.02"):
        result = _apply_control_remediation(
            control_id=control_id,
            local_path=str(temp_git_repo),
            dry_run=False,
        )
        assert result["status"] not in ("error", "needs_confirmation"), result

    for workflow in ("ci.yml", "sca.yml", "sast.yml"):
        content = (temp_git_repo / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        assert "branches:" not in content
        assert "feature/update-security" not in content
