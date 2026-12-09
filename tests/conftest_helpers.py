"""Helpers shared by more than one test suite (not fixtures)."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest


def snapshot(root: Path) -> dict[str, str | None]:
    """Every path under ``root`` except ``.git/``, mapped to a content digest (None for directories)."""
    tree: dict[str, str | None] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if relative.parts[0] == ".git":
            continue
        tree[relative.as_posix()] = None if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
    return tree


def assert_unchanged(root: Path, before: dict[str, str | None]) -> None:
    """Fail naming every file created, modified, or deleted since ``before``."""
    after = snapshot(root)
    created = sorted(set(after) - set(before))
    deleted = sorted(set(before) - set(after))
    modified = sorted(p for p in set(before) & set(after) if before[p] != after[p])
    assert not (created or deleted or modified), (
        f"repository changed: created={created} modified={modified} deleted={deleted}"
    )


def write_stand_in_tool(bin_dir: Path, name: str, *, stdout: str = "", exit_code: int = 0, script: str = "") -> Path:
    """Write an executable ``bin_dir/name`` standing in for a real tool such as ``zizmor``.

    It runs ``script`` (POSIX sh, with the tool's arguments as ``$@``),
    then writes ``stdout`` exactly (nothing when empty) and exits with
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


def stand_in_tool(
    monkeypatch: pytest.MonkeyPatch,
    bin_dir: Path,
    name: str,
    *,
    stdout: str = "",
    exit_code: int = 0,
    script: str = "",
) -> Path:
    """Put a stand-in ``name`` (``write_stand_in_tool``) first on ``PATH``."""
    tool = write_stand_in_tool(bin_dir, name, stdout=stdout, exit_code=exit_code, script=script)
    if sys.platform == "win32" or os.name == "nt":
        wrapper = bin_dir / f"{name}.cmd"
        lines = ["@echo off"]
        if stdout:
            output = bin_dir / f"{name}.stdout"
            lines.append(f'type "{output}"')
        lines.append(f"exit /b {exit_code}")
        wrapper.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")

        # CreateProcess cannot launch a .cmd file directly with shell=False.
        original_run = subprocess.run

        def run_with_cmd_wrapper(*args, **kwargs):
            command = args[0] if args else kwargs.get("args")
            if isinstance(command, (list, tuple)) and command and command[0] == name:
                wrapped_command = [
                    os.environ.get("COMSPEC", "cmd.exe"),
                    "/d",
                    "/c",
                    str(wrapper),
                    *command[1:],
                ]
                if args:
                    args = (wrapped_command, *args[1:])
                else:
                    kwargs["args"] = wrapped_command
            return original_run(*args, **kwargs)

        monkeypatch.setattr(subprocess, "run", run_with_cmd_wrapper)
    monkeypatch.setenv("PATH", f"{str(bin_dir)}{os.pathsep}{os.environ.get('PATH', '')}")
    return tool
