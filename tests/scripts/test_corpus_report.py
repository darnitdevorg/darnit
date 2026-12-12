"""Regression tests for the corpus report CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from darnit_testkit.corpus import CorpusReport

from scripts import corpus_report


@pytest.mark.unit
@pytest.mark.parametrize(
    ("fixtures", "unknown_labels"),
    [
        pytest.param({}, [], id="empty-corpus"),
        pytest.param(
            {"fixture-a": {"description": "Test fixture", "labels": {"FAIL": 2}}},
            ["fixture-a:UNKNOWN-1", "fixture-a:UNKNOWN-2"],
            id="framework-corpus-mismatch",
        ),
    ],
)
def test_cli_fails_when_no_labeled_controls_are_evaluated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fixtures: dict,
    unknown_labels: list[str],
) -> None:
    """The CLI must not report success when zero labeled controls are evaluated."""
    report = CorpusReport(
        corpus_version="test",
        frameworks=["hello"],
        fixtures=fixtures,
        rows=[],
        steps=[],
        controls=[],
        violations=[],
        unknown_labels=unknown_labels,
    )

    monkeypatch.setattr(corpus_report, "load_framework", lambda _name: object())
    monkeypatch.setattr(corpus_report, "run_corpus", lambda _framework, _root: report)
    monkeypatch.setattr(corpus_report, "load_known_false_pass", lambda _path: [])

    monkeypatch.setattr(
        corpus_report.sys,
        "argv",
        [
            "corpus_report.py",
            "--framework",
            "hello",
            "--corpus",
            str(tmp_path),
            "--known-false-pass",
            str(tmp_path / "known_false_pass.toml"),
            "--format",
            "json",
        ],
    )

    exit_code = corpus_report.main()

    captured = capsys.readouterr()
    data = json.loads(captured.out)

    assert exit_code == 1
    assert data["gate"]["passed"] is False
    assert "No labeled controls were evaluated" in captured.err
