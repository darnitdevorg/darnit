"""Tier 1 conftest: fixture auto-discovery + prepared-fixture helper (T012).

Auto-discovers `tests/darnit/conformance/fixtures/<name>/parity.toml` and
parametrizes `fixture_dir`. Provides `prepared_fixture`, the raw
`mcp_tool_payload` and `harness_report`, and their normalized `mcp_tool_result`
and `harness_result` pytest fixtures that materialize a git-initialized
copy of the fixture and run both audit paths against it.

HC1 fix: fixtures are copied to `tmp_path` and git-initialized before
either path is invoked, because `HarnessRun._initial_audit` ->
`prepare_audit` -> `detect_repo_from_git` requires a git repo.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from darnit.core.llm_step import LLMJudgment, MockLLMStep
from darnit.harness.driver import HarnessRun
from darnit.harness.report import HarnessReport
from darnit_baseline.tools import audit_openssf_baseline
from tests.darnit.conformance.tier1.comparator import AuditResult

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"

_CONFTEST_DIR = Path(__file__).parent.resolve()


def pytest_collection_modifyitems(config: pytest.Config, items: list) -> None:
    """Auto-mark every test in tier1/ as `integration` (PR #370 review fix).

    Parity tests spin up the full harness against a git-initialized
    fixture repo, so they never satisfy the `unit` marker's contract.
    Without an explicit mark, CI's `-m unit / -m integration` split
    silently deselected the whole suite.

    The `items` list pytest passes here contains EVERY collected test
    in the workspace, not just items under this conftest. Only mark
    items whose file path is under ``_CONFTEST_DIR`` -- otherwise this
    hook silently applies the `integration` marker to unrelated tests
    (see issue #395: a `@pytest.mark.upstream` canary got collected
    under `-m integration` because of the previous unscoped iteration).
    """
    integration_mark = pytest.mark.integration
    for item in items:
        try:
            item_path = Path(str(item.fspath)).resolve()
        except (OSError, ValueError):
            continue
        if _CONFTEST_DIR == item_path or _CONFTEST_DIR in item_path.parents:
            item.add_marker(integration_mark)


@pytest.fixture(autouse=True)
def _ensure_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The harness's credential check requires ANTHROPIC_API_KEY; set a
    dummy value so tests that don't exercise missing-key paths run cleanly."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")


def _discover_fixtures() -> list[Path]:
    if not FIXTURES_DIR.exists():
        return []
    return sorted(p for p in FIXTURES_DIR.iterdir() if p.is_dir() and (p / "parity.toml").exists())


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Auto-discover fixtures for any test that requests `fixture_dir`."""
    if "fixture_dir" in metafunc.fixturenames:
        fixtures = _discover_fixtures()
        metafunc.parametrize(
            "fixture_dir",
            fixtures,
            ids=[f.name for f in fixtures],
        )


@pytest.fixture
def prepared_fixture(
    fixture_dir: Path,
    tmp_path: Path,
) -> Path:
    """Copy the fixture into tmp_path and git-init it (HC1).

    HarnessRun and audit_openssf_baseline both call prepare_audit which
    requires the target directory to be a git repo. Static fixture dirs
    under tests/darnit/conformance/fixtures/ are NOT git-initialized, so we
    copy them to a tmp_path and initialize there.
    """
    dest = tmp_path / fixture_dir.name
    shutil.copytree(fixture_dir, dest)
    subprocess.run(
        ["git", "init", "--initial-branch=main", "-q"],
        cwd=dest,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-q",
            "-m",
            "init",
        ],
        cwd=dest,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "remote",
            "add",
            "origin",
            "https://github.com/fake-owner/fake-repo.git",
        ],
        cwd=dest,
        check=True,
        capture_output=True,
    )
    return dest


@pytest.fixture
def mcp_tool_payload(prepared_fixture: Path) -> dict:
    """Invoke audit_openssf_baseline directly; return its JSON payload."""
    raw = audit_openssf_baseline(
        local_path=str(prepared_fixture),
        level=3,
        output_format="json",
        attest=False,
        prefer_upstream=False,
    )
    return json.loads(raw)


@pytest.fixture
def mcp_tool_result(mcp_tool_payload: dict) -> AuditResult:
    """The MCP tool's payload, normalized for comparison."""
    return AuditResult.from_mcp_json(mcp_tool_payload)


@pytest.fixture
def harness_report(prepared_fixture: Path) -> HarnessReport:
    """Run HarnessRun with MockLLMStep=inconclusive; return its report."""
    mock = MockLLMStep(
        LLMJudgment(
            outcome="inconclusive",
            confidence=0.0,
            reasoning="tier1-mock: no LLM decision",
        )
    )
    # The MCP side is `audit_openssf_baseline`; name the same framework so
    # the harness does not depend on anything in the fixture selecting it.
    run = HarnessRun(
        local_path=str(prepared_fixture),
        framework_name="openssf-baseline",
        level=3,
        llm_step=mock,
        per_call_timeout_s=5,
        total_run_timeout_s=30,
    )
    return asyncio.new_event_loop().run_until_complete(run.run())


@pytest.fixture
def harness_result(harness_report: HarnessReport) -> AuditResult:
    """The harness report, normalized for comparison."""
    return AuditResult.from_harness_report(harness_report)
