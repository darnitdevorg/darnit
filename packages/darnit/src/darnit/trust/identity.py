"""Canonical repository identity (feature 040, research R3).

An identity is ``host/namespace/name``. The host is always lowercased; the
path is lowercased only for hosts known (or declared by the operator) to treat
repository paths case-insensitively. Inputs that cannot be parsed yield
``None`` so callers fail closed.

Which *source* an identity came from matters for trust: remotes read from the
audited checkout are repository content and can only ever be a hint.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlsplit

GITHUB_HOST = "github.com"
CASE_INSENSITIVE_HOSTS = frozenset({GITHUB_HOST, "gitlab.com"})

_SCP_LIKE = re.compile(r"^(?:[^@/\s]+@)?(?P<host>[^:/\s]+):(?P<path>[^/\s].*)$")
_SEGMENT = re.compile(r"^[A-Za-z0-9._~-]+$")
_HOSTNAME = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")


class IdentitySource(str, Enum):
    OPERATOR_TARGET = "operator_target"
    CI_METADATA = "ci_metadata"
    CHECKOUT_HINT = "checkout_hint"


@dataclass(frozen=True)
class RepositoryIdentity:
    canonical: str
    source: IdentitySource

    @property
    def trusted_eligible(self) -> bool:
        return self.source in (IdentitySource.OPERATOR_TARGET, IdentitySource.CI_METADATA)


def _split(url: str) -> tuple[str, str] | None:
    url = url.strip()
    if not url:
        return None
    if "://" in url:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https", "ssh", "git"):
            return None
        # Query strings and fragments are not valid repository identity
        # components; urlsplit would silently drop them, allowing
        # traversal-like or query-contaminated paths to masquerade as
        # valid GitHub identities (e.g. github.com/octocat/hello?world.git).
        if parts.query or parts.fragment:
            return None
        host = parts.hostname or ""
        return host, parts.path
    match = _SCP_LIKE.match(url)
    if match:
        return match.group("host"), match.group("path")
    # Bare "host/namespace/name".
    host, _, path = url.partition("/")
    return host, path


def canonical_identity(url: str, case_insensitive_hosts: Iterable[str] = ()) -> str | None:
    """Normalize a repository URL or bare identity to ``host/namespace/name``."""
    spelled = spelled_identity(url)
    if spelled is None:
        return None
    host, _, path = spelled.partition("/")
    if host in CASE_INSENSITIVE_HOSTS | {h.lower() for h in case_insensitive_hosts}:
        path = path.lower()
    return f"{host}/{path}"


def spelled_identity(url: str) -> str | None:
    """``host/namespace/name`` with the namespace and name spelled as ``url`` spells them.

    The host is lowercased and a ``.git`` suffix and any credentials are
    dropped. For naming a repository (#155); compare repositories with
    :func:`canonical_identity`.
    """
    split = _split(url)
    if split is None:
        return None
    host, path = split
    host = host.lower()
    if not _HOSTNAME.match(host):
        return None

    path = path.strip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    segments = path.split("/")
    if len(segments) < 2 or not all(_SEGMENT.match(seg) and seg not in (".", "..") for seg in segments):
        return None
    return "/".join([host, *segments])


def is_github_identity(value: str | None) -> bool:
    """True when ``value`` is a repository URL or identity naming github.com exactly.

    The security predicate behind every GitHub API call: an owner/repo pair
    alone proves nothing, and a substring match on the host lets
    ``github.com.evil.example`` through. Accepts anything
    :func:`spelled_identity` accepts (HTTPS, SSH, bare) and rejects a
    lookalike, a query, a fragment, a traversal, or a malformed input.
    """
    spelled = spelled_identity(value or "")
    return spelled is not None and spelled.split("/", 1)[0] == GITHUB_HOST


def owner_repo(identity: str) -> tuple[str, str]:
    """Split a spelled identity into the ``(namespace, name)`` a GitHub endpoint takes.

    Raises:
        ValueError: ``identity`` is not a valid GitHub identity.
    """
    if not is_github_identity(identity):
        raise ValueError(f"not a GitHub identity: {identity!r}")
    _, namespace, name = identity.split("/")
    return namespace, name
