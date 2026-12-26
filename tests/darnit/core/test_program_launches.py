# SPDX-License-Identifier: Apache-2.0
"""Every program the packages start goes through darnit.core.executables.

CI has no Windows job, so a new ``subprocess.run(["git", ...])`` would bring
back the current-directory program search unnoticed. This reads the package
sources (it runs nothing) and requires each launch's command to be a
``program_argv(...)`` call, unless that exact command, in that function, is
listed below with a reason. Exceptions name the command rather than a line
number, so a second launch added to the same function is still caught.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SOURCES = sorted(ROOT.glob("packages/*/src/**/*.py"))

# Calls whose first argument is the command to start.
_LAUNCHES = {
    ("subprocess", "run"),
    ("subprocess", "Popen"),
    ("subprocess", "call"),
    ("subprocess", "check_call"),
    ("subprocess", "check_output"),
    ("asyncio", "create_subprocess_exec"),
}
# Never allowed: they search for the program themselves, or go through a shell.
_FORBIDDEN = {
    ("shutil", "which"),
    ("asyncio", "create_subprocess_shell"),
    ("os", "system"),
    ("os", "popen"),
    ("os", "startfile"),
    ("subprocess", "getoutput"),
    ("subprocess", "getstatusoutput"),
}
_FORBIDDEN_PREFIXES = {("os", "exec"), ("os", "spawn"), ("os", "posix_spawn")}
_MODULES = {"subprocess", "shutil", "asyncio", "os"}

_OPENGREP = "packages/darnit-baseline/src/darnit_baseline/threat_model/opengrep_runner.py"
_MCP_POOL = "packages/darnit/src/darnit/sieve/mcp_pool.py"

# (file relative to the repository, enclosing function, command as written): reason.
ALLOWED = {
    (_OPENGREP, "_capture_version", "[binary, '--version']"): (
        "the binary was already resolved by find_executable(candidate, repo_root) in _detect_binary"
    ),
    (_OPENGREP, "run_opengrep", "argv"): (
        "argv[0] is the binary already resolved by find_executable(candidate, repo_root) in _detect_binary"
    ),
    (_MCP_POOL, "_open_session_async", "command[0]"): (
        "receives the MCP server command already resolved by find_executable to an absolute path"
    ),
}


def _launches(path: Path) -> list[tuple[str, int, str, str]]:
    """(enclosing function, line, command, problem) for each launch in ``path`` not wrapped in program_argv."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    aliases = {}  # local name -> module, for ``import subprocess as sp``
    imported = {}  # local name -> (module, name), for ``from subprocess import run``
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in _MODULES:
                    aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module in _MODULES:
            for alias in node.names:
                imported[alias.asname or alias.name] = (node.module, alias.name)

    def target(call: ast.Call) -> tuple[str, str] | None:
        func = call.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in aliases:
            return aliases[func.value.id], func.attr
        if isinstance(func, ast.Name) and func.id in imported:
            return imported[func.id]
        if isinstance(func, ast.Name) and func.id == "StdioServerParameters":
            return "mcp", "StdioServerParameters"
        return None

    found: list[tuple[str, int, str, str]] = []

    def visit(node: ast.AST, function: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else function
            if isinstance(child, ast.Call) and (called := target(child)) is not None:
                module, attr = called
                label = f"{module}.{attr}"
                command = child.args[0] if child.args else None
                if called == ("mcp", "StdioServerParameters"):
                    command = next((k.value for k in child.keywords if k.arg == "command"), command)
                written = ast.unparse(command) if command is not None else "<none>"
                if called in _FORBIDDEN or any(module == m and attr.startswith(p) for m, p in _FORBIDDEN_PREFIXES):
                    # Keyed by the call, so no ALLOWED entry can match it by accident.
                    problem = f"{label} is not allowed; use darnit.core.executables"
                    found.append((name, child.lineno, f"<{label}>", problem))
                elif called == ("mcp", "StdioServerParameters"):
                    found.append((name, child.lineno, written, f"{label} starts {written}"))
                elif called in _LAUNCHES:
                    wrapped = isinstance(command, ast.Call) and (
                        getattr(command.func, "id", None) == "program_argv"
                        or getattr(command.func, "attr", None) == "program_argv"
                    )
                    if not wrapped:
                        found.append((name, child.lineno, written, f"{label}({written}) is not program_argv(...)"))
            visit(child, name)

    visit(tree, "<module>")
    return found


def _all_launches() -> dict[tuple[str, str, str], list[str]]:
    result: dict[tuple[str, str, str], list[str]] = {}
    for path in SOURCES:
        relative = path.relative_to(ROOT).as_posix()
        for function, line, command, problem in _launches(path):
            result.setdefault((relative, function, command), []).append(f"line {line}: {problem}")
    return result


def test_sources_were_found() -> None:
    assert len(SOURCES) > 100


def test_every_program_launch_goes_through_the_resolver() -> None:
    unlisted = {site: problems for site, problems in _all_launches().items() if site not in ALLOWED}
    assert not unlisted, (
        "Start programs with subprocess.run(program_argv([...], repo_root), ...) from "
        "darnit.core.executables, or add the call to ALLOWED with a reason:\n"
        + "\n".join(f"{file} {function}: {'; '.join(problems)}" for (file, function, _), problems in unlisted.items())
    )


def test_every_listed_exception_still_exists() -> None:
    """A listed command that is no longer started there should come off the list."""
    stale = sorted(set(ALLOWED) - set(_all_launches()))
    assert not stale, f"no longer launch a program, remove from ALLOWED: {stale}"


@pytest.mark.parametrize(
    "source",
    [
        'import subprocess\nsubprocess.run(["git", "status"])\n',
        'import subprocess as sp\nsp.Popen(["gh"])\n',
        'from subprocess import check_output\ncheck_output(["git"])\n',
        'import shutil\nshutil.which("git")\n',
        'import os\nos.system("git status")\n',
        'import os\nos.execvp("git", ["git"])\n',
        'import os\nos.posix_spawnp("git", ["git"], {})\n',
        'import subprocess\nsubprocess.getoutput("git status")\n',
    ],
)
def test_the_check_catches_a_bare_launch(source: str, tmp_path: Path) -> None:
    path = tmp_path / "example.py"
    path.write_text(source, encoding="utf-8")
    assert _launches(path)


def test_the_check_accepts_a_wrapped_launch(tmp_path: Path) -> None:
    path = tmp_path / "example.py"
    path.write_text(
        "import subprocess\n"
        "from darnit.core.executables import program_argv\n"
        'subprocess.run(program_argv(["git", "status"], "/repo"), check=False)\n',
        encoding="utf-8",
    )
    assert _launches(path) == []


def test_an_exception_covers_only_its_own_command(tmp_path: Path) -> None:
    """A second bare launch in a function with a listed exception is reported separately."""
    path = tmp_path / "example.py"
    path.write_text(
        "import os, subprocess\n"
        "def main():\n"
        "    subprocess.run([os.environ.get('SHELL', 'sh')])\n"
        '    subprocess.run(["git", "status"])\n',
        encoding="utf-8",
    )
    commands = [command for _, _, command, _ in _launches(path)]
    assert commands == ["[os.environ.get('SHELL', 'sh')]", "['git', 'status']"]
