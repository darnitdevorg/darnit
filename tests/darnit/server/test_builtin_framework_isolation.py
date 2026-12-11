"""Regression tests for cross-framework isolation in built-in MCP tools (#1054).

In a long-lived MCP server process, running an audit for one framework (which
populates the process-wide ControlRegistry) must not contaminate subsequent
calls to ``builtin_audit`` or ``builtin_list_controls`` — or the persisted
audit cache — for any other framework.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from darnit.config import load_controls_from_effective, load_effective_config_by_name
from darnit.core.audit_cache import read_audit_cache
from darnit.core.utils import RecordedGhApi, set_gh_api_responder
from darnit.server.tools.builtin_audit import builtin_audit
from darnit.server.tools.builtin_list import builtin_list_controls
from darnit.tools.audit import run_sieve_audit

pytestmark = pytest.mark.integration


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """Create a real temporary git repository with an initial commit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test User"], check=True)
    (repo / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    return repo


@pytest.fixture(autouse=True)
def offline_platform():
    previous = set_gh_api_responder(RecordedGhApi({}))
    yield
    set_gh_api_responder(previous)


def _expected_control_ids(framework_name: str) -> list[str]:
    config = load_effective_config_by_name(framework_name)
    controls = load_controls_from_effective(config)
    return sorted(c.control_id for c in controls)


async def _audit_ids(repo: Path, framework_name: str) -> list[str]:
    raw = await builtin_audit(
        local_path=str(repo),
        level=3,
        output_format="json",
        owner="test-owner",
        repo="test-repo",
        _framework_name=framework_name,
    )
    data = json.loads(raw)
    return sorted(r["id"] for r in data["results"])


async def _list_ids(framework_name: str) -> list[str]:
    raw = await builtin_list_controls(_framework_name=framework_name)
    data = json.loads(raw)
    ids: list[str] = []
    for key, value in data.items():
        if key.startswith("level_") and isinstance(value, dict):
            ids.extend(c["id"] for c in value["controls"])
    return sorted(ids)


@pytest.mark.asyncio
async def test_community_spec_isolated_after_openssf_baseline_audit(git_repo: Path) -> None:
    """Issue #1054 reproduction: community-spec must not leak OSPS controls."""
    expected_cs = _expected_control_ids("community-spec")
    expected_osps = _expected_control_ids("openssf-baseline")
    assert len(expected_cs) == 7

    # 1. Cold community-spec audit and list_controls
    cs_audit_cold = await _audit_ids(git_repo, "community-spec")
    cs_list_cold = await _list_ids("community-spec")
    assert cs_audit_cold == expected_cs
    assert cs_list_cold == expected_cs

    # 2. Run openssf-baseline audit in the same process (populates global registry)
    run_sieve_audit(
        owner="test-owner",
        repo="test-repo",
        local_path=str(git_repo),
        default_branch="main",
        level=3,
        stop_on_llm=True,
        framework_name="openssf-baseline",
    )

    # 3. Warm community-spec audit, list_controls, and cache must stay isolated
    cs_audit_warm = await _audit_ids(git_repo, "community-spec")
    cs_list_warm = await _list_ids("community-spec")

    assert cs_audit_warm == expected_cs
    assert cs_list_warm == expected_cs
    assert not set(cs_audit_warm).intersection(expected_osps)
    assert not set(cs_list_warm).intersection(expected_osps)

    # 4. Cached audit results for community-spec must not be contaminated
    cached_cs = read_audit_cache(str(git_repo), expected_framework="community-spec")
    assert cached_cs is not None
    cached_cs_ids = sorted(r["id"] for r in cached_cs["results"])
    assert cached_cs_ids == expected_cs


@pytest.mark.asyncio
@pytest.mark.parametrize("other_framework", ["gittuf", "amber"])
async def test_community_spec_isolated_from_other_frameworks(
    git_repo: Path,
    other_framework: str,
) -> None:
    """Community Spec stays isolated when interleaved with Gittuf or Amber."""
    expected_cs = _expected_control_ids("community-spec")
    expected_other = _expected_control_ids(other_framework)

    # Populate global registry with other_framework via run_sieve_audit
    run_sieve_audit(
        owner="test-owner",
        repo="test-repo",
        local_path=str(git_repo),
        default_branch="main",
        level=3,
        stop_on_llm=True,
        framework_name=other_framework,
    )

    assert await _audit_ids(git_repo, "community-spec") == expected_cs
    assert await _list_ids("community-spec") == expected_cs
    cached_cs = read_audit_cache(str(git_repo), expected_framework="community-spec")
    assert cached_cs is not None
    assert sorted(r["id"] for r in cached_cs["results"]) == expected_cs

    assert await _audit_ids(git_repo, other_framework) == expected_other
    assert await _list_ids(other_framework) == expected_other
    cached_other = read_audit_cache(str(git_repo), expected_framework=other_framework)
    assert cached_other is not None
    assert sorted(r["id"] for r in cached_other["results"]) == expected_other


@pytest.mark.asyncio
async def test_repeated_audits_and_order_independence(git_repo: Path) -> None:
    """Repeated audits in any order produce identical framework-scoped control sets."""
    frameworks = ["community-spec", "gittuf", "amber", "openssf-baseline"]
    expected = {fw: _expected_control_ids(fw) for fw in frameworks}

    # Forward order
    for fw in frameworks:
        assert await _audit_ids(git_repo, fw) == expected[fw]
        assert await _list_ids(fw) == expected[fw]

    # Reverse order (all frameworks already warm in the same process)
    for fw in reversed(frameworks):
        assert await _audit_ids(git_repo, fw) == expected[fw]
        assert await _list_ids(fw) == expected[fw]
        cached = read_audit_cache(str(git_repo), expected_framework=fw)
        assert cached is not None
        assert sorted(r["id"] for r in cached["results"]) == expected[fw]
