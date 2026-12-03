"""Compatibility shim: the corpus runner now lives in ``darnit.testing.corpus``.

The OpenSSF Baseline corpus used to own this runner, which made it the only
plugin able to measure its steps against labelled fixtures. It is now part of
``darnit-core`` so every plugin can use it. This module keeps the old import
path working for existing tests and scripts; new code should import from
:mod:`darnit.testing` directly.

``CORPUS_ROOT`` and ``KNOWN_FALSE_PASS_FILE`` remain here because they name
this corpus's files, not the toolkit's.
"""

from __future__ import annotations

from pathlib import Path

from darnit.testing.corpus import (  # noqa: F401
    ControlOutcome,
    CorpusError,
    CorpusReport,
    Fixture,
    FixtureRun,
    Framework,
    KnownFalsePass,
    Label,
    StepObservation,
    StepRow,
    StepSummary,
    Violation,
    framework_from_toml,
    gate,
    judge_control,
    judge_step,
    load_fixture,
    load_framework,
    measure,
    run_fixture,
)
from darnit.testing.corpus import (
    corpus_version as _corpus_version,
)
from darnit.testing.corpus import (
    fixture_dirs as _fixture_dirs,
)
from darnit.testing.corpus import (
    load_fixtures as _load_fixtures,
)
from darnit.testing.corpus import (
    load_known_false_pass as _load_known_false_pass,
)
from darnit.testing.corpus import (
    run_corpus as _run_corpus,
)

CORPUS_ROOT = Path(__file__).resolve().parent
KNOWN_FALSE_PASS_FILE = CORPUS_ROOT / "known_false_pass.toml"


def run_corpus(framework: Framework, root: Path = CORPUS_ROOT) -> CorpusReport:
    """``darnit.testing.corpus.run_corpus`` defaulted to this corpus."""
    return _run_corpus(framework, root)


def fixture_dirs(root: Path = CORPUS_ROOT) -> list[Path]:
    """``darnit.testing.corpus.fixture_dirs`` defaulted to this corpus."""
    return _fixture_dirs(root)


def load_fixtures(root: Path = CORPUS_ROOT) -> list[Fixture]:
    """``darnit.testing.corpus.load_fixtures`` defaulted to this corpus."""
    return _load_fixtures(root)


def corpus_version(root: Path = CORPUS_ROOT) -> str:
    """``darnit.testing.corpus.corpus_version`` defaulted to this corpus."""
    return _corpus_version(root)


def load_known_false_pass(path: Path = KNOWN_FALSE_PASS_FILE) -> list[KnownFalsePass]:
    """``darnit.testing.corpus.load_known_false_pass`` defaulted to this corpus."""
    return _load_known_false_pass(path)


__all__ = [
    "CORPUS_ROOT",
    "KNOWN_FALSE_PASS_FILE",
    "CorpusError",
    "CorpusReport",
    "ControlOutcome",
    "Fixture",
    "FixtureRun",
    "Framework",
    "KnownFalsePass",
    "Label",
    "StepObservation",
    "StepRow",
    "StepSummary",
    "Violation",
    "corpus_version",
    "fixture_dirs",
    "framework_from_toml",
    "gate",
    "judge_control",
    "judge_step",
    "load_fixture",
    "load_fixtures",
    "load_framework",
    "load_known_false_pass",
    "measure",
    "run_corpus",
    "run_fixture",
]
