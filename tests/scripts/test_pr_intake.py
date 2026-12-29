"""Tests for scripts/pr_intake.py, the new-contributor intake check."""

from __future__ import annotations

import json

import pytest

from scripts.pr_intake import (
    ANOTHER_OPEN_PR,
    COMMENT_MARKER,
    EXEMPT_LABEL,
    MERGED_THRESHOLD,
    NO_ASSIGNED_ISSUE,
    SEARCH_INTERVAL,
    GitHub,
    PullRequest,
    check,
    decide,
    main,
    parse_time,
    render_comment,
    sweep,
)


def _pr(**kw) -> PullRequest:
    base = {
        "number": 10,
        "author": "newcomer",
        "author_type": "User",
        "association": "FIRST_TIME_CONTRIBUTOR",
        "labels": frozenset(),
        "linked_issues": {5: frozenset({"newcomer"})},
    }
    base.update(kw)
    return PullRequest(**base)


@pytest.mark.unit
def test_assigned_issue_and_no_other_pull_request_passes() -> None:
    assert decide(_pr(), 0, [10]).action == "pass"


@pytest.mark.unit
def test_no_linked_issue_closes() -> None:
    d = decide(_pr(linked_issues={}), 0, [10])
    assert (d.action, d.reasons) == ("close", (NO_ASSIGNED_ISSUE,))


@pytest.mark.unit
def test_linked_issue_assigned_to_someone_else_closes() -> None:
    d = decide(_pr(linked_issues={5: frozenset({"other"}), 6: frozenset()}), 1, [])
    assert d.reasons == (NO_ASSIGNED_ISSUE,)


@pytest.mark.unit
def test_assignee_match_ignores_case() -> None:
    assert decide(_pr(linked_issues={5: frozenset({"NewComer"})}), 0, []).action == "pass"


@pytest.mark.unit
def test_older_open_pull_request_closes_and_names_it() -> None:
    d = decide(_pr(), 2, [10, 7, 3, 7])
    assert (d.action, d.reasons, d.other_open) == ("close", (ANOTHER_OPEN_PR,), (3, 7))


@pytest.mark.unit
def test_newer_open_pull_request_does_not_count_so_the_oldest_stays() -> None:
    assert decide(_pr(), 0, [10, 12, 15]).action == "pass"


@pytest.mark.unit
def test_reopened_by_author_counts_newer_pull_requests_too() -> None:
    d = decide(_pr(), 0, [10, 12], reopened_by="newcomer")
    assert (d.action, d.other_open) == ("close", (12,))


@pytest.mark.unit
def test_both_rules_broken() -> None:
    d = decide(_pr(linked_issues={}), 0, [4])
    assert d.reasons == (NO_ASSIGNED_ISSUE, ANOTHER_OPEN_PR)


@pytest.mark.unit
def test_threshold_lifts_the_gate() -> None:
    assert decide(_pr(linked_issues={}), MERGED_THRESHOLD, [4]).action == "skip"
    assert decide(_pr(linked_issues={}), MERGED_THRESHOLD - 1, [4]).action == "close"


@pytest.mark.unit
@pytest.mark.parametrize(
    "kw",
    [
        {"author_type": "Bot", "author": "dependabot[bot]"},
        {"association": "MEMBER"},
        {"association": "OWNER"},
        {"association": "COLLABORATOR"},
        {"labels": frozenset({EXEMPT_LABEL})},
    ],
)
def test_exempt_authors_and_label(kw) -> None:
    assert decide(_pr(linked_issues={}, **kw), 0, [4]).action == "skip"


@pytest.mark.unit
def test_reopened_by_someone_else_is_skipped_but_by_author_is_checked() -> None:
    pr = _pr(linked_issues={})
    assert decide(pr, 0, [], reopened_by="maintainer").action == "skip"
    assert decide(pr, 0, [], reopened_by="Newcomer").action == "close"


@pytest.mark.unit
def test_parse_time_accepts_dates_and_utc_times() -> None:
    assert parse_time("2026-12-28") == parse_time("2026-12-28T00:00:00Z")
    assert parse_time("2026-12-27T23:59:59Z") < parse_time("2026-12-28")


@pytest.mark.unit
def test_comment_explains_each_broken_rule_and_next_step() -> None:
    pr = _pr(linked_issues={5: frozenset({"other"})})
    text = render_comment(pr, decide(pr, 0, [3]))
    assert text.startswith(COMMENT_MARKER)
    assert "@newcomer" in text
    assert "(#5) is not assigned to you" in text
    assert "(#3)" in text
    assert f"{MERGED_THRESHOLD} merged pull requests" in text
    assert "#darnit channel on OpenSSF Slack" in text
    assert "AI_POLICY.md#communication" in text
    assert text.isascii()


