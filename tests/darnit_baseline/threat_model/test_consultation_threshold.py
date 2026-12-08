"""Issue #163: low-scoring findings are left out of the model consultation."""

from __future__ import annotations

import pytest

from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus
from darnit_baseline.threat_model.discovery_models import (
    CandidateFinding,
    CodeSnippet,
    FindingSource,
    Location,
)
from darnit_baseline.threat_model.models import StrideCategory
from darnit_baseline.threat_model.remediation import (
    DEFAULT_MIN_SCORE_FOR_CONSULTATION,
    _build_llm_consultation,
    generate_threat_model_handler,
)
from darnit_baseline.threat_model.renderers.common import severity_band


def _finding(severity: int, confidence: float, line: int = 10) -> CandidateFinding:
    return CandidateFinding(
        category=StrideCategory.TAMPERING,
        title=f"finding at {line}",
        source=FindingSource.TREE_SITTER_STRUCTURAL,
        primary_location=Location(file="src/app.py", line=line, column=1, end_line=line, end_column=20),
        related_assets=(),
        code_snippet=CodeSnippet(lines=("open(path)",), start_line=line, marker_line=line),
        severity=severity,
        confidence=confidence,
        rationale="test rationale",
        query_id="python.sink.file_open",
    )


def _locations(consultation: dict) -> list[str]:
    return [item["location"] for item in consultation["findings_to_review"]]


class TestBuildLlmConsultation:
    def test_default_threshold_leaves_out_low_findings_only(self) -> None:
        low = _finding(severity=5, confidence=0.3, line=1)  # score 1.5: LOW
        medium_floor = _finding(severity=5, confidence=0.4, line=2)  # score 2.0: MEDIUM, the issue's file-open case
        consultation = _build_llm_consultation([low, medium_floor], "THREAT_MODEL.md")

        assert _locations(consultation) == ["src/app.py:2"]
        assert consultation["excluded_below_threshold"] == 1
        assert consultation["min_score_for_consultation"] == DEFAULT_MIN_SCORE_FOR_CONSULTATION == 2.0
        assert "1 finding(s) scoring below 2.0" in consultation["instructions"]

    def test_default_threshold_matches_the_medium_band_floor(self) -> None:
        """Every finding the threat model labels MEDIUM or above is reviewed; every LOW one is not."""
        findings = [
            _finding(severity=sev, confidence=conf, line=n)
            for n, (sev, conf) in enumerate([(s, c / 10) for s in range(1, 11) for c in range(0, 11)], start=1)
        ]
        consultation = _build_llm_consultation(findings, "THREAT_MODEL.md")
        reviewed = {item["location"] for item in consultation["findings_to_review"]}
        for f in findings:
            location = f"{f.primary_location.file}:{f.primary_location.line}"
            assert (location in reviewed) == (severity_band(f.severity, f.confidence) != "LOW")

    def test_configured_threshold_is_inclusive(self) -> None:
        at = _finding(severity=5, confidence=0.5)  # score 2.5
        consultation = _build_llm_consultation([at], "THREAT_MODEL.md", min_score=2.5)
        assert consultation["total_findings"] == 1
        assert consultation["excluded_below_threshold"] == 0

    def test_zero_threshold_keeps_everything(self) -> None:
        findings = [_finding(severity=1, confidence=0.1, line=n) for n in range(1, 4)]
        consultation = _build_llm_consultation(findings, "THREAT_MODEL.md", min_score=0.0)
        assert consultation["total_findings"] == 3
        assert consultation["excluded_below_threshold"] == 0
        assert "scoring below" not in consultation["instructions"]

    def test_summary_counts_only_reviewed_findings(self) -> None:
        findings = [_finding(severity=5, confidence=0.3, line=1), _finding(severity=9, confidence=0.9, line=2)]
        consultation = _build_llm_consultation(findings, "THREAT_MODEL.md")
        assert consultation["summary"]["by_severity"] == {"CRITICAL": 1}


class TestHandlerConfig:
    def _context(self, tmp_path) -> HandlerContext:
        return HandlerContext(local_path=str(tmp_path), owner="o", repo="r", control_id="OSPS-SA-03.02")

    @pytest.mark.parametrize(
        ("config", "expected"),
        [({}, DEFAULT_MIN_SCORE_FOR_CONSULTATION), ({"min_score_for_consultation": "0"}, 0.0)],
    )
    def test_handler_records_threshold_in_consultation(self, tmp_path, config, expected) -> None:
        result = generate_threat_model_handler({"path": "THREAT_MODEL.md", **config}, self._context(tmp_path))
        assert result.evidence["action"] == "created"
        assert result.evidence["llm_consultation"]["min_score_for_consultation"] == expected

    @pytest.mark.parametrize("bad", ["high", None, "nan", float("inf")])
    def test_invalid_threshold_is_an_error(self, tmp_path, bad) -> None:
        result = generate_threat_model_handler(
            {"path": "THREAT_MODEL.md", "min_score_for_consultation": bad},
            self._context(tmp_path),
        )
        assert result.status == HandlerResultStatus.ERROR
        assert "min_score_for_consultation" in result.message


_FRAMEWORK_TOML = """
[metadata]
name = "tm-threshold-test"
display_name = "Threat model threshold test"
version = "0.1.0"
spec_version = "test v0.1"

[controls."TM-01.01"]
name = "ThreatModel"
description = "Repository has a threat model."
tags = { level = 1, domain = "TM" }

[[controls."TM-01.01".passes]]
handler = "manual"
steps = ["Check for a threat model."]

[controls."TM-01.01".remediation]
safe = true

[[controls."TM-01.01".remediation.handlers]]
handler = "generate_threat_model"
path = "docs/threatmodel/SUMMARY.md"
{extra}
"""


class TestFrameworkTomlLoading:
    """The key is a declared setting, so a framework TOML can set it (feature 044)."""

    @pytest.fixture(autouse=True)
    def _register(self) -> None:
        from darnit_baseline.implementation import OSPSBaselineImplementation

        OSPSBaselineImplementation().register_handlers()

    def _load(self, tmp_path, extra: str):
        from darnit.config.control_loader import load_controls_from_toml

        path = tmp_path / "framework.toml"
        path.write_text(_FRAMEWORK_TOML.replace("{extra}", extra), encoding="utf-8")
        return load_controls_from_toml(path)

    def test_toml_step_accepts_min_score_for_consultation(self, tmp_path) -> None:
        from darnit.config import load_framework_config

        controls = self._load(tmp_path, "min_score_for_consultation = 2.5")
        assert [c.control_id for c in controls] == ["TM-01.01"]
        config = load_framework_config(tmp_path / "framework.toml")
        (step,) = config.controls["TM-01.01"].remediation.handlers
        assert step.model_dump()["min_score_for_consultation"] == 2.5

    def test_toml_step_still_rejects_unknown_keys(self, tmp_path) -> None:
        from darnit.core.errors import AuthorityViolation

        with pytest.raises(AuthorityViolation, match="unknown step key 'min_confidence_for_consultation'"):
            self._load(tmp_path, "min_confidence_for_consultation = 2.5")
