# SPDX-License-Identifier: Apache-2.0
"""Programs are never started from the audited repository.

On Windows a bare program name is looked up in the current directory before
PATH, and darnit usually runs with the audited repository as its current
directory. darnit.core.executables resolves every program to an absolute
path on PATH, outside the repository. No test here executes a planted file.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from darnit.core import executables
from darnit.core.executables import (
    ExecutableNotFoundError,
    find_executable,
    harden_windows_program_search,
    program_argv,
    resolve_executable,
)

WINDOWS = sys.platform == "win32"
windows_only = pytest.mark.skipif(not WINDOWS, reason="the current-directory program search is Windows-only")


def _tool(directory: Path, name: str, suffix: str = ".exe") -> Path:
    """Create a stand-in program file (never run) that the resolver will accept."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name + suffix if WINDOWS else name)
    path.write_bytes(b"not a real program\n")
    if not WINDOWS:
        path.chmod(0o755)
    return path


def _path(*entries: Path | str) -> str:
    return os.pathsep.join(str(e) for e in entries)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "audited-repo"
    root.mkdir()
    return root


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    return tmp_path / "tools" / "bin"


def test_finds_a_program_on_an_absolute_path_entry(repo: Path, outside: Path) -> None:
    tool = _tool(outside, "git")
    assert find_executable("git", repo, path=_path(outside)) == str(tool)


def test_path_entry_inside_the_repository_is_skipped_and_search_continues(repo: Path, outside: Path) -> None:
    _tool(repo, "git")
    real = _tool(outside, "git")
    assert find_executable("git", repo, path=_path(repo, outside)) == str(real)


def test_nested_directory_inside_the_repository_is_skipped(repo: Path, outside: Path) -> None:
    _tool(repo / "tools" / "bin", "git")
    real = _tool(outside, "git")
    assert find_executable("git", repo, path=_path(repo / "tools" / "bin", outside)) == str(real)


def test_only_a_planted_program_means_not_found(repo: Path) -> None:
    _tool(repo, "git")
    assert find_executable("git", repo, path=_path(repo)) is None
    with pytest.raises(ExecutableNotFoundError):
        resolve_executable("git", repo, path=_path(repo))


def test_not_found_is_a_file_not_found_error(repo: Path, outside: Path) -> None:
    outside.mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        resolve_executable("no-such-program-darnit", repo, path=_path(outside))