@pytest.mark.unit
def test_comment_without_linked_issue_asks_for_fixes_line() -> None:
    pr = _pr(linked_issues={})
    text = render_comment(pr, decide(pr, 0, []))
    assert "`Fixes #N`" in text
    assert "already have an open pull request" not in text


# --- GitHub access, with a fake `gh` ---------------------------------------


class FakeGh:
    """Answers the `gh api` calls the script makes, from a table of pull requests."""

    def __init__(self, pulls: list[dict], merged: dict[str, int] | None = None) -> None:
        self.pulls = {p["number"]: p for p in pulls}
        self.merged = merged or {}
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> str:
        self.calls.append(args)
        if args[1] == "graphql":
            number = int(next(a for a in args if a.startswith("number=")).split("=")[1])
            nodes = [
                {"number": n, "assignees": {"nodes": [{"login": a} for a in assignees]}}
                for n, assignees in self.pulls[number].get("linked", {}).items()
            ]
            return json.dumps({"data": {"repository": {"pullRequest": {"closingIssuesReferences": {"nodes": nodes}}}}})
        if "search/issues" in args:
            query = next(a for a in args if a.startswith("q="))
            author = query.split("author:")[1]
            return json.dumps({"total_count": self.merged.get(author, 0)})
        if "--paginate" in args and "/events" in args[2]:
            number = int(args[2].split("/issues/")[1].split("/")[0])
            return "".join(f"{login}\n" for login in self.pulls[number].get("reopened_by", []))
        if "--paginate" in args:
            return "".join(
                f"{p['number']}\t{p['login']}\t{p.get('created_at', '2026-12-30T00:00:00Z')}\n"
                for p in self.pulls.values()
                if p.get("state", "open") == "open"
            )
        if args[1] == "-X" and args[2] == "PATCH":
            self.pulls[int(args[3].rsplit("/", 1)[1])]["state"] = "closed"
            return "{}"
        if args[1] == "-X":
            return "{}"
        p = self.pulls[int(args[1].rsplit("/", 1)[1])]
        return json.dumps(
            {
                "user": {"login": p["login"], "type": p.get("type", "User")},
                "author_association": p.get("association", "CONTRIBUTOR"),
                "labels": [{"name": n} for n in p.get("labels", ())],
                "created_at": p.get("created_at", "2026-12-30T00:00:00Z"),
                "state": p.get("state", "open"),
            }
        )


def _gh(fake: FakeGh) -> GitHub:
    return GitHub("o/r", fake, sleep=lambda s: None)


def _writes(fake: FakeGh) -> list[list[str]]:
    return [c for c in fake.calls if c[1] == "-X" and c[2] in {"POST", "PATCH"}]


def _closed(fake: FakeGh) -> list[int]:
    return [int(c[3].rsplit("/", 1)[1]) for c in _writes(fake) if c[2] == "PATCH"]


SINCE = parse_time("2026-12-28")


@pytest.mark.unit
def test_check_report_only_writes_nothing(capsys) -> None:
    fake = FakeGh(
        [{"number": 9, "login": "newcomer"}, {"number": 10, "login": "newcomer"}, {"number": 8, "login": "someone"}]
    )
    d = check(_gh(fake), 10, None, enforce=False)
    assert (d.action, d.other_open) == ("close", (9,))
    assert _writes(fake) == []
    assert "Report only" in capsys.readouterr().out


@pytest.mark.unit
def test_check_enforce_comments_then_closes() -> None:
    fake = FakeGh([{"number": 10, "login": "newcomer", "linked": {5: ["someone"]}}], {"newcomer": 1})
    check(_gh(fake), 10, None, enforce=True)
    writes = _writes(fake)
    assert [w[3] for w in writes] == ["repos/o/r/issues/10/comments", "repos/o/r/pulls/10"]
    assert writes[1][-1] == "state=closed"


@pytest.mark.unit
def test_check_exempt_makes_no_further_lookups() -> None:
    fake = FakeGh([{"number": 10, "login": "maint", "association": "MEMBER"}])
    assert check(_gh(fake), 10, None, enforce=True).action == "skip"
    assert not any("search/issues" in c or "--paginate" in c for c in fake.calls)
    assert _writes(fake) == []


@pytest.mark.unit
def test_check_skips_pull_request_opened_before_since() -> None:
    fake = FakeGh([{"number": 10, "login": "newcomer", "created_at": "2026-12-01T00:00:00Z"}])
    assert check(_gh(fake), 10, None, enforce=True, since=SINCE).action == "skip"
    assert _writes(fake) == []


