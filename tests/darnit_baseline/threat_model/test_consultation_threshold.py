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
    def test_default_threshold_drops_findings_below_it(self) -> None:
        low = _finding(severity=5, confidence=0.4, line=1)  # score 2.0: the issue's file-open case
        kept = _finding(severity=5, confidence=0.6, line=2)  # score 3.0
        consultation = _build_llm_consultation([low, kept], "THREAT_MODEL.md")

        assert _locations(consultation) == ["src/app.py:2"]
        assert consultation["total_findings"] == 1
        assert consultation["excluded_below_threshold"] == 1
        assert consultation["min_score_for_consultation"] == DEFAULT_MIN_SCORE_FOR_CONSULTATION
        assert "1 finding(s) scoring below 2.5" in consultation["instructions"]

    def test_finding_exactly_at_threshold_is_kept(self) -> None:
        at = _finding(severity=5, confidence=0.5)  # score 2.5
        consultation = _build_llm_consultation([at], "THREAT_MODEL.md")
        assert consultation["total_findings"] == 1
        assert consultation["excluded_below_threshold"] == 0

    def test_zero_threshold_keeps_everything(self) -> None:
        findings = [_finding(severity=1, confidence=0.1, line=n) for n in range(1, 4)]
        consultation = _build_llm_consultation(findings, "THREAT_MODEL.md", min_score=0.0)
        assert consultation["total_findings"] == 3
        assert consultation["excluded_below_threshold"] == 0
        assert "scoring below" not in consultation["instructions"]

    def test_summary_counts_only_reviewed_findings(self) -> None:
        findings = [_finding(severity=5, confidence=0.4, line=1), _finding(severity=9, confidence=0.9, line=2)]
        consultation = _build_llm_consultation(findings, "THREAT_MODEL.md")
        assert consultation["summary"]["by_severity"] == {"CRITICAL": 1}


class TestHandlerConfig:
    def _context(self, tmp_path) -> HandlerContext:
        return HandlerContext(local_path=str(tmp_path), owner="o", repo="r", control_id="OSPS-SA-03.02")

    @pytest.mark.parametrize(
        ("config", "expected"),
        [({}, DEFAULT_MIN_SCORE_FOR_CONSULTATION), ({"min_confidence_for_consultation": "0"}, 0.0)],
    )
    def test_handler_records_threshold_in_consultation(self, tmp_path, config, expected) -> None:
        result = generate_threat_model_handler({"path": "THREAT_MODEL.md", **config}, self._context(tmp_path))
        assert result.evidence["action"] == "created"
        assert result.evidence["llm_consultation"]["min_score_for_consultation"] == expected

    @pytest.mark.parametrize("bad", ["high", None, "nan", float("inf")])
    def test_invalid_threshold_is_an_error(self, tmp_path, bad) -> None:
        result = generate_threat_model_handler(
            {"path": "THREAT_MODEL.md", "min_confidence_for_consultation": bad},
            self._context(tmp_path),
        )
        assert result.status == HandlerResultStatus.ERROR
        assert "min_confidence_for_consultation" in result.message
