"""Default branch detection across the audit entry points."""

import json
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


@pytest.fixture
def no_ci(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """An environment that is neither GitHub Actions nor GitLab CI, whatever runs the tests."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("GITLAB_CI", raising=False)
    return monkeypatch


def _add_origin(repo: Path, url: str) -> None:
    subprocess.run(["git", "remote", "add", "origin", url], cwd=repo, check=True)


def _github_actions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repository: str, default_branch: str) -> None:
    payload = tmp_path / "event.json"
    payload.write_text(json.dumps({"repository": {"default_branch": default_branch}}), encoding="utf-8")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(payload))


def test_single_ref_checkout_uses_github_actions_default_branch(
    temp_git_repo: Path, tmp_path: Path, no_ci: pytest.MonkeyPatch
) -> None:
    """A checkout made by actions/checkout has no origin/HEAD; the event payload names the default branch (#1274)."""
    _add_origin(temp_git_repo, "https://github.com/example/app.git")
    _github_actions(no_ci, tmp_path, "example/app", "master")

    assert cli._detect_default_branch(temp_git_repo) == "master"
    assert audit_org._detect_default_branch(str(temp_git_repo)) == "master"
    assert tools._detect_default_branch(temp_git_repo) == "master"


def test_single_ref_checkout_uses_gitlab_default_branch(temp_git_repo: Path, no_ci: pytest.MonkeyPatch) -> None:
    _add_origin(temp_git_repo, "https://gitlab.com/example/app.git")
    no_ci.setenv("GITLAB_CI", "true")
    no_ci.setenv("CI_SERVER_HOST", "gitlab.com")
    no_ci.setenv("CI_PROJECT_PATH", "example/app")
    no_ci.setenv("CI_DEFAULT_BRANCH", "develop")

    assert cli._detect_default_branch(temp_git_repo) == "develop"


def test_ci_run_for_another_repository_is_not_used(
    temp_git_repo: Path, tmp_path: Path, no_ci: pytest.MonkeyPatch
) -> None:
    """A CI job auditing a checkout of another repository does not take its own default branch."""
    _add_origin(temp_git_repo, "https://github.com/example/app.git")
    _github_actions(no_ci, tmp_path, "example/other", "master")

    assert cli._detect_default_branch(temp_git_repo) == "main"


def test_checkout_transport_configuration_is_not_run(
    temp_git_repo: Path, tmp_path: Path, no_ci: pytest.MonkeyPatch
) -> None:
    """Detection starts no git transport, so the checkout's core.sshCommand never runs (#617)."""
    marker = tmp_path / "ran"
    _add_origin(temp_git_repo, "ssh://example.invalid/x.git")
    subprocess.run(
        ["git", "config", "core.sshCommand", f"sh -c 'touch {marker.as_posix()}; exit 1' --"],
        cwd=temp_git_repo,
        check=True,
    )

    assert cli._detect_default_branch(temp_git_repo) == "main"
    assert not marker.exists()
