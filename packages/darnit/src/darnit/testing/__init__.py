"""Framework-neutral testing toolkit for darnit plugins.

The corpus runner in :mod:`darnit.testing.corpus` runs a framework's controls
against a directory of labelled fixtures, offline and deterministically, and
measures each step's conclusions against the labels. A plugin author can use
it to test their checks against known examples, measure their reliability, and
prevent incorrect compliance claims without depending on another plugin.

See ``docs/plugin-authoring/testing-your-plugin.md`` for the fixture format
and a worked example.
"""

from darnit.testing.corpus import (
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
    corpus_version,
    fixture_dirs,
    framework_from_toml,
    gate,
    judge_control,
    judge_step,
    load_fixture,
    load_fixtures,
    load_framework,
    load_known_false_pass,
    measure,
    run_corpus,
    run_fixture,
)
from darnit.testing.stand_in import write_stand_in_tool

__all__ = [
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
    "write_stand_in_tool",
]
