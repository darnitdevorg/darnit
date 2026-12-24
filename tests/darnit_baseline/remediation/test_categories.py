"""Unknown remediation categories fail loudly instead of claiming all controls pass."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from darnit_baseline.remediation.orchestrator import (
    DOMAIN_PREFIXES,
    _format_no_failures_report,
    _resolve_categories_to_control_ids,
    remediate_audit_findings,
)


@pytest.mark.unit
def test_resolve_unknown_category_raises_with_valid_names() -> None:
    from darnit_baseline.remediation.orchestrator import _get_framework_config

    framework = _get_framework_config()
    assert framework is not None
    with pytest.raises(ValueError, match="Unknown remediation category") as excinfo:
        _resolve_categories_to_control_ids(["typo"], framework)
    text = str(excinfo.value)
    assert "'typo'" in text
    assert all(name in text for name in DOMAIN_PREFIXES)


@pytest.mark.unit
def test_empty_scope_does_not_claim_all_controls_passing() -> None:
    results = [{"id": "OSPS-DO-01.01", "status": "FAIL"}]

    report = _format_no_failures_report(results, allowed_ids=set())

    assert "all controls are passing" not in report.markdown
    assert "No controls matched the requested scope" in report.markdown


@pytest.mark.unit
@pytest.mark.parametrize(
    "kwargs",
    [{}, {"allowed_ids": set()}, {"profile_ids": set()}],
)
def test_empty_audit_results_do_not_claim_all_controls_passing(kwargs: dict[str, set[str]]) -> None:
    report = _format_no_failures_report([], **kwargs)

    assert "all controls are passing" not in report.markdown
    assert "no controls were verified as passing" in report.markdown


@pytest.mark.unit
def test_remediate_unknown_category_returns_error_without_running_audit(tmp_path: Path) -> None:
    with (
        patch(
            "darnit_baseline.remediation.orchestrator.validate_local_path",
            return_value=(str(tmp_path), None),
        ),
        patch("darnit.core.utils.detect_owner_repo", return_value=("org", "repo")),
        patch(
            "darnit_baseline.remediation.orchestrator._run_baseline_checks",
            side_effect=AssertionError("audit must not run for an unknown category"),
        ),
    ):
        report = remediate_audit_findings(
            local_path=str(tmp_path), categories=["documentation", "typo"], dry_run=True
        )

    assert "unknown remediation category" in report.lower()
    assert "'typo'" in report
    assert "access_control" in report
    assert "all controls are passing" not in report


@pytest.mark.unit
def test_category_remediation_stops_when_audit_fails(tmp_path: Path) -> None:
    with (
        patch(
            "darnit_baseline.remediation.orchestrator.validate_local_path",
            return_value=(str(tmp_path), None),
        ),
        patch("darnit.core.utils.detect_owner_repo", return_value=("org", "repo")),
        patch("darnit.tools.audit.read_full_audit_cache", return_value=None),
        patch(
            "darnit_baseline.remediation.orchestrator._run_baseline_checks",
            return_value=(None, "audit endpoint unavailable"),
        ),
        patch(
            "darnit_baseline.remediation.orchestrator._apply_control_remediation",
            side_effect=AssertionError("no control may be remediated without audit results"),
        ) as mock_apply,
    ):
        report = remediate_audit_findings(
            local_path=str(tmp_path), categories=["documentation"], dry_run=False
        )

    assert "Error running audit: audit endpoint unavailable" in report
    assert "Would Apply" not in report
    mock_apply.assert_not_called()
