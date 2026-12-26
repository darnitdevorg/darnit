"""The audited repository decides ``platform``, not another remote (#1272).

Controls gated on ``when = { platform = "github" }`` are N/A for a repository
hosted elsewhere, and N/A is excluded from compliance. The platform must
therefore be the audited repository's: the target the operator named, or
the remote the owner and name come from (origin before upstream, #344).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from darnit.tools.audit import run_sieve_audit

pytestmark = pytest.mark.integration

# Level 1 controls gated on platform = "github" (no other when key).
GITHUB_CONTROLS = ["OSPS-AC-03.01", "OSPS-QA-01.01"]


def _repo(tmp_path: Path, **remotes: str) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    for name, url in remotes.items():
        subprocess.run(["git", "-C", str(path), "remote", "add", name, url], check=True)
    return path


def _statuses(repo: Path, target: str | None = None) -> dict[str, str]:
    results, _ = run_sieve_audit(
        owner="octocat",
        repo="Hello-World",
        local_path=str(repo),
        default_branch="main",
        level=1,
        control_ids=GITHUB_CONTROLS,
        framework_name="openssf-baseline",
        target=target,
        write_cache=False,
    )
    return {r["id"]: r["status"] for r in results}


def test_a_gitlab_upstream_does_not_make_github_controls_not_applicable(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        origin="https://github.com/octocat/Hello-World.git",
        upstream="https://gitlab.com/example-group/demo.git",
    )

    statuses = _statuses(repo)

    assert set(statuses) == set(GITHUB_CONTROLS)
    assert "N/A" not in statuses.values()


def test_a_named_github_target_is_audited_as_github(tmp_path: Path) -> None:
    repo = _repo(tmp_path, origin="https://gitlab.com/example-group/demo.git")

    statuses = _statuses(repo, target="github.com/octocat/hello-world")

    assert set(statuses) == set(GITHUB_CONTROLS)
    assert "N/A" not in statuses.values()


def test_a_gitlab_repository_still_skips_github_controls(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        origin="https://gitlab.com/example-group/demo.git",
        upstream="https://github.com/octocat/Hello-World.git",
    )

    assert set(_statuses(repo).values()) == {"N/A"}
