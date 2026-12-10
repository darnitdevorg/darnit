"""Read project context from an OpenSSF Security Insights file (#497).

What this module reads is evidence for the ``security_contact`` and
``maintainers`` context keys, never their values. Both are user-judgment keys
(``auto_detect = false``), so the context sieve offers what is found here as
a candidate labelled with the file it came from, and a person must confirm it
before anything consumes it (framework-design.md 7.4, 7.12).

The contact and the maintainers are read. A Security Insights policy link is
a URL, while ``security.policy`` in project context names a file in the
repository, so it is not imported.

Schemas (https://github.com/ossf/security-insights-spec):

- v1.0.0: ``security-contacts`` is a list of ``{type, value, primary}`` with
  ``type`` one of ``email``, ``phone``, ``url``;
  ``vulnerability-reporting.email-contact`` is a single address;
  ``project-lifecycle.core-maintainers`` is a list of free-form strings
  ("e-mail, Twitter, etc").
- v2.x: ``project.vulnerability-reporting.contact`` is a contact object
  ``{name, primary, affiliation?, email?, social?}``;
  ``repository.core-team`` is a list of contact objects, where ``social`` is
  a free-form handle or profile link.

Maintainers are stored as GitHub handles (``@user``), and neither schema has
a field for one. Only an entry that names a GitHub account unambiguously
(``https://github.com/<user>`` or ``github:<user>``) is read; a name, an
email address, or a bare ``@handle`` (which could be on any service) is not
turned into a handle.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# Where the spec says to look: the repository root (v1 used the upper-case
# name) or the source forge directory. The first file present is read.
SECURITY_INSIGHTS_LOCATIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("", ("security-insights.yml", "SECURITY-INSIGHTS.yml")),
    (".github", ("security-insights.yml",)),
    (".gitlab", ("security-insights.yml",)),
)

# v1 contact types that can receive a vulnerability report in writing.
_V1_CONTACT_TYPES = ("email", "url")

# A GitHub account named unambiguously: a profile URL or a ``github:`` prefix.
# GitHub user names are 1-39 letters, digits, or single hyphens, and do not
# start or end with a hyphen. A URL with a further path segment (a
# repository, ``sponsors/<user>``) names something else and is not read.
_GITHUB_USER = r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}"
_GITHUB_ACCOUNT = re.compile(
    rf"^(?:https?://(?:www\.)?github\.com/(?P<url_user>{_GITHUB_USER})/?|github:\s*@?(?P<prefix_user>{_GITHUB_USER}))$",
    re.IGNORECASE,
)


def find_security_insights(local_path: str | Path) -> str | None:
    """The repository-relative name of the first Security Insights file present.

    Names are matched exactly against the directory listing, so the recorded
    name is the file's real name on case-insensitive file systems too.
    """
    root = Path(local_path)
    for directory, names in SECURITY_INSIGHTS_LOCATIONS:
        folder = root / directory if directory else root
        try:
            present = {entry.name for entry in folder.iterdir() if entry.is_file()}
        except OSError:
            continue
        for name in names:
            if name in present:
                return f"{directory}/{name}" if directory else name
    return None


def _text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _v1_contact(data: dict[str, Any]) -> str | None:
    contacts = data.get("security-contacts")
    if isinstance(contacts, list):
        usable = [
            c for c in contacts if isinstance(c, dict) and c.get("type") in _V1_CONTACT_TYPES and _text(c.get("value"))
        ]
        usable.sort(key=lambda c: c.get("primary") is not True)
        if usable:
            return _text(usable[0]["value"])
    reporting = data.get("vulnerability-reporting")
    if isinstance(reporting, dict):
        return _text(reporting.get("email-contact"))
    return None


def _v2_contact(data: dict[str, Any]) -> str | None:
    project = data.get("project")
    if not isinstance(project, dict):
        return None
    reporting = project.get("vulnerability-reporting")
    if not isinstance(reporting, dict):
        return None
    contact = reporting.get("contact")
    if not isinstance(contact, dict):
        return None
    # A contact with only a name gives no way to report; propose nothing.
    return _text(contact.get("email"))


def _schema_major(data: Any) -> str | None:
    """``"1"`` or ``"2"`` from ``header.schema-version``; None for anything else."""
    if not isinstance(data, dict):
        return None
    header = data.get("header")
    if not isinstance(header, dict):
        return None
    version = str(header.get("schema-version", "")).strip()
    if version.startswith("1."):
        return "1"
    if version.startswith("2."):
        return "2"
    return None


def security_contact_from_insights(data: Any) -> str | None:
    """The security contact a parsed Security Insights document names, if any.

    A document with no ``header.schema-version``, or a major version other
    than 1 or 2, yields nothing: an unknown shape is not guessed at.
    """
    major = _schema_major(data)
    if major == "1":
        return _v1_contact(data)
    if major == "2":
        return _v2_contact(data)
    return None


def _github_handle(value: Any) -> str | None:
    """``@user`` when ``value`` names a GitHub account unambiguously, else None."""
    text = _text(value)
    if text is None:
        return None
    match = _GITHUB_ACCOUNT.match(text)
    if match is None:
        return None
    return "@" + (match.group("url_user") or match.group("prefix_user"))


def _v1_maintainer_entries(data: dict[str, Any]) -> list[Any]:
    lifecycle = data.get("project-lifecycle")
    if not isinstance(lifecycle, dict):
        return []
    entries = lifecycle.get("core-maintainers")
    return entries if isinstance(entries, list) else []


def _v2_maintainer_entries(data: dict[str, Any]) -> list[Any]:
    repository = data.get("repository")
    if not isinstance(repository, dict):
        return []
    team = repository.get("core-team")
    if not isinstance(team, list):
        return []
    return [member.get("social") for member in team if isinstance(member, dict)]


def maintainers_from_insights(data: Any) -> list[str]:
    """The maintainers' GitHub handles a parsed Security Insights document names.

    Schema 1.x reads ``project-lifecycle.core-maintainers``; schema 2.x reads
    the ``social`` link of each ``repository.core-team`` member
    (``project.administrators`` is administrative access, not maintainership).
    Entries that do not name a GitHub account unambiguously are left out;
    handles are deduplicated case-insensitively in file order. An unknown
    schema version yields an empty list.
    """
    major = _schema_major(data)
    if major == "1":
        entries = _v1_maintainer_entries(data)
    elif major == "2":
        entries = _v2_maintainer_entries(data)
    else:
        return []
    handles: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        handle = _github_handle(entry)
        if handle is not None and handle.lower() not in seen:
            seen.add(handle.lower())
            handles.append(handle)
    return handles


__all__ = [
    "SECURITY_INSIGHTS_LOCATIONS",
    "find_security_insights",
    "maintainers_from_insights",
    "security_contact_from_insights",
]
