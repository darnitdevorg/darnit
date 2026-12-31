"""Helpers shared by more than one test suite (not fixtures)."""

from __future__ import annotations

import atexit
import functools
import hashlib
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest

_WIN_LAUNCHER_CS = r"""
using System;
using System.Diagnostics;
using System.IO;
using System.Text;

class Launcher {
    static string QuoteArg(string arg) {
        if (arg.Length > 0 && arg.IndexOfAny(new char[] { ' ', '\t', '\n', '\v', '"' }) == -1) {
            return arg;
        }
        var sb = new StringBuilder();
        sb.Append('"');
        int backslashes = 0;
        foreach (char c in arg) {
            if (c == '\\') {
                backslashes++;
            } else if (c == '"') {
                sb.Append('\\', backslashes * 2 + 1);
                sb.Append('"');
                backslashes = 0;
            } else {
                sb.Append('\\', backslashes);
                sb.Append(c);
                backslashes = 0;
            }
        }
        sb.Append('\\', backslashes * 2);
        sb.Append('"');
        return sb.ToString();
    }

    static int Main(string[] args) {
        string self = Process.GetCurrentProcess().MainModule.FileName;
        string dir = Path.GetDirectoryName(self);
        string stem = Path.GetFileNameWithoutExtension(self);
        string cfg = Path.Combine(dir, "." + stem + ".standin.cfg");
        string[] lines = File.ReadAllLines(cfg, Encoding.UTF8);
        var psi = new ProcessStartInfo();
        psi.FileName = lines[0];
        var sb = new StringBuilder();
        sb.Append(QuoteArg("-I"));
        sb.Append(' ');
        sb.Append(QuoteArg(lines[1]));
        foreach (string arg in args) {
            sb.Append(' ');
            sb.Append(QuoteArg(arg));
        }
        psi.Arguments = sb.ToString();
        psi.UseShellExecute = false;
        using (var proc = Process.Start(psi)) {
            proc.WaitForExit();
            return proc.ExitCode;
        }
    }
}
"""


