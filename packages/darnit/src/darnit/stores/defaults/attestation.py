"""Filesystem-backed ``AttestationStore`` default.

Feature 033 T016. Writes each attestation bundle to
``<root>/<bundle_id>.<ext>`` where ``<ext>`` derives from the
content_type argument. Reproduces the pre-feature on-disk layout
(``.darnit/attestations/`` under a repo root).
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from darnit.core.atomic_write import atomic_write_bytes
from darnit.stores.errors import StoreOperationError

# Content-type -> filesystem extension. Keeps darnit's on-disk
# convention explicit and stable for downstream tooling (Sigstore
# verifiers, in-toto readers) that grep for these suffixes.
_CONTENT_TYPE_EXT: dict[str, str] = {
    "application/vnd.in-toto+json": ".intoto.json",
    "application/vnd.dev.sigstore.bundle+json": ".sigstore.json",
    "application/json": ".json",
}


def _inside(root: str, path: str) -> bool:
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:
        return False


def _check_configured_path(configured_root: Path) -> None:
    """Refuse a symlink at the store root or its immediate parent directory.

    Ancestors above that (for example a checkout under ``~/work`` where
    ``work`` is a symlink) are allowed: the store root is resolved once and
    the final target must stay inside that resolved root.
    """
    if os.path.islink(configured_root):
        raise OSError(f"{configured_root} is a symlink; refusing to write")
    if os.path.islink(configured_root.parent):
        raise OSError(
            f"{configured_root.parent} is a symlink; refusing to write"
        )


def _check_within_root(resolved_root: Path, target: Path) -> None:
    """Refuse a target whose real path leaves the resolved store root."""
    real_target = os.path.realpath(target)
    if not _inside(os.fspath(resolved_root), real_target):
        raise OSError(
            f"{target} is a symlink or resolves outside {resolved_root}; refusing to write"
        )


def _write_regular_bytes(resolved_root: Path, target: Path, bundle_bytes: bytes) -> None:
    """Create parent dirs safely and atomically write only to a regular file."""
    _check_within_root(resolved_root, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    _check_within_root(resolved_root, target)
    dir_flags = getattr(os, "O_RDONLY", 0) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    if os.open in os.supports_dir_fd and os.replace in os.supports_dir_fd and getattr(os, "O_DIRECTORY", 0):
        dir_fd = os.open(target.parent, dir_flags)
        try:
            name = target.name
            try:
                st = os.lstat(name, dir_fd=dir_fd)
            except FileNotFoundError:
                st = None
            if st is not None and not stat.S_ISREG(st.st_mode):
                raise OSError(f"{target} is a symlink or not a regular file; refusing to write")
            atomic_write_bytes(
                name,
                bundle_bytes,
                dir_fd=dir_fd,
                prefix=".attestation-",
                new_file_mode=0o644,
            )
        finally:
            os.close(dir_fd)
    else:
        if os.path.lexists(target) and not stat.S_ISREG(os.lstat(target).st_mode):
            raise OSError(f"{target} is a symlink or not a regular file; refusing to write")
        atomic_write_bytes(target, bundle_bytes, prefix=".attestation-", new_file_mode=0o644)


class FilesystemAttestationStore:
    """Write attestation bundles under ``<root>/<bundle_id>.<ext>``."""

    def __init__(self, root: Path) -> None:
        self._configured_root = Path(root)
        self._root = Path(os.path.realpath(root))

    def write(self, bundle_id: str, bundle_bytes: bytes, content_type: str) -> None:
        ext = _CONTENT_TYPE_EXT.get(content_type, ".bin")
        safe_id = _sanitize_filename(bundle_id)
        target = self._root / f"{safe_id}{ext}"
        try:
            _check_configured_path(self._configured_root)
            _write_regular_bytes(self._root, target, bundle_bytes)
        except OSError as err:
            raise StoreOperationError(
                f"failed to write attestation bundle to {target}: {err}"
            ) from err

    def close(self) -> None:
        return None


_FILENAME_UNSAFE = re.compile(r"[^A-Za-z0-9._+@-]")


def _sanitize_filename(name: str) -> str:
    """Replace filesystem-unsafe characters with `_` for cross-platform safety."""
    return _FILENAME_UNSAFE.sub("_", name) or "unnamed"


__all__ = ["FilesystemAttestationStore"]
