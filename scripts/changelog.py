"""Changelog fragments: one file per change in changes/, collected into CHANGELOG.md at release.

    python scripts/changelog.py check [--base REF] [--fragment-optional]
    python scripts/changelog.py collect VERSION [--date YYYY-MM-DD] [--dry-run]

A fragment is changes/<name>.<type>.md, where <name> is the pull request or
issue number and <type> is one of TYPES. Its text is one CHANGELOG entry,
without the leading "- ".
"""

from __future__ import annotations

import argparse
import datetime
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = "CHANGELOG.md"
FRAGMENTS = "changes"
# The order of the headings in a released section.
TYPES = ("security", "added", "changed", "deprecated", "removed", "fixed")
FRAGMENT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*\.(" + "|".join(TYPES) + r")\.md$")
UNRELEASED = "## [Unreleased]"


class ChangelogError(Exception):
    pass


def fragment_files(root: Path) -> list[Path]:
    folder = root / FRAGMENTS
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.name != "README.md")


def fragment_problems(root: Path) -> list[str]:
    problems = []
    for path in fragment_files(root):
        rel = f"{FRAGMENTS}/{path.name}"
        if not path.is_file() or not FRAGMENT_NAME.match(path.name):
            problems.append(f"{rel}: the name must be <PR or issue number>.<{'|'.join(TYPES)}>.md")
        elif not path.read_text(encoding="utf-8").strip():
            problems.append(f"{rel}: the file is empty")
    return problems


def changed_paths(root: Path, base: str) -> dict[str, str]:
    """Path -> git status letter (A, M, D, ...) for what HEAD changed since it left base.

    base...HEAD compares with the merge base, so changes made on base since are not counted.
    """
    out = subprocess.run(
        ["git", "diff", "--name-status", "--no-renames", "-z", f"{base}...HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    fields = out.split("\0")
    return {fields[i + 1]: fields[i][:1] for i in range(0, len(fields) - 1, 2)}


def check(root: Path, base: str | None, fragment_optional: bool) -> list[str]:
    problems = fragment_problems(root)
    if base is None:
        return problems
    changed = changed_paths(root, base)
    if CHANGELOG in changed:
        problems.append(
            f"{CHANGELOG} is written at release. Revert it here and put the entry in "
            f"{FRAGMENTS}/<PR or issue number>.<type>.md (see {FRAGMENTS}/README.md)."
        )
    added = [
        p
        for p, status in changed.items()
        if p.startswith(f"{FRAGMENTS}/") and p != f"{FRAGMENTS}/README.md" and status in ("A", "M")
    ]
    ships = any(p.startswith("packages/") for p in changed)
    if ships and not added and not fragment_optional:
        problems.append(
            "This pull request changes packages/ and adds no changelog fragment. Add "
            f"{FRAGMENTS}/<PR or issue number>.<type>.md (see {FRAGMENTS}/README.md), or, "
            "if users will not notice the change, a maintainer can add the skip-changelog label."
        )
    return problems


def _sort_key(path: Path) -> tuple[int, int, str]:
    name = path.name.split(".", 1)[0]
    number = re.match(r"\d+", name)
    # Newest first, as entries were added at the top of their section; 123-2 follows 123.
    return (0, -int(number.group()), name) if number else (1, 0, name)


def entry(text: str) -> list[str]:
    lines = text.strip().splitlines()
    first = lines[0][2:] if lines[0].startswith("- ") else lines[0]
    return [f"- {first}"] + [f"  {line}" if line.strip() else "" for line in lines[1:]]


def _trim(lines: list[str]) -> list[str]:
    while lines and not lines[0].strip():
        lines = lines[1:]
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    return lines


def _blocks(body: list[str]) -> tuple[list[str], dict[str, list[str]], list[str]]:
    """Split a section body into the lines before the first heading and the entries under each heading.

    A heading that appears more than once is merged into the first, keeping the entries in order.
    """
    lead: list[str] = []
    segments: dict[str, list[list[str]]] = {}
    order: list[str] = []
    current: list[str] = lead
    for line in body:
        if line.startswith("### "):
            title = line[4:].strip()
            if title not in segments:
                segments[title] = []
                order.append(title)
            current = []
            segments[title].append(current)
        else:
            current.append(line)
    blocks = {title: [line for seg in segs for line in _trim(seg)] for title, segs in segments.items()}
    return lead, blocks, order


def collect(root: Path, version: str, date: str) -> tuple[str, list[Path]]:
    """The new CHANGELOG.md text and the fragments it used."""
    problems = fragment_problems(root)
    if problems:
        raise ChangelogError("\n".join(problems))
    text = (root / CHANGELOG).read_text(encoding="utf-8")
    lines = text.splitlines()
    try:
        start = lines.index(UNRELEASED)
    except ValueError:
        raise ChangelogError(f"{CHANGELOG} has no '{UNRELEASED}' line") from None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    if any(line.startswith(f"## [{version}]") for line in lines):
        raise ChangelogError(f"{CHANGELOG} already has a section for {version}")

    lead, blocks, order = _blocks(lines[start + 1 : end])
    fragments = sorted(fragment_files(root), key=_sort_key)
    if not fragments and not any(line.strip() for line in lines[start + 1 : end]):
        raise ChangelogError("nothing to release: no fragments and no Unreleased entries")

    new: dict[str, list[str]] = {}
    for path in fragments:
        title = path.name.split(".")[1].capitalize()
        new.setdefault(title, []).extend(entry(path.read_text(encoding="utf-8")))

    titles = [t.capitalize() for t in TYPES]
    known = [t for t in titles if t in order or t in new]
    other = [t for t in order if t not in titles]
    section = [f"## [{version}] - {date}", ""]
    if _trim(lead):
        section += _trim(lead) + [""]
    for title in known + other:
        entries = new.get(title, []) + blocks.get(title, [])
        section += [f"### {title}", ""] + entries + [""]

    out = lines[:start] + [UNRELEASED, ""] + section + lines[end:]
    return "\n".join(out) + "\n", fragments


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="check the fragments, and with --base, the changes since REF")
    c.add_argument("--base", help="the commit to compare HEAD with (in a pull request, its base)")
    c.add_argument("--fragment-optional", action="store_true", help="do not require a fragment")
    r = sub.add_parser("collect", help="move the fragments into CHANGELOG.md as a release section")
    r.add_argument("version", help="the version, without the v (for example 0.2.0)")
    r.add_argument("--date", default=datetime.date.today().isoformat())
    r.add_argument("--dry-run", action="store_true", help="print the new CHANGELOG.md, change nothing")
    args = parser.parse_args(argv)

    if args.command == "check":
        problems = check(root, args.base, args.fragment_optional)
        for problem in problems:
            print(f"changelog: {problem}", file=sys.stderr)
        return 1 if problems else 0

    try:
        text, used = collect(root, args.version, args.date)
    except ChangelogError as exc:
        print(f"changelog: {exc}", file=sys.stderr)
        return 1
    if args.dry_run:
        sys.stdout.write(text)
        return 0
    (root / CHANGELOG).write_text(text, encoding="utf-8")
    for path in used:
        path.unlink()
    print(f"changelog: wrote the {args.version} section from {len(used)} fragment(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
