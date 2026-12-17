"""Tests for scripts/assign_check.py (#941). GitHub calls are faked."""

from pathlib import Path

import pytest
import yaml

from scripts.assign_check import build_comment, count_completed, get_difficulty, handle

REPO = "darnitdevorg/darnit"


def pr(body="", closes=()):
    """A merged PR as the search returns it. closes is a list of (issue number, label)."""
    return {
        "body": body,
        "closingIssuesReferences": {
            "nodes": [{"number": n, "labels": {"nodes": [{"name": label}]}} for n, label in closes]
        },
    }


class FakeGitHub:
    def __init__(self, prs=(), issue_labels=None):
        self.prs = list(prs)
        self.issue_labels = issue_labels or {}
        self.comments = []

    def __call__(self, method, path, payload=None):
        if path.endswith("/comments"):
            self.comments.append(payload["body"])
            return {}
        if "search(" in payload["query"]:
            page = {"hasNextPage": False, "endCursor": None}
            return {"data": {"search": {"pageInfo": page, "nodes": self.prs}}}
        repo = {
            f"n{n}": {"labels": {"nodes": [{"name": label}]}} if label else {} for n, label in self.issue_labels.items()
        }
        return {"data": {"repository": repo}}


def event(body="/assign", labels=("difficulty: medium",), state="open", association="CONTRIBUTOR"):
    return {
        "comment": {"body": body, "user": {"login": "ada", "type": "User"}, "author_association": association},
        "issue": {"number": 1, "state": state, "labels": [{"name": name} for name in labels]},
    }


def test_get_difficulty():
    assert get_difficulty(["difficulty: medium", "module-core"]) == "medium"
    assert get_difficulty(["Difficulty: Hard"]) == "hard"
    assert get_difficulty(["module-core"]) is None
    assert get_difficulty(["difficulty: expert"]) is None
    assert get_difficulty(["difficulty: easy", "difficulty: hard"]) is None


def test_counts_each_closed_issue_once():
    gh = FakeGitHub(
        [
            pr(closes=[(2, "difficulty: easy")]),
            pr(closes=[(2, "difficulty: easy"), (3, "difficulty: easy")]),
            pr(closes=[(4, "module-core")]),
        ]
    )
    assert count_completed(REPO, "ada", gh)["easy"] == {2, 3}


def test_partial_prs_count_and_skip_pull_requests():
    gh = FakeGitHub(
        [pr("Part of #10\nRefs #11\nRefs #8"), pr("Part of #10"), pr("this is part of #12 in a sentence")],
        issue_labels={10: "difficulty: easy", 11: "difficulty: medium", 8: None},
    )
    done = count_completed(REPO, "ada", gh)
    assert done["easy"] == {10}
    assert done["medium"] == {11}


def test_comment_text():
    done = {"easy": {1, 2}, "medium": set(), "hard": set()}
    assert "you have 2, so you're not there yet" in build_comment("ada", "medium", done)
    assert "open to everyone" in build_comment("ada", "easy", done)
    assert "a maintainer will decide" in build_comment("ada", None, done)


def test_posts_one_comment():
    gh = FakeGitHub([pr(closes=[(n, "difficulty: easy")]) for n in range(5)])
    body = handle(event(), REPO, gh)
    assert gh.comments == [body]
    assert "you're good to go" in body


@pytest.mark.parametrize(
    "ignored",
    [
        event(body="I'd like to /assign this"),
        event(state="closed"),
        event(association="MEMBER"),
        event(association="OWNER"),
        {**event(), "issue": {**event()["issue"], "pull_request": {}}},
    ],
)
def test_ignored_comments(ignored):
    gh = FakeGitHub()
    assert handle(ignored, REPO, gh) is None
    assert gh.comments == []


def test_workflow_can_read_pull_requests():
    # Without pull-requests: read, the search finds no PRs in a private repo.
    workflow = Path(__file__).parents[2] / ".github" / "workflows" / "assign-check.yml"
    permissions = yaml.safe_load(workflow.read_text())["jobs"]["recommend"]["permissions"]
    assert permissions["pull-requests"] == "read"
