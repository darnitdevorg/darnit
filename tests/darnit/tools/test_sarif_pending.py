import json

from darnit.tools.audit import format_results_sarif


def test_generic_sarif_pending_is_not_a_warning_alert():
    doc = json.loads(
        format_results_sarif(
            owner="test-owner",
            repo="test-repo",
            results=[
                {"id": "X-01.01", "status": "PENDING", "details": "awaiting judgment", "level": 1},
                {"id": "X-02.01", "status": "FAIL", "details": "failed", "level": 1},
            ],
            summary={"PENDING": 1, "FAIL": 1},
            compliance={1: False},
        )
    )
    results = doc["runs"][0]["results"]
    assert [(r["ruleId"], r["level"]) for r in results] == [("X-02.01", "error")]


def test_generic_sarif_all_pending_has_empty_results():
    doc = json.loads(
        format_results_sarif(
            owner="test-owner",
            repo="test-repo",
            results=[
                {"id": "X-01.01", "status": "PENDING", "details": "awaiting judgment", "level": 1},
            ],
            summary={"PENDING": 1},
            compliance={1: False},
        )
    )
    assert doc["version"] == "2.1.0"
    assert doc["runs"][0]["results"] == []
