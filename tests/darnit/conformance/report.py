"""Build and write the conformance report for a suite run (#390).

Each comparison records a :class:`FixtureOutcome`. At the end of the
session the outcomes become one :class:`ConformanceReport`, written as JSON
under ``parity-artifacts/`` so an onboarding PR can attach it. Set
``DARNIT_CONFORMANCE_REPORT`` to choose another path.
"""

from __future__ import annotations

import os
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Literal

from darnit.conformance import ConformanceReport, ControlDrift, FixtureOutcome
from tests.darnit.conformance.tier1.comparator import ParityReport

REPORT_ENV = "DARNIT_CONFORMANCE_REPORT"


def darnit_version() -> str:
    try:
        return version("darnit-core")
    except PackageNotFoundError:
        return "unknown"


def fixture_outcome(parity: ParityReport, contract_errors: list[str]) -> FixtureOutcome:
    """Turn a comparator report plus contract errors into a typed outcome."""
    return FixtureOutcome(
        fixture=parity.fixture_name,
        controls_compared=parity.total_controls,
        agreements=parity.agreements,
        drift=[
            ControlDrift(
                control_id=d.control_id,
                reference_status=d.mcp_status,
                candidate_status=d.harness_status,
                allowed=d.is_allowed_drift,
                note=d.note,
            )
            for d in parity.drifts
        ],
        contract_errors=contract_errors,
    )


def build_report(
    outcomes: list[FixtureOutcome],
    *,
    tier: Literal["tier1", "tier2"],
    reference_client: str,
    candidate_client: str,
    suite_errors: list[str] | None = None,
) -> ConformanceReport:
    return ConformanceReport(
        tier=tier,
        reference_client=reference_client,
        candidate_client=candidate_client,
        darnit_version=darnit_version(),
        fixtures=sorted(outcomes, key=lambda o: o.fixture),
        suite_errors=suite_errors or [],
    )


def write_report(report: ConformanceReport, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path


def report_path_from_env() -> Path:
    value = os.environ.get(REPORT_ENV, "").strip()
    return Path(value) if value else Path("parity-artifacts/conformance-report.json")
