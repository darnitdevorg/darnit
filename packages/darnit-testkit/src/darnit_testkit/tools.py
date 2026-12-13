"""Helpers for creating stand-in command-line tools in tests."""

from pathlib import Path


def write_stand_in_tool(
    bin_dir: Path,
    name: str,
    *,
    stdout: str = "",
    exit_code: int = 0,
    script: str = "",
) -> Path:
    """Write an executable stand-in for a real command-line tool.

    The generated executable uses POSIX ``sh``. It runs ``script`` with the
    tool arguments available as ``$@``, writes ``stdout`` when provided,
    and exits with ``exit_code``.
    """
    bin_dir.mkdir(parents=True, exist_ok=True)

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
