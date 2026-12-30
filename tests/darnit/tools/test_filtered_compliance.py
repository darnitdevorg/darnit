"""A filtered audit assesses no level (#981)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from darnit.tools.audit import (
    calculate_compliance,
    count_controls_per_level,
    describe_audit_filter,
    format_results_markdown,
)


def _r(control_id: str, status: str, level: int = 1) -> dict:
    return {"id": control_id, "status": status, "level": level, "details": ""}


RESULTS = [_r("A", "PASS", 1), _r("B", "PASS", 2)]
SUMMARY = {"PASS": 2, "FAIL": 0, "WARN": 0, "N/A": 0, "ERROR": 0, "PENDING": 0, "total": 2}


def test_filtered_results_are_non_compliant_at_every_level() -> None:
    assert calculate_compliance(RESULTS, level=3, filtered=True) == {1: False, 2: False, 3: False}


def test_unfiltered_results_unchanged() -> None:
    assert calculate_compliance(RESULTS, level=2) == {1: True, 2: True}


def test_describe_audit_filter() -> None:
    assert describe_audit_filter() is None
    assert describe_audit_filter(["domain=LE", "level=1"]) == "tags domain=LE, level=1"
    assert describe_audit_filter(["domain=AC"], "access_control") == "profile access_control; tags domain=AC"


def test_count_controls_per_level() -> None:
    controls = [SimpleNamespace(level=1), SimpleNamespace(level=1), SimpleNamespace(level=3), SimpleNamespace()]
    assert count_controls_per_level(controls) == {1: 3, 3: 1}


def _report(**kwargs) -> str:
    return format_results_markdown(
        owner="acme",
        repo="widget",
        results=RESULTS,
        summary=SUMMARY,
        level=2,
        **kwargs,
    )


def test_filtered_report_states_levels_not_assessed() -> None:
    report = _report(
        compliance=calculate_compliance(RESULTS, level=2, filtered=True),
        audit_filter="tags domain=LE",
        controls_per_level={1: 24, 2: 18},
    )

    assert "✅ Compliant" not in report
    assert "- **Level 1:** ➖ Not assessed (filtered audit: 1 of 24 controls ran)" in report
    assert "- **Level 2:** ➖ Not assessed (filtered audit: 1 of 18 controls ran)" in report
    assert "**Filter:** tags domain=LE (a filtered audit assesses no level)" in report


def test_filtered_report_without_totals_counts_what_ran() -> None:
    report = _report(compliance={1: False, 2: False}, audit_filter="tags domain=LE")

    assert "- **Level 1:** ➖ Not assessed (filtered audit: 1 controls ran)" in report


def test_unfiltered_report_unchanged() -> None:
    report = _report(compliance=calculate_compliance(RESULTS, level=2))

    assert "- **Level 1:** ✅ Compliant" in report
    assert "**Filter:**" not in report


@pytest.mark.parametrize(("tags", "compliant"), [("domain=HELLO", False), (None, True)])
def test_builtin_audit_applies_the_filter_to_sarif_and_markdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tags: str | None, compliant: bool
) -> None:
    from darnit.server.tools.builtin_audit import builtin_audit

    results = [_r("HELLO-01.01", "PASS")]
    monkeypatch.setattr(
        "darnit.tools.audit.run_sieve_audit", lambda **_: (results, {**SUMMARY, "PASS": 1, "total": 1})
    )

    def audit(output_format: str) -> str:
        return asyncio.run(
            builtin_audit(
                local_path=str(tmp_path),
                level=1,
                output_format=output_format,
                tags=tags,
                owner="octo",
                repo="hello",
                _framework_name="hello",
            )
        )

    sarif = json.loads(audit("sarif"))
    assert sarif["runs"][0]["properties"]["compliance"] == {"level1": compliant}

    report = audit("markdown")
    assert ("- **Level 1:** ✅ Compliant" in report) is compliant
    assert ("Not assessed (filtered audit: 1 of 1 controls ran)" in report) is not compliant
