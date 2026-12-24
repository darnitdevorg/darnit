"""Filesystem-backed ``AuditCacheStore`` default.

Feature 033 T016. Reads/writes cache envelopes under
``<root>/<sanitized_cache_key>.json`` with tempfile-then-rename atomic
semantics (matches the pre-feature behavior of
:mod:`darnit.core.audit_cache`).

MUST NOT raise on read or write per the AuditCacheStore Protocol's
best-effort contract; failures return None (read) or are logged and
swallowed (write).
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

from darnit.core.logging import get_logger
from darnit.stores.defaults.attestation import _sanitize_filename

logger = get_logger("stores.defaults.cache")


def _is_posix() -> bool:
    return os.name != "nt" and hasattr(os, "getuid")


def _ensure_private_dir(directory: Path) -> bool:
    """Create ``directory`` with 0o700 permissions and verify ownership on POSIX."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not _is_posix():
        return True
    if directory.is_symlink():
        logger.warning("Refusing symlinked audit cache directory: %s", directory)
        return False
    st = directory.lstat()
    if st.st_uid != os.getuid():
        logger.warning(
            "Refusing audit cache directory %s owned by uid %d (expected %d)",
            directory,
            st.st_uid,
            os.getuid(),
        )
        return False
    if stat.S_IMODE(st.st_mode) & (stat.S_IRWXG | stat.S_IRWXO):
        os.chmod(directory, 0o700)
    return True


def _is_safe_cache_target(target: Path) -> bool:
    """Return True if ``target`` and its parent are non-symlinks owned by current user."""
    if not _is_posix():
        return True
    if target.parent.is_symlink() or target.is_symlink():
        logger.warning("Refusing symlinked audit cache path: %s", target)
        return False
    uid = os.getuid()
    if target.parent.lstat().st_uid != uid or target.lstat().st_uid != uid:
        logger.warning("Refusing audit cache path not owned by current user: %s", target)
        return False
    return True


class FilesystemAuditCacheStore:
    """Read/write cache envelopes under ``<root>``."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    def _path(self, cache_key: str) -> Path:
        return self._root / f"{_sanitize_filename(cache_key)}.json"

    def read(self, cache_key: str) -> dict[str, Any] | None:
        target = self._path(cache_key)
        if not target.exists():
            return None
        try:
            if not _is_safe_cache_target(target):
                return None
            with open(target, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as err:
            logger.debug("audit cache read failed for %s: %s", target, err)
            return None

    def write(self, cache_key: str, envelope: dict[str, Any]) -> None:
        target = self._path(cache_key)
        try:
            if not _ensure_private_dir(target.parent):
                return
            if _is_posix() and target.is_symlink():
                logger.warning("Refusing to write audit cache through symlink: %s", target)
                return
            # Atomic write: tempfile then rename (matches pre-feature
            # semantics from darnit.core.audit_cache).
            fd, tmp_path = tempfile.mkstemp(
                dir=str(target.parent),
                suffix=".tmp",
                prefix="audit-cache-",
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(envelope, f, indent=2)
                if _is_posix():
                    os.chmod(tmp_path, 0o600)
                os.replace(tmp_path, str(target))
            except Exception:
                # Best-effort cleanup on rename failure.
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
        except OSError as err:
            logger.warning("audit cache write failed for %s: %s", target, err)

    def close(self) -> None:
        return None


__all__ = ["FilesystemAuditCacheStore"]
