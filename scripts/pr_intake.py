#!/usr/bin/env python3
"""Check pull requests from new contributors against the intake rules.

    python scripts/pr_intake.py check --repo OWNER/NAME --pr N [--reopened-by LOGIN] [--since DATE] [--enforce]
    python scripts/pr_intake.py sweep --repo OWNER/NAME --since DATE [--enforce]

AI_POLICY.md, "Communication": a new contributor (fewer than
MERGED_THRESHOLD merged pull requests here) works from an issue a maintainer
has assigned to them, and keeps one pull request open at a time. A pull
request that breaks either rule is closed with a comment that says why and
what to do next. When an author has several open pull requests, the oldest
one stays open and the newer ones are closed. Maintainers, bots, pull
requests labelled EXEMPT_LABEL, pull requests opened before --since, and pull
requests someone other than their author reopened (only a maintainer can do
that) are not checked.

`check` handles one pull request, when it is opened or reopened. `sweep`
checks every open pull request opened since --since, as a backstop for events
the per-pull-request run missed; without --since it checks nothing.

Without --enforce the decisions are only printed (Markdown, for the job
summary). The script reads pull request, issue and search metadata through
`gh api` (GH_TOKEN) and never looks at the pull request's code.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

MERGED_THRESHOLD = 3
EXEMPT_LABEL = "skip-intake-check"
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
POLICY_URL = "https://github.com/darnitdevorg/darnit/blob/main/AI_POLICY.md#communication"
SLACK = "the #darnit channel on OpenSSF Slack (https://slack.openssf.org/)"
COMMENT_MARKER = "<!-- pr-intake -->"
# The search API allows 30 requests a minute.
SEARCH_INTERVAL = 2.1

NO_ASSIGNED_ISSUE = "no_assigned_issue"
ANOTHER_OPEN_PR = "another_open_pr"

_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?$")
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def parse_time(value: str) -> datetime:
    """An ISO 8601 date or time; a date means midnight UTC, a time without an offset is UTC."""
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@dataclass(frozen=True)
class PullRequest:
    number: int
    author: str
    author_type: str
    association: str
    labels: frozenset[str] = frozenset()
    # Issues the pull request closes (`Fixes #N`), with their assignees.
    linked_issues: dict[int, frozenset[str]] = field(default_factory=dict)
    created_at: str = "2100-01-01T00:00:00Z"
    state: str = "open"


@dataclass(frozen=True)
class Decision:
    action: str  # "skip", "pass" or "close"
    why: str
    reasons: tuple[str, ...] = ()
    other_open: tuple[int, ...] = ()


def exemption(pr: PullRequest, reopened_by: str | None = None, since: datetime | None = None) -> str | None:
    """Why the pull request is not checked at all, or None. Needs no lookups."""
    if pr.author_type == "Bot":
        return "author is a bot"
    if pr.association in TRUSTED_ASSOCIATIONS:
        return f"author is {pr.association.lower()}"
    if EXEMPT_LABEL in pr.labels:
        return f"labelled {EXEMPT_LABEL}"
    if reopened_by is not None and reopened_by.lower() != pr.author.lower():
        return f"reopened by {reopened_by}, not the author"
    if since is not None and parse_time(pr.created_at) < since:
        return f"opened before {since.isoformat()}"
    return None


def decide(
    pr: PullRequest,
    merged_count: int,
    other_open: Iterable[int],
    reopened_by: str | None = None,
) -> Decision:
    """Apply the intake rules.

    `other_open` is the author's open pull requests. Only older ones count
    against this one, so that of several the oldest stays open; a pull request
    the author reopened counts all of them.
    """
    why = exemption(pr, reopened_by)
    if why is not None:
        return Decision("skip", why)
    if merged_count >= MERGED_THRESHOLD:
        return Decision("skip", f"author has {merged_count} merged pull requests")

    count_newer = reopened_by is not None
    others = tuple(sorted(n for n in set(other_open) if n != pr.number and (count_newer or n < pr.number)))
    reasons: list[str] = []
    author = pr.author.lower()
    if not any(author in {a.lower() for a in assignees} for assignees in pr.linked_issues.values()):
        reasons.append(NO_ASSIGNED_ISSUE)
    if others:
        reasons.append(ANOTHER_OPEN_PR)
    why = f"author has {merged_count} merged pull request{'' if merged_count == 1 else 's'}"
    if not reasons:
        return Decision("pass", why)
    return Decision("close", why, tuple(reasons), others)


def render_comment(pr: PullRequest, decision: Decision) -> str:
    lines = [
        COMMENT_MARKER,
        f"Thanks for opening this, @{pr.author}. It has been closed automatically: "
        "nobody has reviewed it yet, and closing it says nothing about the change itself.",
        "",
        "darnit asks people who are new to the project to start from an issue a maintainer "
        f"has assigned to them, and to work on one pull request at a time ([AI policy, Communication]({POLICY_URL})). "
        "Anyone can ask an AI tool to fix a bug. What the project needs is people who are "
        "interested in darnit, understand what it is for, and take ownership of what they write; "
        "claiming an issue first is how you show that, and it lets a maintainer say whether the "
        "work is wanted and how to approach it before you spend time on it.",
        "",
    ]
    if NO_ASSIGNED_ISSUE in decision.reasons:
        if pr.linked_issues:
            linked = ", ".join(f"#{n}" for n in sorted(pr.linked_issues))
            lines.append(
                f"- The issue this pull request links ({linked}) is not assigned to you. "
                "Ask on the issue to take it, and check first that nobody else has claimed it "
                "or opened a pull request for it."
            )
        else:
            lines.append(
                "- This pull request does not link an issue assigned to you. Find an issue nobody "
                "else has claimed, ask on it to take it, and once it is assigned to you link it "
                "from the description with `Fixes #N`."
            )
    if ANOTHER_OPEN_PR in decision.reasons:
        others = ", ".join(f"#{n}" for n in decision.other_open)
        lines.append(f"- You already have an open pull request ({others}). Please keep one open at a time.")
    lines += [
        "",
        f"Once that is sorted out, you are welcome to open it again. These limits lift once you "
        f"have {MERGED_THRESHOLD} merged pull requests.",
        "",
        f"If you have questions, please ask them in {SLACK}.",
    ]
    return "\n".join(lines) + "\n"


def _mode(enforced: bool) -> str:
    return (
        "Closed with a comment." if enforced else "Report only (PR_INTAKE_ENFORCE is not `true`); nothing was posted."
    )


def render_summary(pr: PullRequest, decision: Decision, enforced: bool) -> str:
    head = f"### Intake check for #{pr.number} by @{pr.author}: {decision.action}\n\n{decision.why}.\n"
    if decision.action != "close":
        return head
    reasons = ", ".join(decision.reasons)
    return (
        f"{head}\nBreaks: {reasons}.\n\n{_mode(enforced)}\n\n"
        f"<details><summary>Comment</summary>\n\n{render_comment(pr, decision)}\n</details>\n"
    )


def render_sweep_summary(since: datetime, rows: list[tuple[PullRequest, Decision]], enforced: bool) -> str:
    out = [f"### Intake sweep of pull requests opened since {since.isoformat()}", ""]
    if not rows:
        return "\n".join([*out, "No open pull requests from new contributors to check.", ""])
    closed = sum(1 for _, d in rows if d.action == "close")
    out += [f"{len(rows)} checked, {closed} to close. {_mode(enforced) if closed else ''}".rstrip(), ""]
    out += ["| Pull request | Author | Decision | Why |", "|---|---|---|---|"]
    for pr, d in rows:
        why = d.why + (f"; breaks {', '.join(d.reasons)}" if d.reasons else "")
        if d.other_open:
            why += f" (open: {', '.join(f'#{n}' for n in d.other_open)})"
        out.append(f"| #{pr.number} | @{pr.author} | {d.action} | {why} |")
    return "\n".join(out) + "\n"


# --- GitHub access ---------------------------------------------------------

Runner = Callable[[list[str]], str]


def _gh(args: list[str]) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


_LINKED_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      closingIssuesReferences(first: 20) {
        nodes { number assignees(first: 20) { nodes { login } } }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class OpenPull:
    number: int
    author: str
    created_at: str


class GitHub:
    def __init__(
        self,
        repo: str,
        run: Runner = _gh,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not _REPO.match(repo):
            raise ValueError(f"not a repository: {repo!r}")
        self.repo = repo
        self.run = run
        self._sleep = sleep
        self._clock = clock
        self._last_search: float | None = None
        self._merged: dict[str, int] = {}

    def _json(self, args: list[str]) -> object:
        return json.loads(self.run(["api", *args]))

    def pull_request(self, number: int) -> PullRequest:
        data = self._json([f"repos/{self.repo}/pulls/{number}"])
        owner, name = self.repo.split("/")
        graph = self._json(
            [
                "graphql",
                "-f",
                f"query={_LINKED_QUERY}",
                "-f",
                f"owner={owner}",
                "-f",
                f"name={name}",
                "-F",
                f"number={number}",
            ]
        )
        nodes = graph["data"]["repository"]["pullRequest"]["closingIssuesReferences"]["nodes"]
        author = data["user"]["login"]
        if not _LOGIN.match(author):
            raise ValueError(f"unexpected login: {author!r}")
        return PullRequest(
            number=number,
            author=author,
            author_type=data["user"]["type"],
            association=data["author_association"],
            labels=frozenset(label["name"] for label in data["labels"]),
            linked_issues={n["number"]: frozenset(a["login"] for a in n["assignees"]["nodes"]) for n in nodes},
            created_at=data["created_at"],
            state=data["state"],
        )

    def state(self, number: int) -> str:
        return str(self._json([f"repos/{self.repo}/pulls/{number}"])["state"])

    def merged_count(self, author: str) -> int:
        key = author.lower()
        if key not in self._merged:
            if self._last_search is not None:
                wait = SEARCH_INTERVAL - (self._clock() - self._last_search)
                if wait > 0:
                    self._sleep(wait)
            query = f"repo:{self.repo} is:pr is:merged author:{author}"
            data = self._json(["-X", "GET", "search/issues", "-f", f"q={query}", "-F", "per_page=1"])
            self._last_search = self._clock()
            self._merged[key] = int(data["total_count"])
        return self._merged[key]

    def open_pulls(self) -> list[OpenPull]:
        out = self.run(
            [
                "api",
                "--paginate",
                f"repos/{self.repo}/pulls?state=open&per_page=100",
                "--jq",
                ".[] | [.number, .user.login, .created_at] | @tsv",
            ]
        )
        pulls = []
        for line in out.splitlines():
            number, login, created_at = line.split("\t")
            pulls.append(OpenPull(int(number), login, created_at))
        return pulls

    def open_pull_requests(self, author: str) -> list[int]:
        return [p.number for p in self.open_pulls() if p.author.lower() == author.lower()]

    def last_reopened_by(self, number: int) -> str | None:
        out = self.run(
            [
                "api",
                "--paginate",
                f"repos/{self.repo}/issues/{number}/events?per_page=100",
                "--jq",
                '.[] | select(.event == "reopened") | .actor.login',
            ]
        )
        logins = out.split()
        return logins[-1] if logins else None

    def close_with_comment(self, number: int, body: str) -> bool:
        """Comment and close, unless the pull request is no longer open (another run got there first)."""
        if self.state(number) != "open":
            return False
        self.run(["api", "-X", "POST", f"repos/{self.repo}/issues/{number}/comments", "-f", f"body={body}"])
        self.run(["api", "-X", "PATCH", f"repos/{self.repo}/pulls/{number}", "-f", "state=closed"])
        return True


def check(
    gh: GitHub,
    number: int,
    reopened_by: str | None,
    enforce: bool,
    since: datetime | None = None,
) -> Decision:
    pr = gh.pull_request(number)
    why = exemption(pr, reopened_by, since)
    if why is not None:
        decision = Decision("skip", why)
    else:
        decision = decide(pr, gh.merged_count(pr.author), gh.open_pull_requests(pr.author), reopened_by)
    if decision.action == "close" and enforce:
        gh.close_with_comment(pr.number, render_comment(pr, decision))
    sys.stdout.write(render_summary(pr, decision, enforce))
    return decision


def sweep(gh: GitHub, since: datetime, enforce: bool) -> list[tuple[PullRequest, Decision]]:
    """Check every open pull request opened since `since`, oldest first.

    A pull request closed here (or, without --enforce, that would be) no
    longer counts as open for the author's later ones.
    """
    pulls = gh.open_pulls()
    open_by_author: dict[str, set[int]] = defaultdict(set)
    for p in pulls:
        open_by_author[p.author.lower()].add(p.number)
    rows: list[tuple[PullRequest, Decision]] = []
    for p in sorted((p for p in pulls if parse_time(p.created_at) >= since), key=lambda p: p.number):
        pr = gh.pull_request(p.number)
        if pr.state != "open":
            continue
        why = exemption(pr, None, since)
        if why is not None:
            continue
        author = pr.author.lower()
        decision = decide(pr, gh.merged_count(pr.author), open_by_author[author])
        if decision.action == "close":
            reopened_by = gh.last_reopened_by(pr.number)
            if reopened_by is not None and reopened_by.lower() != author:
                decision = Decision("skip", f"reopened by {reopened_by}, not the author")
        if decision.action == "close":
            if enforce:
                gh.close_with_comment(pr.number, render_comment(pr, decision))
            open_by_author[author].discard(pr.number)
        rows.append((pr, decision))
    sys.stdout.write(render_sweep_summary(since, rows, enforce))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="check one pull request")
    c.add_argument("--pr", type=int, required=True)
    c.add_argument("--reopened-by", default=None, help="login that reopened the pull request")
    s = sub.add_parser("sweep", help="check every open pull request opened since --since")
    for p in (c, s):
        p.add_argument("--repo", required=True)
        p.add_argument("--since", default="", help="ISO 8601 date or time; older pull requests are not checked")
        p.add_argument("--enforce", action="store_true", help="comment and close; otherwise report only")
    args = parser.parse_args(argv)
    since = parse_time(args.since) if args.since else None
    gh = GitHub(args.repo)
    if args.command == "check":
        check(gh, args.pr, args.reopened_by or None, args.enforce, since)
    elif since is None:
        sys.stdout.write("### Intake sweep\n\nPR_INTAKE_SINCE is not set; nothing was checked.\n")
    else:
        sweep(gh, since, args.enforce)
    return 0


if __name__ == "__main__":
    sys.exit(main())