@functools.lru_cache(maxsize=1)
def _windows_launcher_exe() -> Path:
    """Compile a tiny Windows .exe launcher once per process for stand-in tools."""
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    csc = windir / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    if not csc.is_file():
        csc = windir / "Microsoft.NET" / "Framework" / "v4.0.30319" / "csc.exe"
    if not csc.is_file():
        raise FileNotFoundError(f"C# compiler not found at {csc}")
    build_dir = Path(tempfile.mkdtemp(prefix="darnit-win-launcher-"))
    atexit.register(shutil.rmtree, build_dir, True)
    cs_path = build_dir / "launcher.cs"
    exe_path = build_dir / "launcher.exe"
    cs_path.write_text(_WIN_LAUNCHER_CS, encoding="utf-8")
    subprocess.run(
        [str(csc), "/nologo", "/optimize+", f"/out:{exe_path}", str(cs_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return exe_path


def write_windows_python_exe(bin_dir: Path, name: str, script_path: Path) -> Path:
    """Create ``bin_dir/<name>.exe`` that runs ``script_path`` with ``sys.executable``."""
    bin_dir = bin_dir.resolve()
    script_path = script_path.resolve()
    cfg_path = bin_dir / f".{name}.standin.cfg"
    cfg_path.write_text(f"{sys.executable}\n{script_path}\n", encoding="utf-8", newline="\n")
    exe_path = bin_dir / f"{name}.exe"
    shutil.copyfile(_windows_launcher_exe(), exe_path)
    return exe_path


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


def program_name(program: str) -> str:
    """The name a test stub matches a started program by.

    darnit starts programs by absolute path (darnit.core.executables):
    ``/usr/bin/git`` and ``C:\\...\\git.exe`` are both ``git``.
    """
    name = os.path.basename(program)
    stem, extension = os.path.splitext(name)
    return stem if extension.lower() in {".exe", ".cmd", ".bat"} else name


def bare_argv(argv: list[str] | tuple[str, ...]) -> list[str]:
    """``argv`` with its program written as :func:`program_name`, for comparing commands."""
    return [program_name(argv[0]), *argv[1:]] if argv else []


def find_windows_sh() -> str | None:
    """Locate a native ``sh.exe`` on Windows (PATH or Git for Windows)."""
    if found := shutil.which("sh.exe"):
        return str(Path(found).resolve())
    if git := shutil.which("git"):
        candidate = Path(git).resolve().parent.parent / "bin" / "sh.exe"
        if candidate.is_file():
            return str(candidate)
    for prefix in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
        if prefix:
            candidate = Path(prefix) / "Git" / "bin" / "sh.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def write_stand_in_tool(bin_dir: Path, name: str, *, stdout: str = "", exit_code: int = 0, script: str = "") -> Path:
    """Write an executable ``bin_dir/name`` standing in for a real tool such as ``zizmor``.

    It runs ``script`` (POSIX sh, with the tool's arguments as ``$@``),
    then writes ``stdout`` exactly (nothing when empty) and exits with
    ``exit_code``.
    """
    if os.name == "nt":
        bin_dir = bin_dir.resolve()
        stdout_path = bin_dir / f".{name}.standin.stdout"
        if stdout:
            stdout_path.write_bytes(stdout.encode("utf-8"))

        runner_py = bin_dir / f".{name}.standin.py"
        if script:
            sh_exe = find_windows_sh()
            sh_lines = [script]
            if stdout:
                sh_lines.append(f"cat {shlex.quote(stdout_path.as_posix())}")
            sh_lines.append(f"exit {exit_code}")
            sh_path = bin_dir / f".{name}.standin.sh"
            sh_path.write_text("\n".join(sh_lines) + "\n", encoding="utf-8", newline="\n")
            runner_py.write_text(
                "\n".join(
                    [
                        "import os, shlex, subprocess, sys, tempfile",
                        f"sh_exe = {sh_exe!r}",
                        "if not sh_exe:",
                        "    sys.stderr.write('sh.exe not found on Windows\\n')",
                        "    sys.exit(127)",
                        "env = {**os.environ, 'MSYS_NO_PATHCONV': '1', 'MSYS2_ARG_CONV_EXCL': '*'}",
                        "quoted = ' '.join(shlex.quote(a) for a in sys.argv[1:])",
                        f"body = (f'set -- {{quoted}}\\n' if quoted else 'set --\\n') + open({str(sh_path)!r}, encoding='utf-8').read()",
                        "fd, wrapper = tempfile.mkstemp(suffix='.sh')",
                        "try:",
                        "    with os.fdopen(fd, 'w', encoding='utf-8', newline='\\n') as f:",
                        "        f.write(body)",
                        "    res = subprocess.run([sh_exe, wrapper], env=env, check=False)",
                        "finally:",
                        "    os.unlink(wrapper)",
                        "sys.exit(res.returncode)",
                    ]
                )
                + "\n",
                encoding="utf-8",
                newline="\n",
            )
        else:
            runner_py.write_text(
                "\n".join(
                    [
                        "import sys",
                        "from pathlib import Path",
                        f"if {bool(stdout)!r}:",
                        f"    sys.stdout.buffer.write(Path({str(stdout_path)!r}).read_bytes())",
                        "    sys.stdout.buffer.flush()",
                        f"sys.exit({exit_code})",
                    ]
                )
                + "\n",
                encoding="utf-8",
                newline="\n",
            )
        return write_windows_python_exe(bin_dir, name, runner_py)

    lines = ["#!/bin/sh", script]
    if stdout:
        output = bin_dir / f"{name}.stdout"
        output.write_text(stdout, encoding="utf-8")
        lines.append(f"cat {shlex.quote(str(output))}")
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
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return tool