@pytest.mark.parametrize("entry", ["", ".", "bin", os.path.join(".", "bin")])
def test_relative_and_empty_path_entries_are_ignored(entry: str, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _tool(repo, "git")
    _tool(repo / "bin", "git")
    monkeypatch.chdir(repo)
    assert find_executable("git", path=entry) is None


def test_relative_program_path_is_refused(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _tool(repo / "bin", "git")
    monkeypatch.chdir(repo)
    assert find_executable(os.path.join("bin", "git")) is None


def test_absolute_program_inside_the_repository_is_refused(repo: Path, outside: Path) -> None:
    planted = _tool(repo, "git")
    real = _tool(outside, "git")
    assert find_executable(str(planted), repo) is None
    assert find_executable(str(real), repo) == str(real)


def test_without_a_repository_only_the_path_filter_applies(outside: Path) -> None:
    tool = _tool(outside, "gh")
    assert find_executable("gh", path=_path("", ".", outside)) == str(tool)


def test_program_argv_replaces_only_the_program(repo: Path, outside: Path) -> None:
    tool = _tool(outside, "git")
    assert program_argv(["git", "-C", str(repo), "rev-parse", "HEAD"], repo, path=_path(outside)) == [
        str(tool),
        "-C",
        str(repo),
        "rev-parse",
        "HEAD",
    ]


def test_program_argv_of_an_empty_command_raises() -> None:
    with pytest.raises(ExecutableNotFoundError):
        program_argv([])


def test_default_search_path_is_the_process_path(repo: Path, outside: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tool = _tool(outside, "zizmor")
    monkeypatch.setenv("PATH", _path(repo, outside))
    assert resolve_executable("zizmor", repo) == str(tool)


@pytest.mark.skipif(WINDOWS, reason="POSIX permission bits")
def test_non_executable_file_is_ignored_on_posix(outside: Path) -> None:
    outside.mkdir(parents=True)
    (outside / "git").write_text("")
    assert find_executable("git", path=_path(outside)) is None


def test_a_real_call_site_never_starts_the_planted_git(
    repo: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The remote lookup (identity detection, early in every audit) runs the git from PATH, not the repo's."""
    from darnit.core import utils

    planted = _tool(repo, "git")
    real = _tool(outside, "git")
    monkeypatch.setenv("PATH", _path(repo, outside))
    monkeypatch.chdir(repo)
    started: list[list[str]] = []

    def fake_run(argv: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        started.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "https://github.com/o/r.git\n", "")

    monkeypatch.setattr(utils.subprocess, "run", fake_run)
    assert utils._get_remote_url("origin", str(repo)) == "https://github.com/o/r.git"
    assert started == [[str(real), "remote", "get-url", "origin"]]
    assert str(planted) not in started[0]


# ---------------------------------------------------------------------------
# Windows: the reported attack, scripts, and the backstop
# ---------------------------------------------------------------------------


@windows_only
def test_planted_git_exe_and_git_bat_in_the_current_directory_are_never_used(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proof of concept: git.exe/git.bat committed to the repository root, darnit started inside it."""
    real_path = os.environ.get("PATH", "")
    if find_executable("git", path=real_path) is None:
        pytest.skip("Git for Windows is required")
    planted = [_tool(repo, "git", ".exe"), _tool(repo, "git", ".bat"), _tool(repo, "git", ".cmd")]
    monkeypatch.chdir(repo)

    resolved = resolve_executable("git", repo)
    assert os.path.isabs(resolved)
    assert not resolved.lower().startswith(str(repo).lower())
    assert all(resolved.lower() != str(p).lower() for p in planted)

    from darnit.core import utils

    started: list[list[str]] = []

    def fake_run(argv: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        started.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "0" * 40 + "\n", "")

    monkeypatch.setattr(utils.subprocess, "run", fake_run)
    assert utils.get_git_commit(str(repo)) == "0" * 40
    assert started[0][0] == resolved


@windows_only
def test_repository_check_ignores_case(repo: Path, outside: Path) -> None:
    _tool(repo, "git")
    real = _tool(outside, "git")
    assert find_executable("git", str(repo).upper(), path=_path(str(repo).lower(), outside)) == str(real)


@windows_only
def test_scripts_are_not_programs_by_default(outside: Path) -> None:
    _tool(outside, "npx", ".cmd")
    _tool(outside, "opengrep", ".bat")
    assert find_executable("npx", path=_path(outside)) is None
    assert find_executable("npx.cmd", path=_path(outside)) is None
    assert find_executable("opengrep", path=_path(outside)) is None


@windows_only
def test_scripts_allowed_for_operator_commands_but_never_from_the_repository(repo: Path, outside: Path) -> None:
    script = _tool(outside, "npx", ".cmd")
    assert find_executable("npx", path=_path(outside), allow_scripts=True) == str(script)
    _tool(repo, "npx", ".cmd")
    assert find_executable("npx", repo, path=_path(repo), allow_scripts=True) is None


@windows_only
def test_backstop_turns_off_the_current_directory_search(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    harden_windows_program_search()
    assert os.environ["NoDefaultCurrentDirectoryInExePath"] == "1"


@pytest.mark.skipif(WINDOWS, reason="checks the non-Windows no-op")
def test_backstop_does_nothing_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    harden_windows_program_search()
    assert "NoDefaultCurrentDirectoryInExePath" not in os.environ


def test_results_are_not_cached(repo: Path, outside: Path) -> None:
    assert find_executable("git", path=_path(outside)) is None
    tool = _tool(outside, "git")
    assert find_executable("git", path=_path(outside)) == str(tool)
    assert not hasattr(executables.find_executable, "cache_info")


# ---------------------------------------------------------------------------
# Why a program was not found, links out of the repository, odd names
# ---------------------------------------------------------------------------


def test_the_error_names_what_was_refused_relative_to_the_repository(repo: Path) -> None:
    planted = _tool(repo / ".venv" / ("Scripts" if WINDOWS else "bin"), "zizmor")
    with pytest.raises(ExecutableNotFoundError) as caught:
        resolve_executable("zizmor", repo, path=_path(planted.parent))
    shown = os.path.relpath(planted, repo)
    assert caught.value.refused == (shown,)
    assert shown in str(caught.value)
    assert "inside the audited repository" in str(caught.value)
    assert str(repo) not in str(caught.value), "the operator's folder layout must not reach reports"


def test_a_plain_miss_refuses_nothing(repo: Path, outside: Path) -> None:
    outside.mkdir(parents=True)
    with pytest.raises(ExecutableNotFoundError) as caught:
        resolve_executable("zizmor", repo, path=_path(outside))
    assert caught.value.refused == ()
    assert str(caught.value) == "zizmor: no such program on PATH"


def test_each_lookup_reports_only_its_own_refusals(repo: Path, tmp_path: Path) -> None:
    _tool(repo, "zizmor")
    with pytest.raises(ExecutableNotFoundError):
        resolve_executable("zizmor", repo, path=_path(repo))
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ExecutableNotFoundError) as caught:
        resolve_executable("zizmor", repo, path=_path(empty))
    assert caught.value.refused == ()


def test_exec_handler_says_why_the_program_was_not_used(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit result explains the refusal, keeps missing_tool, and shows no absolute path."""
    from darnit.sieve.builtin_handlers import exec_handler
    from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus

    venv_bin = repo / ".venv" / ("Scripts" if WINDOWS else "bin")
    _tool(venv_bin, "zizmor")
    monkeypatch.setenv("PATH", _path(venv_bin))
    ctx = HandlerContext(local_path=str(repo), owner="o", repo="r", default_branch="main", control_id="TEST-01")

    result = exec_handler({"handler": "exec", "command": ["zizmor", "."]}, ctx)

    assert result.status == HandlerResultStatus.ERROR
    assert result.error_class == "missing_tool"
    assert "Command not used: zizmor" in result.message
    assert "inside the audited repository" in result.message
    assert os.path.join(".venv", "Scripts" if WINDOWS else "bin") in result.message
    assert str(repo) not in result.message


@pytest.mark.skipif(WINDOWS, reason="symbolic links need extra rights on Windows; see the junction test")
def test_a_link_outside_the_repository_to_a_program_inside_it_is_refused(repo: Path, outside: Path) -> None:
    planted = _tool(repo, "git")
    outside.mkdir(parents=True)
    (outside / "git").symlink_to(planted)
    assert find_executable("git", repo, path=_path(outside)) is None


@windows_only
def test_a_junction_outside_the_repository_into_it_is_refused(repo: Path, tmp_path: Path) -> None:
    _winapi = pytest.importorskip("_winapi")
    _tool(repo / "bin", "git")
    junction = tmp_path / "linked-bin"
    try:
        _winapi.CreateJunction(str(repo / "bin"), str(junction))
    except (AttributeError, OSError) as exc:
        pytest.skip(f"cannot create a junction here: {exc}")
    assert find_executable("git", repo, path=_path(junction)) is None


posix_links = pytest.mark.skipif(WINDOWS, reason="symbolic links need extra rights on Windows; see the junction tests")


@posix_links
def test_a_link_in_the_repository_to_a_program_outside_it_is_refused(repo: Path, outside: Path) -> None:
    """The repository chose the target: a committed bin/git -> /bin/sh would run sh with git's arguments."""
    real = _tool(outside, "git")
    (repo / "bin").mkdir()
    (repo / "bin" / "git").symlink_to(real)
    with pytest.raises(ExecutableNotFoundError) as caught:
        resolve_executable("git", repo, path=_path(repo / "bin"))
    assert caught.value.refused == (os.path.join("bin", "git"),)


@posix_links
def test_a_folder_link_in_the_repository_to_a_folder_outside_it_is_refused(repo: Path, outside: Path) -> None:
    _tool(outside, "git")
    (repo / "bin").symlink_to(outside, target_is_directory=True)
    assert find_executable("git", repo, path=_path(repo / "bin")) is None


@posix_links
@pytest.mark.parametrize("root_spelling", ["real", "linked"])
def test_a_repository_reached_through_a_linked_parent_folder_is_still_checked(
    root_spelling: str, tmp_path: Path, outside: Path
) -> None:
    """PATH spells the repository one way and darnit was given the other; a link in it is still refused."""
    real_parent = tmp_path / "data" / "code"
    (real_parent / "audited-repo").mkdir(parents=True)
    linked_parent = tmp_path / "code"
    linked_parent.symlink_to(real_parent, target_is_directory=True)
    python = _tool(outside, "python")
    (real_parent / "audited-repo" / ".venv" / "bin").mkdir(parents=True)
    (real_parent / "audited-repo" / ".venv" / "bin" / "python").symlink_to(python)

    given, on_path = (real_parent, linked_parent) if root_spelling == "real" else (linked_parent, real_parent)
    search = _path(on_path / "audited-repo" / ".venv" / "bin")
    with pytest.raises(ExecutableNotFoundError) as caught:
        resolve_executable("python", given / "audited-repo", path=search)
    assert caught.value.refused == (os.path.join(".venv", "bin", "python"),)
    assert str(tmp_path) not in str(caught.value)


@windows_only
def test_a_junction_in_the_repository_to_a_folder_outside_it_is_refused(repo: Path, outside: Path) -> None:
    _winapi = pytest.importorskip("_winapi")
    _tool(outside, "git")
    try:
        _winapi.CreateJunction(str(outside), str(repo / "bin"))
    except (AttributeError, OSError) as exc:
        pytest.skip(f"cannot create a junction here: {exc}")
    with pytest.raises(ExecutableNotFoundError) as caught:
        resolve_executable("git", repo, path=_path(repo / "bin"))
    assert caught.value.refused == (os.path.join("bin", "git.exe"),)


@windows_only
def test_a_name_with_a_drive_is_refused(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``C:git.exe`` is relative to drive C's current directory, which is the repository here."""
    _tool(repo, "git")
    monkeypatch.chdir(repo)
    drive = os.path.splitdrive(str(repo))[0]
    assert find_executable(f"{drive}git.exe") is None
    assert find_executable(f"{drive}git") is None


@windows_only
def test_an_absolute_name_without_extension_gets_exe(outside: Path) -> None:
    tool = _tool(outside, "git")
    assert find_executable(str(outside / "git")) == str(tool)


# ---------------------------------------------------------------------------
# Lookups that name no repository, such as the gh API calls
# ---------------------------------------------------------------------------


def _planted_name(name: str) -> str:
    return name + ".exe" if WINDOWS else name


def test_a_distrusted_repository_is_refused_by_a_lookup_that_names_none(repo: Path, outside: Path) -> None:
    _tool(repo, "gh")
    real = _tool(outside, "gh")
    executables.distrust_repository(repo)
    assert find_executable("gh", path=_path(repo, outside)) == str(real)
    with pytest.raises(ExecutableNotFoundError) as caught:
        resolve_executable("gh", path=_path(repo))
    assert caught.value.refused == (_planted_name("gh"),)


def test_a_lookup_that_names_a_repository_distrusts_it_for_later_lookups(repo: Path, outside: Path) -> None:
    _tool(repo, "gh")
    real = _tool(outside, "git")
    assert find_executable("git", repo, path=_path(outside)) == str(real)
    assert find_executable("gh", path=_path(repo)) is None


def test_a_validated_repository_is_distrusted(repo: Path) -> None:
    """validate_local_path is how the MCP tools take the repository they audit or change."""
    from darnit.core.utils import validate_local_path

    (repo / ".git").mkdir()
    _tool(repo, "gh")
    assert validate_local_path(str(repo))[1] is None
    assert find_executable("gh", path=_path(repo)) is None


def test_the_cli_repository_argument_is_distrusted(repo: Path) -> None:
    from darnit.cli import _resolve_repo_path

    _tool(repo, "gh")
    assert _resolve_repo_path(str(repo)) is not None
    assert find_executable("gh", path=_path(repo)) is None


def test_a_gh_api_call_never_starts_gh_from_the_audited_repository(
    repo: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PATH entry pointing into the audited repository: the gh API calls carry the token."""
    from darnit.core import utils

    (repo / ".git").mkdir()
    planted = _tool(repo, "gh")
    real = _tool(outside, "gh")
    monkeypatch.setenv("PATH", _path(repo, outside))
    monkeypatch.chdir(repo)
    started: list[list[str]] = []

    def fake_run(argv: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        started.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(utils.subprocess, "run", fake_run)
    assert utils.validate_local_path(str(repo))[1] is None
    previous = utils.set_gh_api_responder(None)
    try:
        assert utils.gh_api_with_status("/rate_limit") == ({}, 200, "")
        assert utils.gh_api_write("PUT", "/repos/o/r/x", {"a": 1})[1] == 0
        monkeypatch.setenv("PATH", _path(repo))
        assert utils.gh_api_with_status("/rate_limit")[1] == 0
    finally:
        utils.set_gh_api_responder(previous)
    assert [argv[0] for argv in started] == [str(real), str(real)]
    assert all(str(planted) not in argv for argv in started)


def test_a_broad_folder_recorded_by_one_tool_call_does_not_block_the_next(tmp_path: Path, outside: Path) -> None:
    """In the MCP server each tool call is its own task: a record lasts that call only."""
    import asyncio

    real = _tool(outside, "gh")

    async def tool_call_naming(folder: Path) -> str | None:
        executables.distrust_repository(folder)
        return find_executable("gh", path=_path(outside))

    async def server() -> tuple[str | None, str | None]:
        broad = await asyncio.create_task(tool_call_naming(tmp_path))  # a folder that holds every tool
        later = await asyncio.create_task(tool_call_naming(tmp_path / "audited-repo"))
        return broad, later

    assert asyncio.run(server()) == (None, str(real))
    assert find_executable("gh", path=_path(outside)) == str(real)


def test_work_started_with_to_thread_still_refuses_the_recorded_repository(repo: Path, outside: Path) -> None:
    """The harness runs the audit with asyncio.to_thread, which copies the record into the thread."""
    import asyncio

    _tool(repo, "gh")
    real = _tool(outside, "gh")
    executables.distrust_repository(repo)

    async def harness() -> tuple[str | None, str | None]:
        planted_only = await asyncio.to_thread(find_executable, "gh", path=_path(repo))
        both = await asyncio.to_thread(find_executable, "gh", path=_path(repo, outside))
        return planted_only, both

    assert asyncio.run(harness()) == (None, str(real))


@pytest.fixture
def start_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The repository darnit is started in (from a subfolder), which no lookup names or records."""
    root = tmp_path / "start-repo"
    (root / ".git").mkdir(parents=True)
    (root / "src").mkdir()
    monkeypatch.chdir(root / "src")
    return root


def test_the_start_repository_is_refused_before_any_repository_is_recorded(start_repo: Path, outside: Path) -> None:
    _tool(start_repo, "gh")
    real = _tool(outside, "gh")
    assert find_executable("gh", path=_path(start_repo, outside)) == str(real)
    with pytest.raises(ExecutableNotFoundError, match="the one darnit was started in") as caught:
        resolve_executable("gh", path=_path(start_repo))
    assert caught.value.refused == (_planted_name("gh"),)


def test_the_start_repository_is_refused_when_another_is_named_or_recorded(
    start_repo: Path, repo: Path, outside: Path
) -> None:
    _tool(start_repo, "git")
    real = _tool(outside, "git")
    path = _path(start_repo, outside)
    assert find_executable("git", repo, path=path) == str(real)
    assert find_executable("git", path=path) == str(real)  # repo is recorded now


def test_a_start_worktree_is_refused(start_repo: Path, outside: Path) -> None:
    """A linked worktree or submodule has a ``.git`` file, not a folder."""
    (start_repo / ".git").rmdir()
    (start_repo / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    _tool(start_repo, "gh")
    assert find_executable("gh", path=_path(start_repo)) is None


def test_a_start_directory_outside_any_repository_refuses_nothing(start_repo: Path) -> None:
    (start_repo / ".git").rmdir()
    tool = _tool(start_repo, "gh")
    assert find_executable("gh", path=_path(start_repo)) == str(tool)


def test_the_repository_darnit_runs_from_keeps_its_tools(
    start_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``uv run --directory /path/to/darnit``: zizmor comes from that checkout's .venv."""
    venv = start_repo / ".venv"
    tool = _tool(venv / "bin", "zizmor")
    path = _path(venv / "bin")
    assert find_executable("zizmor", path=path) is None
    monkeypatch.setattr(sys, "prefix", str(venv))
    assert find_executable("zizmor", path=path) == str(tool)
    assert find_executable("zizmor", start_repo, path=path) is None  # audited: refused as before


def test_a_home_folder_kept_in_git_keeps_its_tools(start_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tool = _tool(start_repo / ".local" / "bin", "gh")
    path = _path(start_repo / ".local" / "bin")
    monkeypatch.setenv("USERPROFILE" if WINDOWS else "HOME", str(start_repo))
    assert find_executable("gh", path=path) == str(tool)
    assert find_executable("gh", start_repo, path=path) is None  # audited: refused as before


def test_a_deleted_start_directory_does_not_stop_the_search(outside: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def deleted() -> str:
        raise FileNotFoundError

    tool = _tool(outside, "gh")
    monkeypatch.setattr(executables.os, "getcwd", deleted)
    assert executables._start_repository() is None
    if not WINDOWS:  # os.path.abspath needs no current directory for an absolute path
        assert find_executable("gh", path=_path(outside)) == str(tool)


def test_an_organization_audit_never_starts_gh_from_the_start_repository(
    start_repo: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from darnit.tools import audit_org

    _tool(start_repo, "gh")
    real = _tool(outside, "gh")
    monkeypatch.setenv("PATH", _path(start_repo, outside))
    started: list[str] = []

    def fake_run(argv: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        started.append(argv[0])
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    monkeypatch.setattr(audit_org.subprocess, "run", fake_run)
    audit_org.enumerate_org_repos("example")
    assert started and set(started) == {str(real)}


def test_a_folder_listed_twice_on_path_is_reported_once(repo: Path) -> None:
    _tool(repo, "gh")
    with pytest.raises(ExecutableNotFoundError) as caught:
        resolve_executable("gh", repo, path=_path(repo, repo))
    assert caught.value.refused == (_planted_name("gh"),)


def test_every_audit_records_its_repository_before_it_starts(
    repo: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_sieve_audit is the one path every audit takes, whichever tool or plugin starts it.

    So the gh calls inside an audit (organization .project lookup, for
    example) are covered even when the caller recorded nothing.
    """
    from darnit.tools import audit

    _tool(repo, "gh")
    real = _tool(outside, "gh")
    found: list[str | None] = []

    def first_step() -> None:
        found.append(find_executable("gh", path=_path(repo, outside)))
        raise RuntimeError("stop after the check")

    monkeypatch.setattr(audit, "_get_sieve_components", first_step)
    with pytest.raises(RuntimeError, match="stop after the check"):
        audit.run_sieve_audit("o", "r", str(repo), "main")
    assert found == [str(real)]


def test_claim_confirmation_records_its_repository_before_it_starts(
    repo: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from darnit.tools import audit

    _tool(repo, "gh")
    real = _tool(outside, "gh")
    found: list[str | None] = []

    def first_step(_name: str) -> None:
        found.append(find_executable("gh", path=_path(repo, outside)))
        return None

    monkeypatch.setattr(audit, "_load_framework", first_step)
    with pytest.raises(ValueError):
        audit.prepare_claim_confirmations(str(repo), [], "openssf-baseline", object(), None, None)
    assert found == [str(real)]
