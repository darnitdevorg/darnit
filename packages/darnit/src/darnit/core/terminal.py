"""Shared helper for opening separate read/write streams on a controlling terminal.

Opening ``/dev/tty`` with mode ``"r+"`` in Python 3 fails with
``io.UnsupportedOperation: File or stream is not seekable`` because
``io.TextIOWrapper`` requires a seekable underlying buffer for read-write
text mode. Opening separate ``"r"`` and ``"w"`` streams avoids that check
while preserving independent input and output handles on the same terminal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TextIO

DEFAULT_TTY_PATH = "/dev/tty"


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
    tty_path: str = DEFAULT_TTY_PATH,
    *,
    encoding: str = "utf-8",
) -> TtyStreams:
    """Open separate read-only and write-only text streams on ``tty_path``.

    If opening the output stream fails, the already-opened input stream is
    closed before the exception propagates.
    """
    tty_in = open(tty_path, encoding=encoding)  # noqa: SIM115
    try:
        tty_out = open(tty_path, "w", buffering=1, encoding=encoding)  # noqa: SIM115
    except BaseException:
        try:
            tty_in.close()
        except OSError:
            pass
        raise
    return TtyStreams(input=tty_in, output=tty_out)


__all__ = ["DEFAULT_TTY_PATH", "TtyStreams", "open_tty_streams"]
