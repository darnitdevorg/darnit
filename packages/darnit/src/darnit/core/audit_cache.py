"""Audit result cache for cross-tool-call persistence.

Caches audit results so the remediate tool can skip re-running the audit
when results are fresh. Feature 035 refactored this module from a
direct-tempdir implementation into a thin wrapper over feature 033's
:class:`~darnit.stores.protocols.AuditCacheStore` Protocol, so an
operator setting ``[stores.cache]`` in operator configuration actually
redirects the cache location.

Two call forms:

* **Backward-compat** (external callers, no store passed): the wrapper
  builds a :class:`~darnit.stores.defaults.FilesystemAuditCacheStore`
  rooted at ``<tempdir>/darnit/<sha256(abspath(repo))[:16]>`` and uses
  the literal cache key ``"audit-cache"``. On-disk path is byte-for-byte
  identical to the pre-feature layout::

      <tempdir>/darnit/<repo-hash>/audit-cache.json

* **Driver call form** (:mod:`darnit.tools.audit` passes both ``store``
  and ``cache_key``): the wrapper uses them verbatim. The driver decides
  the cache_key based on whether ``[stores.cache]`` was configured --
  ``"audit-cache"`` for the default store (root already encodes repo
  identity) or ``sha256(abspath(repo))[:16]`` for a configured store
  (root is operator-picked, key must encode repo identity).

Staleness is tracked via TTL, git HEAD commit hash, working-tree dirty state,
and a working-tree fingerprint -- all in this wrapper, not in the store. The
store is a plain KV over dict envelopes.

Public API::

    write_audit_cache(local_path, results, summary, level, framework,
                      *, store=None, cache_key=None)
    read_audit_cache(local_path, ttl_seconds=3600,
                     *, store=None, cache_key=None) -> dict | None
    invalidate_audit_cache(local_path, *, store=None, cache_key=None)
"""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from darnit.core.executables import program_argv
from darnit.core.logging import get_logger
from darnit.sieve.models import CheckResult

if TYPE_CHECKING:
    from darnit.stores.protocols import AuditCacheStore

logger = get_logger("core.audit_cache")

CACHE_FILENAME = "audit-cache.json"
CACHE_VERSION = 3

# Invalidation via write-expired-envelope (feature 035 clarify Q3).
# The AuditCacheStore Protocol has no delete(key) method; instead,
# invalidate_audit_cache overwrites the current envelope with one whose
# timestamp is guaranteed to fail every future TTL check.
_EXPIRED_ENVELOPE: dict[str, Any] = {
    "version": CACHE_VERSION,
    "timestamp": "1970-01-01T00:00:00+00:00",
    "commit": None,
    "commit_dirty": False,
    "working_tree_fingerprint": None,
    "level": 0,
    "framework": "",
    "target": None,
    "results": [],
    "summary": {},
}

_UNSET = object()


# ---------------------------------------------------------------------------
# Cache location (backward-compat helper)
# ---------------------------------------------------------------------------


def _get_cache_dir(local_path: str) -> Path:
    """Return the per-repo cache directory under the user's private cache root.

    Used by:
    * the backward-compat default-store construction in the three public
      wrapper functions when the caller does NOT pass ``store``, and
    * tests that compose the expected on-disk path via this helper.

    Uses a short SHA-256 hash of the repo's resolved absolute path so
    each repository gets an isolated cache directory under
    :func:`~darnit.stores.defaults.platform_paths.user_cache_root` rather
    than a shared system temp directory.
    """
    from darnit.stores.defaults.platform_paths import user_cache_root

    resolved = str(Path(local_path).resolve())
    repo_hash = hashlib.sha256(resolved.encode()).hexdigest()[:16]
    return user_cache_root() / "audit-cache" / repo_hash


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


