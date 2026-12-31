"""Reply to `/assign` comments with a suggestion based on the contribution ladder (#941).

Counts the issues the commenter has completed, meaning issues closed by one of
their merged PRs (`Fixes #N`) or partly addressed by one (`Part of #N` /
`Refs #N`), and says whether they meet the threshold for the issue's
difficulty. It only comments: maintainers still do the assigning.
"""

import json
import os
import re
import urllib.request

THRESHOLDS = {"medium": ("easy", 5), "hard": ("medium", 10)}
MAINTAINERS = {"OWNER", "MEMBER", "COLLABORATOR"}
PARTIAL = re.compile(r"(?im)^\s*(?:part of|refs?):?\s*#(\d+)")

SEARCH = """
query($q: String!, $cursor: String) {
  search(query: $q, type: ISSUE, first: 50, after: $cursor) {
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on PullRequest {
        body
        closingIssuesReferences(first: 20) {
          nodes { number labels(first: 20) { nodes { name } } }
        }
      }
    }
  }
}
"""


def github(method, path, payload=None):
    req = urllib.request.Request(
        "https://api.github.com" + path,
        data=json.dumps(payload).encode() if payload else None,
        method=method,
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req) as resp:
        return json.load(resp)


def get_difficulty(labels):
    found = [name.split(":", 1)[1].strip().lower() for name in labels if name.lower().startswith("difficulty:")]
    if len(found) == 1 and found[0] in ("easy", "medium", "hard"):
        return found[0]
    return None


def count_completed(repo, user, gh=github):
    """Return {difficulty: set of issue numbers} the user has completed."""
    done = {"easy": set(), "medium": set(), "hard": set()}
    partial = set()
    query = f"repo:{repo} is:pr is:merged author:{user}"
    cursor = None
    while True:
        result = gh("POST", "/graphql", {"query": SEARCH, "variables": {"q": query, "cursor": cursor}})
        search = result["data"]["search"]
        for pr in search["nodes"]:
            partial.update(int(n) for n in PARTIAL.findall(pr.get("body") or ""))
            for issue in pr["closingIssuesReferences"]["nodes"]:
                level = get_difficulty(label["name"] for label in issue["labels"]["nodes"])
                if level in done:
                    done[level].add(issue["number"])
        if not search["pageInfo"]["hasNextPage"]:
            break
        cursor = search["pageInfo"]["endCursor"]

    # Partly addressed issues count right away. Look up their labels;
    # numbers that turn out to be PRs come back without labels and are skipped.
    if partial:
        owner, name = repo.split("/")
        fields = " ".join(
            f"n{n}: issueOrPullRequest(number: {n}) {{ ... on Issue {{ labels(first: 20) {{ nodes {{ name }} }} }} }}"
            for n in partial
        )
        query = f'{{ repository(owner: "{owner}", name: "{name}") {{ {fields} }} }}'
        found = gh("POST", "/graphql", {"query": query})["data"]["repository"]
        for n in partial:
            labels = (found.get(f"n{n}") or {}).get("labels", {}).get("nodes", [])
            level = get_difficulty(label["name"] for label in labels)
            if level in done:
                done[level].add(n)
    return done


def build_comment(user, difficulty, done):
    if difficulty is None:
        text = "This issue doesn't have a difficulty label yet, so a maintainer will decide."
    elif difficulty not in THRESHOLDS:
        text = f"This is a `difficulty: {difficulty}` issue, so it's open to everyone."
    else:
        needed_level, needed = THRESHOLDS[difficulty]
        have = len(done[needed_level])
        result = "you're good to go" if have >= needed else "you're not there yet"
        text = (
            f"This is a `difficulty: {difficulty}` issue. The suggested threshold is {needed} completed "
            f"`difficulty: {needed_level}` issues, and you have {have}, so {result}."
        )
    return f"@{user} thanks for offering to take this! {text}\n\nThis is only a suggestion, maintainers make the final call."


def handle(event, repo, gh=github):
    comment, issue = event["comment"], event["issue"]
    if "pull_request" in issue or issue["state"] != "open":
        return None
    lines = comment["body"].strip().splitlines()
    if not lines or lines[0].strip() != "/assign":
        return None
    if comment["user"]["type"] == "Bot" or comment["author_association"] in MAINTAINERS:
        return None

    user = comment["user"]["login"]
    difficulty = get_difficulty(label["name"] for label in issue["labels"])
    done = count_completed(repo, user, gh) if difficulty in THRESHOLDS else None
    body = build_comment(user, difficulty, done)
    gh("POST", f"/repos/{repo}/issues/{issue['number']}/comments", {"body": body})
    return body


if __name__ == "__main__":
    with open(os.environ["GITHUB_EVENT_PATH"]) as f:
        event = json.load(f)
    if event.get("action") == "created":
        handle(event, os.environ["GITHUB_REPOSITORY"])
