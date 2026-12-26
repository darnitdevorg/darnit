# SPDX-License-Identifier: Apache-2.0
"""Find the programs darnit starts, never in the audited repository.

Given a bare name such as ``git``, Windows looks in the current directory
before ``PATH``. darnit usually runs with the audited repository as its
current directory, so a ``git.exe`` committed to that repository would run
in place of Git, with darnit's environment and tokens. ``shutil.which``
does the same on Windows (on Python 3.11 even when ``path=`` is given).

Every program darnit starts goes through :func:`find_executable` (or
:func:`resolve_executable` / :func:`program_argv`), which:

* searches only absolute ``PATH`` entries (never ``""``, ``"."`` or a
  relative entry, which would resolve against the current directory);
* refuses a candidate that is inside the audited repository, and keeps
  searching. The audited repository is the one the caller passes, and
  every repository recorded in this run (see :func:`distrust_repository`),
  so a lookup that names no repository, such as a ``gh`` API call, is
  still covered. The repository darnit was started in is treated the same
  (see :func:`_start_repository`), so a lookup made before any repository
  is recorded is covered too. It is checked three ways, against the repository as
  given and as its real path: as found, with its folder's links resolved,
  and fully resolved. So a link in the repository pointing out, a link
  outside pointing in, and a repository reached through a linked parent
  folder are all refused;
* on Windows accepts only ``.exe`` unless the caller allows scripts:
  ``.bat``/``.cmd`` run through ``cmd.exe``, which misparses some
  arguments, and darnit substitutes repository-derived values into them;
* returns an absolute path, so the operating system does no search of its
  own when the program starts.

Results are not cached: ``PATH`` can change between calls.
"""

from __future__ import annotations

import contextvars
import errno
import os
import sys
from collections.abc import Sequence

from darnit.core.logging import get_logger

logger = get_logger("core.executables")

__all__ = [
    "ExecutableNotFoundError",
    "find_executable",
    "distrust_repository",
    "harden_windows_program_search",
    "program_argv",
    "resolve_executable",
]

_WINDOWS_PROGRAM_EXTENSIONS = (".exe",)
_WINDOWS_SCRIPT_EXTENSIONS = (".exe", ".com", ".bat", ".cmd")


class ExecutableNotFoundError(FileNotFoundError):
    """No usable program by that name outside the audited repository.

    A :class:`FileNotFoundError`, which is what ``subprocess`` raises for a
    missing program, so existing ``except FileNotFoundError`` handling keeps
    working. ``refused`` lists the matches that were found but not used
    because they are inside the audited repository, relative to it, so the
    message can say why without naming the operator's folders.
    """

    def __init__(self, program: str, refused: Sequence[str] = ()) -> None:
        self.program = program
        self.refused = tuple(refused)
        if self.refused:
            message = (
                f"{program} was found only inside the audited repository or the one darnit was started in, "
                f"which is not trusted "
                f"({', '.join(self.refused)}); install {program} outside the repository"
            )
        else:
            message = f"{program}: no such program on PATH"
        super().__init__(errno.ENOENT, message, program)

    def __str__(self) -> str:
        return str(self.strerror)


def _is_within(path: str, root: str) -> bool:
    """Whether ``path`` is ``root`` or below it (both absolute, case-normalised paths)."""
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives on Windows
        return False


def _candidate_names(name: str, extensions: Sequence[str]) -> list[str]:
    """``name`` as Windows would try it: with each allowed extension unless it already has one."""
    if sys.platform != "win32":
        return [name]
    if os.path.splitext(name)[1].lower() in extensions:
        return [name]
    return [name + ext for ext in extensions]


def _usable(path: str, windows_extensions: Sequence[str]) -> bool:
    if not os.path.isfile(path):
        return False
    if sys.platform == "win32":
        return os.path.splitext(path)[1].lower() in windows_extensions
    return os.access(path, os.X_OK)


def _root_forms(repo_root: str | os.PathLike[str]) -> list[str]:
    """The repository as given and as its real path, both absolute."""
    forms = [os.path.abspath(repo_root), os.path.realpath(repo_root)]
    return forms if forms[0] != forms[1] else forms[:1]


# Per run, not per process: each MCP tool call has its own context, so one
# call's record never blocks the next. A tuple, so copied contexts never
# share one.
_distrusted: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "darnit_distrusted_repositories", default=()
)


def distrust_repository(repo_root: str | os.PathLike[str]) -> None:
    """Never start a program inside ``repo_root`` for the rest of this run.

    A run is the CLI process, or one MCP tool call. Called for every
    repository darnit is asked to audit or change, and by every lookup that
    names one, so a later lookup in the same run that names no repository
    (a ``gh`` API call, for example) still refuses a match inside it.
    """
    recorded = _distrusted.get()
    added = tuple(root for root in _root_forms(repo_root) if root not in recorded)
    if added:
        _distrusted.set(recorded + added)


def _start_repository() -> str | None:
    """The git repository containing the current directory, or ``None`` if there is none to refuse.

    darnit is often started from inside a checkout, and some lookups run
    before any repository is recorded (organization-level ``gh`` calls). It is
    found by looking for ``.git``, not by running ``git``, which would itself
    be such a lookup. Two repositories are not refused:

    * the one darnit itself runs from (``uv run --directory``): its code is
      already trusted, and its ``.venv`` holds the tools installed with it;
    * one that contains the user's home folder (a home folder kept in git):
      most programs a user installs are below it.
    """
    try:
        directory = os.getcwd()
    except OSError:  # the current directory was deleted
        return None
    while not os.path.lexists(os.path.join(directory, ".git")):
        parent = os.path.dirname(directory)
        if parent == directory:
            return None
        directory = parent
    root = os.path.normcase(os.path.realpath(directory))
    for own in (sys.prefix, __file__, os.path.expanduser("~")):
        if _is_within(os.path.normcase(os.path.realpath(own)), root):
            return None
    return directory