def _get_head_commit(local_path: str) -> str | None:
    """Return the current HEAD commit hash, or None if not a git repo."""
    try:
        result = subprocess.run(
            program_argv(["git", "rev-parse", "HEAD"], local_path),
            cwd=local_path,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        pass
    return None


def _is_working_tree_dirty(local_path: str) -> bool | None:
    """Return the dirty state, or None when Git cannot determine it."""
    try:
        result = subprocess.run(
            program_argv(["git", "status", "--porcelain"], local_path),
            cwd=local_path,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode == 0:
            return len(result.stdout.strip()) > 0
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        pass
    # Unknown must not match a previously dirty checkout and allow a cache hit.
    return None


def _get_working_tree_fingerprint(local_path: str) -> str | None:
    """Hash tracked changes and non-ignored untracked file contents.

    Dirty submodules cannot be fingerprinted reliably from the superproject's
    diff, so return None rather than allowing a cache hit for them.
    """
    try:
        status = subprocess.run(
            program_argv(
                ["git", "status", "--porcelain=v2", "--ignore-submodules=none", "-z"],
                local_path,
            ),
            cwd=local_path,
            capture_output=True,
            timeout=10,
        )
        if status.returncode != 0:
            return None
        for record in status.stdout.split(b"\0"):
            fields = record.split(b" ", 3)
            if fields[0] in {b"1", b"2", b"u"} and len(fields) > 2 and fields[2].startswith(b"S"):
                return None

        diff = subprocess.run(
            program_argv(
                ["git", "diff", "--binary", "--no-ext-diff", "--no-textconv", "HEAD"],
                local_path,
            ),
            cwd=local_path,
            capture_output=True,
            timeout=10,
        )
        if diff.returncode != 0:
            return None

        untracked = subprocess.run(
            program_argv(["git", "ls-files", "--others", "--exclude-standard", "-z"], local_path),
            cwd=local_path,
            capture_output=True,
            timeout=10,
        )
        if untracked.returncode != 0:
            return None
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return None

    digest = hashlib.sha256()
    digest.update(len(diff.stdout).to_bytes(8, "big"))
    digest.update(diff.stdout)
    for raw_path in untracked.stdout.split(b"\0"):
        if not raw_path:
            continue
        try:
            path = Path(local_path) / os.fsdecode(raw_path)
            digest.update(len(raw_path).to_bytes(8, "big"))
            digest.update(raw_path)
            file_stat = path.lstat()
            digest.update(stat.S_IMODE(file_stat.st_mode).to_bytes(4, "big"))
            if stat.S_ISLNK(file_stat.st_mode):
                digest.update(b"symlink\0")
                target = os.fsencode(os.readlink(path))
                digest.update(len(target).to_bytes(8, "big"))
                digest.update(target)
            elif stat.S_ISREG(file_stat.st_mode):
                digest.update(b"file\0")
                digest.update(file_stat.st_size.to_bytes(8, "big"))
                with path.open("rb") as file:
                    for chunk in iter(lambda: file.read(64 * 1024), b""):
                        digest.update(chunk)
            else:
                return None
        except OSError:
            return None

    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Internal store selection
# ---------------------------------------------------------------------------


def _resolve_store_and_key(
    local_path: str,
    store: AuditCacheStore | None,
    cache_key: str | None,
) -> tuple[AuditCacheStore, str]:
    """Return ``(store, cache_key)`` per the two-form contract.

    * Both ``None``: build a default
      :class:`~darnit.stores.defaults.FilesystemAuditCacheStore` rooted at
      ``<tempdir>/darnit/<sha256(abspath(local_path))[:16]>`` and use
      cache_key ``"audit-cache"``. Byte-for-byte legacy path.
    * Both provided: return as-is.
    * Exactly one provided: :class:`TypeError` (partial-kwarg guardrail
      per contracts/audit-cache-wrapper.md).
    """
    if (store is None) != (cache_key is None):
        raise TypeError("store and cache_key must be passed together")
    if store is None:
        # Deferred import to keep the module import graph shallow.
        from darnit.stores.defaults import FilesystemAuditCacheStore

        store = FilesystemAuditCacheStore(_get_cache_dir(local_path))
        cache_key = "audit-cache"
    assert cache_key is not None  # narrow type
    return store, cache_key


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def write_audit_cache(
    local_path: str,
    results: list[CheckResult],
    summary: dict[str, int],
    level: int,
    framework: str,
    *,
    target: str | None = None,
    store: AuditCacheStore | None = None,
    cache_key: str | None = None,
) -> None:
    """Write audit results to the cache via the given (or default) store.

    Composes the cache envelope (version, timestamp, commit, commit_dirty,
    working_tree_fingerprint, level, framework, target, results, summary)
    and hands it to ``store.write(cache_key, envelope)``. Failures are logged
    at warning level and swallowed -- per feature 035 FR-007, cache-write failure
    MUST NOT propagate to the audit's exit code. An unknown working-tree
    state is recorded as None, making the entry unusable on subsequent reads.

    Args:
        local_path: Path to the repository root (used for git
            introspection and, when ``store`` is None, for default-store
            construction).
        results: The raw results list from ``run_sieve_audit()``.
        summary: Status count summary from ``run_sieve_audit()``.
        level: Maximum audit level that was evaluated.
        framework: Framework name (e.g. ``"openssf-baseline"``).
        target: Optional repository identity (e.g. ``"owner/repo"``) the
            operator named (decides trust). Saved in the envelope to
            prevent a trusted run's results from being reused by an
            untrusted one (issue #659).
        store: Optional :class:`AuditCacheStore` instance. When None, a
            legacy-path default store is constructed. Must be passed
            together with ``cache_key``.
        cache_key: Optional cache key string. When None, defaults to
            ``"audit-cache"`` (used with the default store's per-repo
            tempdir root). Must be passed together with ``store``.
    """
    store, cache_key = _resolve_store_and_key(local_path, store, cache_key)

    envelope: dict[str, Any] = {
        "version": CACHE_VERSION,
        "timestamp": datetime.now(UTC).isoformat(),
        "commit": _get_head_commit(local_path),
        "commit_dirty": _is_working_tree_dirty(local_path),
        "working_tree_fingerprint": _get_working_tree_fingerprint(local_path),
        "level": level,
        "framework": framework,
        "target": target,
        "results": results,
        "summary": summary,
    }

    try:
        store.write(cache_key, envelope)
    except Exception as exc:  # noqa: BLE001 -- FR-007 best-effort
        logger.warning(
            "audit cache write failed (non-fatal): %s: %s",
            type(exc).__name__,
            exc,
        )


def read_audit_cache(
    local_path: str,
    ttl_seconds: int = 3600,
    *,
    expected_framework: str | None = None,
    expected_level: int | None = None,
    expected_target: str | None | object = _UNSET,
    store: AuditCacheStore | None = None,
    cache_key: str | None = None,
) -> dict[str, Any] | None:
    """Read cached audit results if they are still fresh.

    Returns the full cache envelope (including ``results`` and
    ``summary``) when the cache exists, has a supported version, is
    within the TTL, matches expected scope (framework, level, target),
    and its git commit + working-tree fingerprint match the current repository
    state.

    Returns ``None`` on any mismatch, missing file, or corruption --
    callers should fall back to running a fresh audit. Never raises.

    Staleness enforcement (TTL / commit / working tree) lives here, NOT in the
    store; the store is a plain KV.
    """
    store, cache_key = _resolve_store_and_key(local_path, store, cache_key)

    try:
        data = store.read(cache_key)
    except Exception as exc:  # noqa: BLE001 -- read must never raise
        logger.debug("audit cache read failed: %s", exc)
        return None

    if data is None:
        logger.debug("No audit cache found for key %s", cache_key)
        return None

    if not isinstance(data, dict):
        logger.debug("Audit cache is not a JSON object")
        return None

    # Version check
    version = data.get("version")
    # Issue #542 review: an exact match, not an upper bound. A v1 envelope
    # may hold a filtered audit under the full-audit key, so reading it would
    # present a subset as the full audit. Older caches miss and are re-audited.
    if not isinstance(version, int) or version != CACHE_VERSION:
        logger.debug("Unknown audit cache version: %s", version)
        return None

    # Scope: the cached audit must cover what the caller is about to use it
    # for (issue #542, issue #659). A level-1, other-framework or different-target
    # run leaves a cache that is not the audit the caller asked for; reusing
    # it would make a consumer act on results that were never produced or
    # reuse trusted claims in an untrusted run. Filtered audits are never
    # written, see run_sieve_audit.
    if expected_framework is not None and data.get("framework") != expected_framework:
        logger.debug(
            "Audit cache scope mismatch: framework %r != expected %r",
            data.get("framework"),
            expected_framework,
        )
        return None
    if expected_level is not None and data.get("level") != expected_level:
        logger.debug(
            "Audit cache scope mismatch: level %r != expected %r",
            data.get("level"),
            expected_level,
        )
        return None
    if expected_target is not _UNSET and data.get("target") != expected_target:
        logger.debug(
            "Audit cache scope mismatch: target %r != expected %r",
            data.get("target"),
            expected_target,
        )
        return None

    # Staleness: TTL expiry
    timestamp_str = data.get("timestamp")
    if isinstance(timestamp_str, str):
        try:
            cached_time = datetime.fromisoformat(timestamp_str)
            age_seconds = (datetime.now(UTC) - cached_time).total_seconds()
            if age_seconds < 0:
                logger.debug("Audit cache timestamp is in the future")
                return None
            if age_seconds > ttl_seconds:
                logger.debug("Audit cache expired per TTL (%s seconds)", ttl_seconds)
                return None
        except (ValueError, TypeError):
            logger.debug("Audit cache has invalid timestamp: %s", timestamp_str)
            return None
    else:
        logger.debug("Audit cache missing timestamp")
        return None

    # Staleness: commit hash
    cached_commit = data.get("commit")
    if cached_commit is None:
        # Written in a non-git repo -> always stale.
        logger.debug("Audit cache has null commit -- treating as stale")
        return None

    current_commit = _get_head_commit(local_path)
    if current_commit != cached_commit:
        logger.debug(
            "Audit cache stale: commit %s != current %s",
            cached_commit,
            current_commit,
        )
        return None

    # Staleness: dirty state
    cached_dirty = data.get("commit_dirty")
    current_dirty = _is_working_tree_dirty(local_path)
    if not isinstance(cached_dirty, bool) or current_dirty is None:
        logger.debug("Audit cache working-tree state is unknown")
        return None
    if cached_dirty != current_dirty:
        logger.debug(
            "Audit cache stale: dirty %s != current %s",
            cached_dirty,
            current_dirty,
        )
        return None

    cached_fingerprint = data.get("working_tree_fingerprint")
    current_fingerprint = _get_working_tree_fingerprint(local_path)
    if (
        not isinstance(cached_fingerprint, str)
        or current_fingerprint is None
        or cached_fingerprint != current_fingerprint
    ):
        logger.debug("Audit cache stale: working-tree fingerprint changed or unknown")
        return None

    logger.debug("Audit cache hit (commit=%s, dirty=%s)", cached_commit, cached_dirty)
    return data


def invalidate_audit_cache(
    local_path: str,
    *,
    store: AuditCacheStore | None = None,
    cache_key: str | None = None,
) -> None:
    """Invalidate the audit cache by writing an expired envelope.

    Feature 035 clarify Q3: since the :class:`AuditCacheStore` Protocol
    has no ``delete(key)`` method, invalidation is implemented as an
    overwrite with an envelope whose timestamp is 1970-01-01T00:00:00Z.
    The next :func:`read_audit_cache` misses on the TTL check.

    The on-disk cache file remains until the next successful write
    overwrites it -- acceptable because the default cache path is an
    operator-invisible tempdir.

    Never raises. Write failures are logged at warning level and
    swallowed (same contract as :func:`write_audit_cache`).
    """
    store, cache_key = _resolve_store_and_key(local_path, store, cache_key)
    try:
        store.write(cache_key, dict(_EXPIRED_ENVELOPE))
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "audit cache invalidation failed (non-fatal): %s: %s",
            type(exc).__name__,
            exc,
        )
