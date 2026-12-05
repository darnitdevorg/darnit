"""The report command must not certify an unrelated or unmeasured corpus."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from scripts import corpus_report
from tests.darnit_baseline.corpus.runner import CorpusReport, load_framework, run_corpus

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("output_format", ["json", "markdown"])
def test_report_rejects_labels_from_another_framework(output_format: str) -> None:
    """Selecting Amber must not certify the default Baseline fixtures."""
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/corpus_report.py"),
            "--framework",
            "amber",
            "--format",
            output_format,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )

    assert result.returncode == 1, result.stderr
    assert "unknown corpus labels" in result.stderr.lower()
    if output_format == "json":
        report = json.loads(result.stdout)
        assert report["unknown_labels"]
        assert report["controls"] == []
        assert report["gate"]["passed"] is False
        assert report["gate"]["errors"]
    else:
        assert "- Result: FAIL" in result.stdout
        assert "unknown corpus labels" in result.stdout.lower()


@pytest.fixture(scope="module")
def baseline_report() -> CorpusReport:
    return run_corpus(load_framework("openssf-baseline"))


@pytest.mark.parametrize("output_format", ["json", "markdown"])
@pytest.mark.parametrize("invalid_case", ["unknown-label", "unmeasured"])
def test_report_rejects_invalid_measurements_when_writing_a_file(
    baseline_report: CorpusReport,
    output_format: str,
    invalid_case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if invalid_case == "unknown-label":
        report = replace(baseline_report, unknown_labels=["example:OTHER-01"])
        diagnostic = "unknown corpus labels"
    else:
        report = replace(baseline_report, fixtures={}, controls=[], rows=[])
        diagnostic = "no labelled control was measured"
    monkeypatch.setattr(corpus_report, "run_corpus", lambda _framework: report)
    output = tmp_path / "report.txt"
    monkeypatch.setattr(sys, "argv", ["corpus_report", "--format", output_format, "--output", str(output)])

    assert corpus_report.main() == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert diagnostic in captured.err.lower()
    content = output.read_text(encoding="utf-8")
    if output_format == "json":
        data = json.loads(content)
        assert data["gate"]["passed"] is False
        assert any(diagnostic in error.lower() for error in data["gate"]["errors"])
    else:
        assert "- Result: FAIL" in content
        assert diagnostic in content.lower()


@pytest.mark.parametrize("output_format", ["json", "markdown"])
def test_report_still_accepts_the_matching_baseline_corpus(
    baseline_report: CorpusReport,
    output_format: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(corpus_report, "run_corpus", lambda _framework: baseline_report)
    monkeypatch.setattr(sys, "argv", ["corpus_report", "--format", output_format])

    assert corpus_report.main() == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    if output_format == "json":
        data = json.loads(captured.out)
        assert data["controls"]
        assert data["gate"]["passed"] is True
    else:
        assert "- Result: PASS" in captured.out