class _Search:
    """One lookup: the match, and what was refused on the way (never shared between lookups)."""

    def __init__(self, repo_root: str | os.PathLike[str] | None) -> None:
        if repo_root is not None:
            distrust_repository(repo_root)
        roots = _root_forms(repo_root) if repo_root is not None else []
        roots += [root for root in _distrusted.get() if root not in roots]
        start = _start_repository()
        if start is not None:
            roots += [root for root in _root_forms(start) if root not in roots]
        self.roots = roots
        self.refused: list[str] = []

    def _inside(self, candidate: str) -> str | None:
        """``candidate`` relative to the repository if it is inside it, else ``None``.

        Checked as found (a link in the repository pointing out is still in
        the repository, and the repository chose its target), with its folder
        resolved (the same, when the repository is reached through a linked
        parent folder), and fully resolved (a link outside pointing in).
        """
        forms = (
            os.path.abspath(candidate),
            os.path.join(os.path.realpath(os.path.dirname(candidate)), os.path.basename(candidate)),
            os.path.realpath(candidate),
        )
        for form in forms:
            for root in self.roots:
                if _is_within(os.path.normcase(form), os.path.normcase(root)):
                    return os.path.relpath(form, root)
        return None

    def accept(self, candidate: str) -> bool:
        """Whether ``candidate`` may be started: anything inside a repository in ``roots`` is refused."""
        shown = self._inside(candidate)
        if shown is None:
            return True
        if shown not in self.refused:  # PATH can list the same folder twice
            self.refused.append(shown)
        logger.warning(
            "Not using %s: it is inside the audited repository or the one darnit was started in, which is not trusted",
            shown,
        )
        return False


def _search(
    name: str,
    repo_root: str | os.PathLike[str] | None,
    path: str | None,
    allow_scripts: bool,
) -> tuple[str | None, list[str]]:
    extensions = _WINDOWS_SCRIPT_EXTENSIONS if allow_scripts else _WINDOWS_PROGRAM_EXTENSIONS
    search = _Search(repo_root)
    if not name:
        return None, []

    if os.path.isabs(name):
        for candidate in _candidate_names(name, extensions):
            if _usable(candidate, extensions) and search.accept(candidate):
                return candidate, search.refused
        return None, search.refused
    if os.path.splitdrive(name)[0] or any(sep in name for sep in (os.sep, os.altsep) if sep):
        # A relative path (or ``C:git.exe``, relative to drive C's current
        # directory) resolves against the current directory, which is
        # usually the audited repository.
        logger.warning("Refusing relative program path %r", name)
        return None, []

    entries = os.environ.get("PATH", os.defpath) if path is None else path
    for entry in entries.split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry):
            continue
        for candidate_name in _candidate_names(name, extensions):
            candidate = os.path.join(entry, candidate_name)
            if _usable(candidate, extensions) and search.accept(candidate):
                return candidate, search.refused
    return None, search.refused


def find_executable(
    name: str,
    repo_root: str | os.PathLike[str] | None = None,
    *,
    path: str | None = None,
    allow_scripts: bool = False,
) -> str | None:
    """Return an absolute path for program ``name``, or ``None``.

    ``repo_root`` is the audited repository: nothing inside it, or inside
    any repository passed to :func:`distrust_repository` or the one darnit
    was started in, is returned.
    ``path`` is the search path to use (default: ``PATH`` of this process);
    pass the ``PATH`` of the environment the program will run with when it
    differs. ``allow_scripts`` also accepts ``.com``/``.bat``/``.cmd`` on
    Windows; use it only for commands from operator configuration, never
    with repository-derived arguments.
    """
    return _search(name, repo_root, path, allow_scripts)[0]


def resolve_executable(
    name: str,
    repo_root: str | os.PathLike[str] | None = None,
    *,
    path: str | None = None,
    allow_scripts: bool = False,
) -> str:
    """Like :func:`find_executable`, but raise :class:`ExecutableNotFoundError` when nothing is found."""
    found, refused = _search(name, repo_root, path, allow_scripts)
    if found is None:
        raise ExecutableNotFoundError(name, refused)
    return found


def program_argv(
    argv: Sequence[str],
    repo_root: str | os.PathLike[str] | None = None,
    *,
    path: str | None = None,
    allow_scripts: bool = False,
) -> list[str]:
    """``argv`` with its program replaced by :func:`resolve_executable`'s absolute path."""
    if not argv:
        raise ExecutableNotFoundError("")
    program = resolve_executable(argv[0], repo_root, path=path, allow_scripts=allow_scripts)
    return [program, *argv[1:]]


def harden_windows_program_search() -> None:
    """Ask Windows not to search the current directory for programs.

    A backstop only: it covers a bare program name that bypassed the
    helpers above, but ``shutil.which`` on Python 3.11 ignores it, so the
    helpers remain the fix. No effect on other platforms.
    """
    if sys.platform == "win32":
        # Microsoft's documented spelling; Windows environment names ignore case.
        os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"  # noqa: SIM112
