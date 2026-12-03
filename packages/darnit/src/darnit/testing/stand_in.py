"""Stand-in executables for offline, deterministic framework tests.

A corpus fixture can declare a tool such as ``zizmor`` that a control runs
through an ``exec`` step. These helpers write a small POSIX shell script that
prints a fixed stdout and exits with a fixed code, so the step exercises the
same code path as the real tool without a network call or a real install.
"""

from __future__ import annotations

from pathlib import Path


def write_stand_in_tool(
    bin_dir: Path,
    name: str,
    *,
    stdout: str = "",
    exit_code: int = 0,
    script: str = "",
) -> Path:
    """Write an executable ``bin_dir/name`` standing in for a real tool.

    It runs ``script`` (POSIX sh, with the tool's arguments as ``$@``), then
    writes ``stdout`` exactly (nothing when empty) and exits with
    ``exit_code``.
    """
    lines = ["#!/bin/sh", script]
    if stdout:
        output = bin_dir / f"{name}.stdout"
        output.write_text(stdout, encoding="utf-8")
        lines.append(f"cat '{output}'")
    lines.append(f"exit {exit_code}")
    tool = bin_dir / name
    tool.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tool.chmod(0o755)
    return tool
