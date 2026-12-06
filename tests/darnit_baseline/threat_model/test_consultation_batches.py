"""Issue #164: consultation findings are batched by query and file."""

from __future__ import annotations

from darnit_baseline.remediation.orchestrator import _consultation_lines
from darnit_baseline.threat_model.discovery_models import (
    CandidateFinding,
    CodeSnippet,
    FindingSource,
    Location,
)
from darnit_baseline.threat_model.models import StrideCategory
from darnit_baseline.threat_model.remediation import _build_llm_consultation

SUBPROCESS = "python.sink.subprocess_run"
FILE_OPEN = "python.sink.file_open"


def _finding(
    line: int,
    *,
    file: str = "src/git_operations.py",
    query_id: str = SUBPROCESS,
    severity: int = 6,
    confidence: float = 0.8,
    category: StrideCategory = StrideCategory.TAMPERING,
) -> CandidateFinding:
    return CandidateFinding(
        category=category,
        title=f"{query_id} call",
        source=FindingSource.TREE_SITTER_STRUCTURAL,
        primary_location=Location(file=file, line=line, column=1, end_line=line, end_column=20),
        related_assets=(),
        code_snippet=CodeSnippet(lines=("subprocess.run(args)",), start_line=line, marker_line=line),
        severity=severity,
        confidence=confidence,
        rationale="test rationale",
        query_id=query_id,
    )


def _consult(findings: list[CandidateFinding], **kwargs) -> dict:
    return _build_llm_consultation(findings, "docs/threatmodel/SUMMARY.md", **kwargs)


class TestReviewBatches:
    def test_same_query_in_same_file_is_one_batch(self) -> None:
        lines = [393, 45, 53, 68, 98, 209, 295, 382]
        consultation = _consult([_finding(n) for n in lines])

        (batch,) = consultation["review_batches"]
        assert consultation["total_batches"] == 1
        assert batch["count"] == 8
        assert batch["file"] == "src/git_operations.py"
        assert batch["query_id"] == SUBPROCESS
        assert batch["lines"] == sorted(lines)
        assert sorted(batch["finding_indexes"]) == list(range(8))
        assert batch["review_hint"].startswith("8 findings from the same query in the same file")

    def test_findings_to_review_keeps_every_finding(self) -> None:
        findings = [_finding(n) for n in (10, 20, 30)] + [_finding(5, query_id=FILE_OPEN)]
        consultation = _consult(findings)

        assert len(consultation["findings_to_review"]) == consultation["total_findings"] == 4
        indexes = [i for b in consultation["review_batches"] for i in b["finding_indexes"]]
        assert sorted(indexes) == list(range(4))

    def test_indexes_point_at_the_batch_findings(self) -> None:
        findings = [_finding(10), _finding(7, query_id=FILE_OPEN), _finding(20)]
        consultation = _consult(findings)
        items = consultation["findings_to_review"]

        for batch in consultation["review_batches"]:
            for i in batch["finding_indexes"]:
                assert items[i]["query_id"] == batch["query_id"]
                assert items[i]["location"].split(":")[0] == batch["file"]

    def test_same_query_in_two_files_is_two_batches(self) -> None:
        findings = [_finding(1, file="a.py"), _finding(2, file="a.py"), _finding(3, file="b.py")]
        batches = _consult(findings)["review_batches"]

        assert {(b["file"], b["count"]) for b in batches} == {("a.py", 2), ("b.py", 1)}

    def test_two_queries_in_one_file_are_two_batches(self) -> None:
        findings = [_finding(1), _finding(2, query_id=FILE_OPEN)]
        batches = _consult(findings)["review_batches"]

        assert {b["query_id"] for b in batches} == {SUBPROCESS, FILE_OPEN}

    def test_single_finding_batch_keeps_its_own_hint(self) -> None:
        consultation = _consult([_finding(12)])

        (batch,) = consultation["review_batches"]
        assert batch["review_hint"] == consultation["findings_to_review"][0]["review_hint"]

    def test_findings_below_threshold_are_not_batched(self) -> None:
        low = _finding(1, severity=2, confidence=0.5)  # score 1.0, LOW
        kept = _finding(2)
        consultation = _consult([low, kept])

        (batch,) = consultation["review_batches"]
        assert batch["lines"] == [2]
        assert consultation["excluded_below_threshold"] == 1

    def test_batches_are_ordered_by_highest_score(self) -> None:
        findings = [
            _finding(1, file="low.py", severity=3, confidence=0.8),
            _finding(2, file="high.py", severity=9, confidence=0.9),
        ]
        batches = _consult(findings)["review_batches"]

        assert [b["file"] for b in batches] == ["high.py", "low.py"]
        assert batches[0]["severity_band"] == "CRITICAL"

    def test_instructions_mention_batches(self) -> None:
        assert "review_batches" in _consult([_finding(1)])["instructions"]


class TestConsultationReport:
    def _report(self, consultation: dict) -> str:
        result = {"control_id": "OSPS-SA-03.02", "status": "applied", "llm_consultation": consultation}
        return "\n".join(_consultation_lines([result]))

    def test_report_lists_one_line_per_batch(self) -> None:
        findings = [_finding(n) for n in (45, 53, 68)] + [_finding(7, query_id=FILE_OPEN, file="src/io.py")]
        report = self._report(_consult(findings))

        assert "### Findings requiring review (4 in 2 groups)" in report
        assert "`src/git_operations.py` lines 45, 53, 68 |" in report
        assert "(3 findings)" in report
        assert report.count("3 findings from the same query in the same file") == 1

    def test_report_without_batches_lists_each_finding(self) -> None:
        consultation = _consult([_finding(45), _finding(53)])
        del consultation["review_batches"]
        report = self._report(consultation)

        assert "### Findings requiring review (2)" in report
        assert "`src/git_operations.py:45`" in report
        assert "`src/git_operations.py:53`" in report
