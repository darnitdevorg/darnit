"""Mark every test in the conformance suite with ``conformance`` (#390).

``uv run pytest -m conformance`` then runs the whole offline suite: the
Tier 1 path comparison and the Tier 2 backend, parser and diff tests. The
provider-backed Tier 2 run stays in its environment-gated workflows.

As in tier1/ and tier2/, pytest passes every collected item to this hook,
so only items under this directory are marked (#395).
"""

from __future__ import annotations

from pathlib import Path

import pytest

_CONFTEST_DIR = Path(__file__).parent.resolve()


def pytest_collection_modifyitems(config: pytest.Config, items: list) -> None:
    conformance_mark = pytest.mark.conformance
    for item in items:
        try:
            item_path = Path(str(item.fspath)).resolve()
        except (OSError, ValueError):
            continue
        if _CONFTEST_DIR in item_path.parents:
            item.add_marker(conformance_mark)


_OUTCOMES = pytest.StashKey[list]()


@pytest.fixture(scope="session")
def conformance_outcomes(request: pytest.FixtureRequest) -> list:
    """Tier 1 fixture outcomes recorded during this session."""
    return request.config.stash.setdefault(_OUTCOMES, [])


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Write the Tier 1 conformance report, including failed or empty sessions."""
    from tests.darnit.conformance.report import build_report, report_path_from_env, write_report

    path = report_path_from_env()
    report = build_report(
        session.config.stash.get(_OUTCOMES, []),
        tier="tier1",
        reference_client="mcp_tool",
        candidate_client="harness",
        suite_errors=[f"pytest exited with status {int(exitstatus)}"] if exitstatus else [],
    )
    write_report(report, path)
    verdict = "passed" if report.passed else "FAILED"
    session.config.get_terminal_writer().line(f"darnit conformance report ({verdict}): {path}")
