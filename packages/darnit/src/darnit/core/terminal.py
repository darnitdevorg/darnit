"""Shared helper for opening separate read/write streams on a controlling terminal.

Opening ``/dev/tty`` with mode ``"r+"`` in Python 3 fails with
``io.UnsupportedOperation: File or stream is not seekable`` because
``io.TextIOWrapper`` requires a seekable underlying buffer for read-write
text mode. Opening separate ``"r"`` and ``"w"`` streams avoids that check
while preserving independent input and output handles on the same terminal.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import TextIO

DEFAULT_TTY_PATH = "/dev/tty"
WINDOWS_TTY_INPUT_PATH = "CONIN$"
WINDOWS_TTY_OUTPUT_PATH = "CONOUT$"


def default_tty_paths() -> tuple[str, str]:
    """Return ``(input_path, output_path)`` for the current platform's terminal."""
    if sys.platform == "win32":
        return WINDOWS_TTY_INPUT_PATH, WINDOWS_TTY_OUTPUT_PATH
    return DEFAULT_TTY_PATH, DEFAULT_TTY_PATH


def default_tty_label() -> str:
    """Return a display label for the current platform's default terminal device."""
    in_path, out_path = default_tty_paths()
    return in_path if in_path == out_path else f"{in_path}/{out_path}"


@dataclass
class TtyStreams:
    """Paired read/write text streams connected to a controlling terminal."""

    input: TextIO
    output: TextIO
    _closed: bool = field(default=False, init=False, repr=False)

    def close(self) -> None:
        """Close both terminal streams. Idempotent."""
        if self._closed:
            return
        self._closed = True
        for stream in (self.input, self.output):
            try:
                stream.close()
            except OSError:
                pass

    def __enter__(self) -> TtyStreams:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def open_tty_streams(
    tty_path: str | None = None,
    *,
    encoding: str = "utf-8",
) -> TtyStreams:
    """Open separate read-only and write-only text streams on a controlling terminal.

    When ``tty_path`` is ``None``, uses the platform default terminal devices
    (``CONIN$`` / ``CONOUT$`` on Windows, ``/dev/tty`` elsewhere). When
    ``tty_path`` is provided, both streams open that path. If opening the
    output stream fails, the already-opened input stream is closed before the
    exception propagates.
    """
    if tty_path is None:
        in_path, out_path = default_tty_paths()
    else:
        in_path, out_path = tty_path, tty_path

    tty_in = open(in_path, encoding=encoding)  # noqa: SIM115
    try:
        tty_out = open(out_path, "w", buffering=1, encoding=encoding)  # noqa: SIM115
    except BaseException:
        try:
            tty_in.close()
        except OSError:
            pass
        raise
    return TtyStreams(input=tty_in, output=tty_out)


__all__ = [
    "DEFAULT_TTY_PATH",
    "WINDOWS_TTY_INPUT_PATH",
    "WINDOWS_TTY_OUTPUT_PATH",
    "TtyStreams",
    "default_tty_label",
    "default_tty_paths",
    "open_tty_streams",
]
