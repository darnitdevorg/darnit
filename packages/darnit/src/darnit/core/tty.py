"""Operator terminal channel (``/dev/tty``) helpers.

The interactive approvals and harnesses prompt on ``/dev/tty`` -- the private
operator channel used by git, ssh, sudo.

The stream must be line-buffered for ``readline`` semantics and must tolerate
a non-seekable device: a text-mode ``r+`` wrapper over a character device is
seekable only via the buffered random layer, which raises
``io.UnsupportedOperation`` on a real terminal (#825).
"""

from __future__ import annotations

import io
from typing import TextIO


def open_tty_stream() -> TextIO:
    """Open ``/dev/tty`` as a line-buffered, readable/writable text stream.

    Uses an unbuffered bidirectional raw file wrapped in a
    ``BufferedRWPair`` + ``TextIOWrapper`` (line buffered, UTF-8) rather than
    the default ``r+`` text-mode wrapper, whose buffered random layer requires
    a seekable stream and fails with ``io.UnsupportedOperation`` on a terminal.

    Returns:
        TextIO: A line-buffered text stream over the tty.

    Raises:
        OSError: If the tty cannot be opened.
    """
    raw = open("/dev/tty", "r+b", buffering=0)  # noqa: SIM115
    return io.TextIOWrapper(io.BufferedRWPair(raw, raw), encoding="utf-8", line_buffering=True)
