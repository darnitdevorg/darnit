"""Keep child processes off the MCP input pipe."""

from __future__ import annotations

import io
import os
import sys


def isolate_stdin() -> None:
    """Move the MCP input to a private descriptor and give children the null device.

    The server always has a read pending on stdin. On Windows a child that
    inherits that pipe can hang (git does, at startup), and on any OS a child
    that reads it takes the client's messages. The ``mcp`` package does this
    itself in 2.x.
    """
    try:
        if sys.stdin.fileno() != 0:
            return
    except (AttributeError, OSError, ValueError):
        return
    private_fd = os.dup(0)
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)
    if sys.platform == "win32":
        _point_std_input_at_fd0()
    sys.stdin = io.TextIOWrapper(os.fdopen(private_fd, "rb"), encoding="utf-8")


def _point_std_input_at_fd0() -> None:
    """Update the handle Windows gives to children.

    The C runtime does this inside ``dup2`` only for console programs, not under
    ``pythonw``.
    """
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.SetStdHandle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
    kernel32.SetStdHandle(-10 & 0xFFFFFFFF, msvcrt.get_osfhandle(0))  # STD_INPUT_HANDLE
