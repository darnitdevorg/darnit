"""Pending context questions come from the framework being run, not Baseline."""

import pytest

from darnit.config.context_storage import get_pending_context
from darnit.harness.driver import HarnessRun
from darnit.tools.audit import format_results_markdown


def _keys(requests):
    return {r.key for r in requests}


@pytest.fixture
def repo(temp_git_repo):
    return str(temp_git_repo)


def test_plugin_gets_its_own_questions(repo):
    keys = _keys(get_pending_context(repo, framework_name="community-spec"))

    assert "csl_spec_name" in keys
    assert all(k.startswith("csl_") for k in keys)


def test_plugin_without_context_gets_no_questions(repo):
    assert get_pending_context(repo, framework_name="hello") == []


def test_no_framework_name_still_means_baseline(repo):
    assert "maintainers" in _keys(get_pending_context(repo))


def test_harness_asks_its_framework_questions(repo):
    run = HarnessRun(local_path=repo, framework_name="community-spec")

    assert "csl_spec_name" in _keys(run._enumerate_framework_pending())


def test_harness_asks_nothing_for_plugin_without_context(repo, caplog):
    run = HarnessRun(local_path=repo, framework_name="hello")

    with caplog.at_level("DEBUG"):
        assert run._enumerate_framework_pending() == []

    # A failed lookup also returns [], so make sure nothing failed.
    assert "Could not load context definitions" not in caplog.text
    assert "get_pending_context failed" not in caplog.text


def _report(repo, framework_name):
    """A report with a failure, so the remediation section renders before Next Steps."""
    summary = {"PASS": 0, "FAIL": 1, "WARN": 0, "N/A": 0, "ERROR": 0, "total": 1}
    results = [{"id": "X-01", "status": "FAIL", "details": "missing", "level": 1}]
    return format_results_markdown(
        "o", "r", results, summary, {1: False}, 1, local_path=repo, framework_name=framework_name
    )


@pytest.mark.parametrize("framework_name", ["community-spec", "openssf-baseline"])
def test_audit_report_asks_its_framework_questions(repo, framework_name):
    expected = len(get_pending_context(repo, framework_name=framework_name))

    assert f"Confirm project context** ({expected} items needed)" in _report(repo, framework_name)


def test_audit_report_asks_nothing_for_plugin_without_context(repo):
    assert "Confirm project context" not in _report(repo, "hello")
