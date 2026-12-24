"""Replace a file in one step, so a reader or an interrupted write never leaves half of it."""

from __future__ import annotations

import os
import secrets
import stat
import tempfile
from pathlib import Path


def _mode_for_umask(mode: int) -> int:
    """Apply the process umask to a requested creation mode."""
    umask = os.umask(0)
    os.umask(umask)
    return mode & ~umask


def _default_mode(path: Path, new_file_mode: int) -> int:
    """The permission bits of ``path``, or those the process umask gives a new file."""
    try:
        return stat.S_IMODE(os.stat(path).st_mode)
    except FileNotFoundError:
        return _mode_for_umask(new_file_mode)


def _default_mode_at(path: str, dir_fd: int, new_file_mode: int) -> int:
    """Get a regular file's mode relative to an open directory, or its creation mode."""
    try:
        current = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return _mode_for_umask(new_file_mode)
    if not stat.S_ISREG(current.st_mode):
        raise OSError(f"{path} is a symlink or not a regular file; refusing to write")
    return stat.S_IMODE(current.st_mode)


def _mkstemp_at(dir_fd: int, prefix: str) -> tuple[int, str]:
    """Create a temporary file in an already-open directory."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    for _ in range(100):
        name = f"{prefix}{secrets.token_hex(8)}.tmp"
        try:
            return os.open(name, flags, 0o600, dir_fd=dir_fd), name
        except FileExistsError:
            continue
    raise FileExistsError("could not allocate a unique temporary filename")


def atomic_write_bytes(
    path: str | os.PathLike[str],
    data: bytes,
    *,
    mode: int | None = None,
    dir_mode: int | None = None,
    prefix: str = ".tmp-",
    new_file_mode: int = 0o666,
    dir_fd: int | None = None,
) -> None:
    """Replace ``path`` with ``data`` via a temporary file in the same directory.

    The destination is replaced rather than opened in place. On any failure,
    including an interrupt, the destination is left as it was and the
    temporary file is removed.

    Args:
        mode: Permission bits of the written file. None keeps those of the
            file it replaces (git tracks the executable bit); a new file gets
            ``new_file_mode`` filtered by the process umask.
        dir_mode: Create missing parent directories, the last one with these
            permission bits. None requires the directory to exist.
        prefix: Name prefix of the temporary file.
        new_file_mode: Permission bits used when ``path`` does not exist.
        dir_fd: Open directory descriptor for a basename ``path``. This keeps
            temporary creation and replacement anchored to the same directory.
    """
    path_value = os.fspath(path)
    if dir_fd is not None:
        if Path(path_value).name != path_value or path_value in {".", ".."}:
            raise ValueError("path must be a basename when dir_fd is supplied")
        if dir_mode is not None:
            raise ValueError("dir_mode cannot be used with dir_fd")
        if mode is None:
            mode = _default_mode_at(path_value, dir_fd, new_file_mode)
        fd, tmp = _mkstemp_at(dir_fd, prefix)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                os.fchmod(f.fileno(), mode)
            os.replace(tmp, path_value, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=dir_fd)
            except FileNotFoundError:
                pass
            raise
        return

    path = Path(path_value)
    if dir_mode is not None:
        path.parent.mkdir(mode=dir_mode, parents=True, exist_ok=True)
    if mode is None:
        mode = _default_mode(path, new_file_mode)
    fd, tmp = tempfile.mkstemp(dir=os.fspath(path.parent), prefix=prefix, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


__all__ = ["atomic_write_bytes"]