@pytest.mark.unit
def test_check_passing_pull_request_is_left_alone() -> None:
    fake = FakeGh([{"number": 10, "login": "newcomer", "linked": {5: ["newcomer"]}}])
    assert check(_gh(fake), 10, None, enforce=True).action == "pass"
    assert _writes(fake) == []


@pytest.mark.unit
def test_close_does_nothing_when_already_closed() -> None:
    fake = FakeGh([{"number": 10, "login": "newcomer", "state": "closed"}])
    assert _gh(fake).close_with_comment(10, "x") is False
    assert _writes(fake) == []


@pytest.mark.unit
def test_repository_name_is_validated() -> None:
    with pytest.raises(ValueError):
        GitHub("o/r is:pr", FakeGh([]))


@pytest.mark.unit
def test_merged_counts_are_cached_and_searches_spaced_out() -> None:
    slept: list[float] = []
    fake = FakeGh([])
    gh = GitHub("o/r", fake, sleep=slept.append, clock=lambda: 100.0)
    gh.merged_count("a")
    gh.merged_count("A")
    gh.merged_count("b")
    assert sum("search/issues" in c for c in fake.calls) == 2
    assert slept == [SEARCH_INTERVAL]


def _burst() -> list[dict]:
    issue = {1: ["burst"]}
    return [
        {"number": 5, "login": "old", "created_at": "2026-12-01T00:00:00Z"},
        {"number": 6, "login": "burst2", "created_at": "2026-12-01T00:00:00Z", "linked": {2: ["burst2"]}},
        {"number": 20, "login": "burst", "linked": issue},
        {"number": 21, "login": "burst", "linked": issue},
        {"number": 22, "login": "burst", "linked": issue},
        {"number": 23, "login": "burst2", "linked": {3: ["burst2"]}},
        {"number": 24, "login": "maint", "association": "MEMBER"},
        {"number": 25, "login": "regular", "linked": {}},
        {"number": 26, "login": "nolink", "linked": {}},
    ]


@pytest.mark.unit
def test_sweep_keeps_the_oldest_of_a_burst_and_closes_the_rest() -> None:
    fake = FakeGh(_burst(), {"regular": 3})
    rows = sweep(_gh(fake), SINCE, enforce=True)
    decisions = {pr.number: d for pr, d in rows}
    assert {n: d.action for n, d in decisions.items()} == {
        20: "pass",
        21: "close",
        22: "close",
        # burst2's #6 predates the sweep window but is still open.
        23: "close",
        25: "skip",
        26: "close",
    }
    assert decisions[22].other_open == (20,)
    assert decisions[23].other_open == (6,)
    assert _closed(fake) == [21, 22, 23, 26]
    comments = [c for c in _writes(fake) if c[2] == "POST"]
    assert all(c[-1].startswith(f"body={COMMENT_MARKER}") for c in comments)


@pytest.mark.unit
def test_sweep_report_only_writes_nothing_but_reports_the_same(capsys) -> None:
    fake = FakeGh(_burst(), {"regular": 3})
    rows = sweep(_gh(fake), SINCE, enforce=False)
    assert [pr.number for pr, d in rows if d.action == "close"] == [21, 22, 23, 26]
    assert _writes(fake) == []
    out = capsys.readouterr().out
    assert "| #22 | @burst | close |" in out
    assert "Report only" in out


@pytest.mark.unit
def test_sweep_leaves_a_pull_request_a_maintainer_reopened() -> None:
    fake = FakeGh([{"number": 20, "login": "newcomer", "linked": {}, "reopened_by": ["newcomer", "maint"]}])
    rows = sweep(_gh(fake), SINCE, enforce=True)
    assert rows[0][1].action == "skip"
    assert _writes(fake) == []


@pytest.mark.unit
def test_sweep_still_closes_a_pull_request_its_author_reopened() -> None:
    fake = FakeGh([{"number": 20, "login": "newcomer", "linked": {}, "reopened_by": ["maint", "newcomer"]}])
    assert sweep(_gh(fake), SINCE, enforce=True)[0][1].action == "close"


@pytest.mark.unit
def test_sweep_without_since_checks_nothing(monkeypatch, capsys) -> None:
    def boom(*args, **kwargs):
        raise AssertionError("unexpected gh call")

    monkeypatch.setattr("scripts.pr_intake.subprocess.run", boom)
    assert main(["sweep", "--repo", "o/r", "--since", "", "--enforce"]) == 0
    assert "nothing was checked" in capsys.readouterr().out
