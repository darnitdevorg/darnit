"""Unit tests for the conformance contract models (#390)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from darnit.conformance import (
    ConformanceReport,
    ControlDrift,
    ControlResult,
    FixtureOutcome,
    contract_errors,
)

BASE = {"id": "X-01", "status": "PASS", "details": "ok", "level": 1}


def _result(**overrides):
    return {**BASE, **overrides}


@pytest.mark.unit
class TestControlResult:
    def test_minimal_result_conforms(self):
        assert ControlResult.model_validate(BASE).status == "PASS"

    def test_unknown_keys_are_kept(self):
        result = ControlResult.model_validate(_result(when="ci", assertion={"outcome": "honored"}))
        assert result.model_extra == {"when": "ci", "assertion": {"outcome": "honored"}}

    @pytest.mark.parametrize(
        ("status", "extra"),
        [(status, {}) for status in ["PASS", "FAIL", "WARN", "N/A", "ERROR"]]
        + [
            ("PENDING", {"pending": {"kind": "llm_judgment"}}),
            ("PENDING", {"pending": {"kind": "confirmation"}, "candidate": {"status": "PASS"}}),
        ],
    )
    def test_shipped_result_wire_shape_conforms(self, status, extra):
        from darnit.sieve.models import SieveResult

        result = SieveResult(control_id="X-01", status=status, message="checked", level=1, **extra)
        assert ControlResult.model_validate(result.to_legacy_dict()).status == status

    @pytest.mark.parametrize("missing", ["id", "status", "details", "level"])
    def test_required_keys(self, missing):
        raw = dict(BASE)
        del raw[missing]
        with pytest.raises(ValidationError):
            ControlResult.model_validate(raw)

    @pytest.mark.parametrize("status", ["PENDING_LLM", "pass", "UNKNOWN"])
    def test_status_must_be_known(self, status):
        with pytest.raises(ValidationError):
            ControlResult.model_validate(_result(status=status))

    def test_authority_must_be_known(self):
        with pytest.raises(ValidationError):
            ControlResult.model_validate(_result(authority="trusted"))

    @pytest.mark.parametrize("level", [True, "1", 1.0])
    def test_level_must_be_an_integer(self, level):
        with pytest.raises(ValidationError):
            ControlResult.model_validate(_result(level=level))

    @pytest.mark.parametrize("error", [None, {"class": "network"}, {"cause": "boom"}])
    def test_error_needs_class_and_cause(self, error):
        with pytest.raises(ValidationError, match="ERROR"):
            ControlResult.model_validate(_result(status="ERROR", error=error))

    def test_error_with_class_and_cause_conforms(self):
        ControlResult.model_validate(_result(status="ERROR", error={"class": "network", "cause": "timeout"}))

    @pytest.mark.parametrize("pending", [None, {}, {"kind": "later"}])
    def test_pending_needs_known_kind(self, pending):
        with pytest.raises(ValidationError, match="pending.kind"):
            ControlResult.model_validate(_result(status="PENDING", pending=pending))

    def test_confirmation_pending_needs_candidate(self):
        with pytest.raises(ValidationError, match="candidate"):
            ControlResult.model_validate(_result(status="PENDING", pending={"kind": "confirmation"}))
        ControlResult.model_validate(
            _result(status="PENDING", pending={"kind": "confirmation"}, candidate={"status": "PASS"})
        )


@pytest.mark.unit
class TestContractErrors:
    def test_conforming_results(self):
        assert contract_errors([BASE, _result(id="X-02", status="FAIL")]) == []

    def test_reports_each_bad_result_by_id(self):
        errors = contract_errors([_result(status="ERROR"), _result(id="X-02", level="high")])
        assert len(errors) == 2
        assert errors[0].startswith("X-01:")
        assert errors[1].startswith("X-02: level")

    def test_result_without_id_is_labelled_by_position(self):
        assert contract_errors([{"status": "PASS"}])[0].startswith("#0:")

    def test_duplicate_control(self):
        assert contract_errors([BASE, BASE]) == ["X-01: reported more than once"]

    def test_declared_control_missing_from_both_paths_is_reported(self):
        assert contract_errors([BASE], expected_control_ids=["X-01", "X-02"]) == ["X-02: missing from audit results"]


def _fixture(name="f", drift=(), errors=()):
    return FixtureOutcome(
        fixture=name, controls_compared=3, agreements=3 - len(drift), drift=list(drift), contract_errors=list(errors)
    )


def _report(fixtures):
    return ConformanceReport(
        tier="tier1",
        reference_client="mcp_tool",
        candidate_client="harness",
        darnit_version="0.0.0",
        fixtures=fixtures,
    )


@pytest.mark.unit
class TestConformanceReport:
    def test_passes_with_only_allowed_drift(self):
        allowed = ControlDrift(control_id="X", reference_status="PENDING", candidate_status="PASS", allowed=True)
        assert _report([_fixture(drift=[allowed])]).passed

    def test_disallowed_drift_fails(self):
        bad = ControlDrift(control_id="X", reference_status="PASS", candidate_status="FAIL", allowed=False)
        report = _report([_fixture("a"), _fixture("b", drift=[bad])])
        assert not report.passed
        assert [f.passed for f in report.fixtures] == [True, False]

    def test_contract_errors_fail(self):
        assert not _report([_fixture(errors=["X-01: level: bad"])]).passed

    def test_empty_run_does_not_pass(self):
        assert not _report([]).passed

    def test_fixture_with_no_comparisons_does_not_pass(self):
        empty = FixtureOutcome(fixture="empty", controls_compared=0, agreements=0)
        assert not _report([empty]).passed

    @pytest.mark.parametrize("agreements", [2, 4])
    def test_inconsistent_counts_do_not_pass(self, agreements):
        fixture = FixtureOutcome(fixture="f", controls_compared=3, agreements=agreements)
        assert not _report([fixture]).passed

    @pytest.mark.parametrize("candidate", ["FAIL", "<MISSING>", "UNKNOWN"])
    def test_allowed_flag_cannot_hide_invalid_drift(self, candidate):
        reference = "PASS" if candidate == "FAIL" else "PENDING"
        drift = ControlDrift(control_id="X", reference_status=reference, candidate_status=candidate, allowed=True)
        assert not _report([_fixture(drift=[drift])]).passed

    def test_tier2_does_not_allow_pending_resolution_drift(self):
        drift = ControlDrift(control_id="X", reference_status="PENDING", candidate_status="PASS", allowed=True)
        report = _report([_fixture(drift=[drift])]).model_copy(update={"tier": "tier2"})
        assert not report.passed

    def test_duplicate_fixtures_do_not_pass(self):
        assert not _report([_fixture(), _fixture()]).passed

    def test_duplicate_drift_ids_do_not_count_as_two_controls(self):
        drift = ControlDrift(control_id="X", reference_status="PENDING", candidate_status="PASS", allowed=True)
        assert not _report([_fixture(drift=[drift, drift])]).passed

    def test_suite_failure_does_not_pass(self):
        report = ConformanceReport(
            tier="tier1",
            reference_client="mcp_tool",
            candidate_client="harness",
            darnit_version="0.0.0",
            fixtures=[_fixture()],
            suite_errors=["pytest exited with status 1"],
        )
        assert not report.passed

    def test_json_round_trip_keeps_verdict(self):
        report = _report([_fixture()])
        dumped = report.model_dump(mode="json")
        assert dumped["passed"] is True
        assert dumped["fixtures"][0]["passed"] is True
        assert ConformanceReport.model_validate(dumped) == report

    def test_stored_verdict_is_recomputed(self):
        bad = ControlDrift(control_id="X", reference_status="PASS", candidate_status="FAIL", allowed=False)
        dumped = _report([_fixture(drift=[bad])]).model_dump(mode="json")
        dumped["passed"] = True
        dumped["fixtures"][0]["passed"] = True
        assert not ConformanceReport.model_validate(dumped).passed
