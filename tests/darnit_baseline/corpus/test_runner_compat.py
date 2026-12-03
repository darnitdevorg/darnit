"""The old ``tests.darnit_baseline.corpus.runner`` path still re-exports the toolkit."""

from __future__ import annotations

from darnit.testing import corpus as toolkit
from tests.darnit_baseline.corpus import runner


def test_old_import_path_re_exports_the_shared_toolkit() -> None:
    assert runner.Framework is toolkit.Framework
    assert runner.CorpusReport is toolkit.CorpusReport
    assert runner.run_fixture is toolkit.run_fixture


def test_corpus_paths_stay_with_this_corpus() -> None:
    assert runner.CORPUS_ROOT.name == "corpus"
    assert runner.KNOWN_FALSE_PASS_FILE.parent == runner.CORPUS_ROOT
