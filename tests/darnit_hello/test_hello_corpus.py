"""The starter corpus gate for darnit-hello.

Runs the hello controls against every fixture in ``corpus/`` with the shared
``darnit.testing`` toolkit and fails on a false PASS by a step allowed to
conclude PASS. Copy this module and the corpus directory into your own plugin.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from darnit.testing.corpus import (
    CorpusReport,
    fixture_dirs,
    gate,
    load_framework,
    load_known_false_pass,
    run_corpus,
)

FRAMEWORK = "hello"
CORPUS_ROOT = Path(__file__).resolve().parent / "corpus"
KNOWN_FALSE_PASS = CORPUS_ROOT / "known_false_pass.toml"


@pytest.fixture(scope="module")
def report() -> CorpusReport:
    return run_corpus(load_framework(FRAMEWORK), CORPUS_ROOT)


def test_no_unexpected_false_pass(report: CorpusReport) -> None:
    unexpected, _stale = gate(report, load_known_false_pass(KNOWN_FALSE_PASS))
    assert not unexpected, "false PASS on the corpus:\n" + "\n".join(v.describe() for v in unexpected)


def test_known_false_pass_list_only_shrinks(report: CorpusReport) -> None:
    _unexpected, stale = gate(report, load_known_false_pass(KNOWN_FALSE_PASS))
    assert not stale, f"remove entries that no longer occur from known_false_pass.toml: {stale}"


def test_labels_name_framework_controls(report: CorpusReport) -> None:
    assert not report.unknown_labels, f"labels for controls the framework does not define: {report.unknown_labels}"


def test_every_fixture_is_measured(report: CorpusReport) -> None:
    measured = {c.fixture for c in report.controls}
    missing = sorted(p.name for p in fixture_dirs(CORPUS_ROOT) if p.name not in measured)
    assert not missing, f"fixtures with no measured control: {missing}"


def test_presence_is_evidence_for_the_readme_control(report: CorpusReport) -> None:
    """HELLO-01.01 requires a README that documents the project, not just a file."""
    rows = [r for r in report.rows if r.control_id == "HELLO-01.01" and r.handler == "file_exists"]
    assert rows
    assert all(not r.may_conclude_pass for r in rows)


def test_existence_control_concludes_pass(report: CorpusReport) -> None:
    """HELLO-02.01 requires only that a license file is present."""
    good = {c.control_id: c for c in report.controls if c.fixture == "good"}
    assert good["HELLO-02.01"].status == "PASS"
    assert good["HELLO-02.01"].concluded_by == "file_exists"
