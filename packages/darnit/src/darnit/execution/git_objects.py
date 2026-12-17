"""Read a commit's files from git objects without running code the audited repository controls (framework-design 16.4).

The checkout's ``.git/config`` belongs to whoever supplied the checkout. Git
runs programs it names from commands that refresh the index or convert file
content (``core.fsmonitor`` from ``git status``, filter drivers from checkout
or ``git archive``, a transport from a lazy fetch). The gate therefore never
runs those commands before an approved run. It runs only
``git rev-parse --verify`` and ``git cat-file --batch``, which read refs and
objects, with:

- ``-c core.fsmonitor=false``, which overrides the repository's configuration;
- ``GIT_ALLOW_PROTOCOL`` set to the empty list, so no transport can start:
  it overrides the repository's ``protocol.<name>.allow`` (which a ``-c
  protocol.allow=never`` default does not) and is checked before an external
  remote helper (``git-remote-<name>``) is started. With it go
  ``core.sshCommand``, ``remote.<name>.uploadpack``, and every helper.
  ``-c protocol.allow=never`` stays as a second layer;
- ``GIT_NO_LAZY_FETCH=1``, so a missing object in a partial clone is an
  error, not a fetch. Git honours it from 2.45. Older git is expected, from
  git's source, to start a child ``git fetch`` instead, which inherits the
  empty protocol list and stops at its transport check, so the object stays
  missing and the export is refused. Only git 2.49 was tested;
- ``GIT_NO_REPLACE_OBJECTS=1``, so ``refs/replace`` cannot substitute other
  content for a commit, tree, or file;
- every other inherited ``GIT_*`` variable removed, so the parent environment
  cannot point git at another repository or object store.

The git program itself is looked up only in absolute ``PATH`` entries, never
in the current directory (which Windows searches first by default) and never
inside the checkout, so the audited repository cannot supply its own git.

Every object read is checked against its id (the object format's hash of
``<type> <size>\\0<content>``), so the exported files are the commit's files
even when the object store itself was tampered with. Files are written by
this module, never by git, and a tree it cannot reproduce exactly
(submodules, links that leave the tree, names that are unsafe on this
platform, unknown modes) is refused rather than approximated.
"""

from __future__ import annotations

import errno
import hashlib
import os
import posixpath
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from darnit.remediation.working_tree import escaping_symlinks

_HARDENING = ("-c", "core.fsmonitor=false", "-c", "protocol.allow=never")
_ENV_OVERRIDES = {
    "GIT_ALLOW_PROTOCOL": "",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
}
_BATCH = 512
_FILE_MODES = {b"100644": False, b"100755": True}
_TREE_MODE = b"40000"
_LINK_MODE = b"120000"
_GITLINK_MODE = b"160000"


class GitObjectError(RuntimeError):
    """The commit's files cannot be read exactly and safely; nothing is exported."""


@dataclass(frozen=True)
class ExportSummary:
    commit: str
    tree: str
    files: int


def _resolve(path: Path, *, strict: bool) -> Path:
    """``path.resolve(strict=strict)``, with a link loop reported as ``OSError`` (ELOOP).

    Python 3.11 and 3.12 raise ``RuntimeError("Symlink loop from ...")`` for a
    loop, strict or not, where the callers expect the ``OSError`` of any other
    resolution failure. Only that error is converted.
    """
    try:
        return path.resolve(strict=strict)
    except RuntimeError as exc:
        if not str(exc).startswith("Symlink loop"):
            raise
        raise OSError(errno.ELOOP, str(exc), str(path)) from exc


def _git_env() -> dict[str, str]:
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    env.update(_ENV_OVERRIDES)
    return env


def _trusted_git(checkout: Path) -> str:
    """The resolved path of git from an absolute ``PATH`` entry, never from inside ``checkout``.

    ``shutil.which`` is not used: on Windows it searches the current
    directory first, which is the audited repository when darnit is started
    from inside it, and it follows relative ``PATH`` entries everywhere.
    A candidate is skipped when it lies inside the checkout either as written
    or once links are resolved (a link in a ``PATH`` directory that points
    into the checkout, or one inside the checkout that points out). The
    resolved path is what runs. Not covered: a change to the file system
    between this lookup and the start of git (the resolved file being
    replaced in its ``PATH`` directory), which needs write access to that
    directory outside the checkout.
    """
    name = "git.exe" if sys.platform == "win32" else "git"
    written_root = Path(os.path.abspath(checkout))
    try:
        resolved_root = _resolve(checkout, strict=False)
    except OSError as exc:
        raise GitObjectError(f"the checkout cannot be resolved: {exc}") from exc
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        candidate = Path(os.path.abspath(Path(entry) / name))
        try:
            resolved = _resolve(candidate, strict=True)
        except OSError:
            continue
        inside = any(
            path.is_relative_to(root) for path in (candidate, resolved) for root in (written_root, resolved_root)
        )
        if inside or not resolved.is_file() or not os.access(resolved, os.X_OK):
            continue
        return str(resolved)
    raise GitObjectError("git was not found in an absolute PATH entry outside the checkout")


def _git(checkout: Path, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    git = _trusted_git(checkout)
    try:
        return subprocess.run(
            [git, *_HARDENING, "--no-optional-locks", *args],
            cwd=checkout,
            input=stdin,
            capture_output=True,
            env=_git_env(),
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitObjectError(f"git could not be run: {exc}") from exc


def _algorithm(oid: str) -> str:
    if len(oid) == 40:
        return "sha1"
    if len(oid) == 64:
        return "sha256"
    raise GitObjectError(f"not an object id: {oid!r}")


def resolve_commit(checkout: str | Path, commit: str | None = None) -> str:
    """The full id of ``commit`` (or of ``HEAD`` when None) in ``checkout``; GitObjectError when there is none."""
    checkout = Path(checkout)
    if not checkout.is_dir():
        raise GitObjectError(f"not a directory: {checkout}")
    rev = commit if commit is not None else "HEAD"
    result = _git(checkout, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}")
    oid = result.stdout.decode("ascii", "replace").strip()
    if result.returncode != 0 or not oid:
        raise GitObjectError(f"no commit {rev} in {checkout}")
    _algorithm(oid)
    if commit is not None and oid != commit:
        raise GitObjectError(f"{commit} does not name a commit by its full id")
    return oid


def _read_objects(checkout: Path, oids: Sequence[str], expected_type: bytes) -> dict[str, bytes]:
    """Each object's content, checked against its id and type."""
    found: dict[str, bytes] = {}
    for start in range(0, len(oids), _BATCH):
        chunk = list(dict.fromkeys(oids[start : start + _BATCH]))
        result = _git(checkout, "cat-file", "--batch", stdin=("\n".join(chunk) + "\n").encode("ascii"))
        if result.returncode != 0:
            raise GitObjectError(f"git cat-file failed: {result.stderr.decode('utf-8', 'replace').strip()}")
        out, pos = result.stdout, 0
        for oid in chunk:
            end = out.find(b"\n", pos)
            if end < 0:
                raise GitObjectError(f"object {oid} could not be read")
            header = out[pos:end].split(b" ")
            if len(header) != 3 or header[0].decode("ascii", "replace") != oid or not header[2].isdigit():
                raise GitObjectError(f"object {oid} is missing or could not be read")
            kind, size = header[1], int(header[2])
            content = out[end + 1 : end + 1 + size]
            pos = end + 1 + size + 1
            if kind != expected_type or len(content) != size:
                raise GitObjectError(
                    f"object {oid} is a {kind.decode('ascii', 'replace')}, not a {expected_type.decode()}"
                )
            actual = hashlib.new(_algorithm(oid), kind + b" " + str(size).encode("ascii") + b"\0" + content).hexdigest()
            if actual != oid:
                raise GitObjectError(f"object {oid} does not match its id: the object store was altered")
            found[oid] = content
    return found


def _tree_of(commit_content: bytes, commit: str) -> str:
    first = commit_content.split(b"\n", 1)[0]
    if not first.startswith(b"tree "):
        raise GitObjectError(f"commit {commit} names no tree")
    return first[5:].decode("ascii", "replace")


def _unsafe_name(name: str) -> bool:
    if name in ("", ".", "..") or "/" in name or "\\" in name:
        return True
    folded = name.rstrip(". ").lower()
    if folded == ".git" or folded.startswith("git~"):
        return True
    return sys.platform == "win32" and (":" in name or name != name.rstrip(". "))


def _entries(tree: bytes, oid_len: int, where: str) -> Iterable[tuple[bytes, str, str]]:
    pos = 0
    while pos < len(tree):
        space = tree.find(b" ", pos)
        nul = tree.find(b"\0", space)
        if space < 0 or nul < 0 or nul + 1 + oid_len > len(tree):
            raise GitObjectError(f"tree {where or '.'} is malformed")
        mode, raw_name = tree[pos:space], tree[space + 1 : nul]
        oid = tree[nul + 1 : nul + 1 + oid_len].hex()
        pos = nul + 1 + oid_len
        try:
            name = raw_name.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GitObjectError(f"a name in tree {where or '.'} is not UTF-8") from exc
        if _unsafe_name(name):
            raise GitObjectError(f"unsafe file name {name!r} in tree {where or '.'}")
        yield mode, name, oid


def _link_stays_inside(path: str, target: str) -> bool:
    """Whether a link at ``path`` with ``target`` stays in the tree, judged by the strictest supported platform.

    A target that is absolute, names a drive or stream (``:``), contains a
    backslash or NUL, or leaves the tree is refused on every platform, so a
    commit's links export the same way everywhere. (A ``:`` in a file *name*
    is refused only on Windows: POSIX reproduces such a name exactly.)
    """
    if not target or target.startswith("/") or "\\" in target or "\x00" in target or ":" in target:
        return False
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
    return resolved != ".." and not resolved.startswith("../") and not resolved.startswith("/")


def export_commit(checkout: str | Path, commit: str, destination: str | Path) -> ExportSummary:
    """Write ``commit``'s files into the empty directory ``destination``, from verified objects only.

    Nothing from the working tree, the index, or ``.git`` is copied. Raises
    GitObjectError, leaving ``destination`` to the caller to discard, when
    the commit cannot be reproduced exactly and safely.
    """
    checkout, destination = Path(checkout), Path(destination)
    try:
        if not destination.is_dir() or any(destination.iterdir()):
            raise GitObjectError(f"export destination must be an empty directory: {destination}")
    except OSError as exc:
        raise GitObjectError(f"export destination cannot be read: {exc}") from exc
    oid_len = len(commit) // 2
    commit_content = _read_objects(checkout, [commit], b"commit")[commit]
    tree = _tree_of(commit_content, commit)

    files: list[tuple[str, str, bool]] = []
    links: list[tuple[str, str]] = []
    level = [(tree, "")]
    while level:
        contents = _read_objects(checkout, [oid for oid, _ in level], b"tree")
        following = []
        for oid, where in level:
            for mode, name, entry in _entries(contents[oid], oid_len, where):
                path = f"{where}/{name}" if where else name
                if mode == _TREE_MODE:
                    try:
                        (destination / path).mkdir()
                    except OSError as exc:
                        raise GitObjectError(f"directory {path} cannot be created here: {exc}") from exc
                    following.append((entry, path))
                elif mode in _FILE_MODES:
                    files.append((path, entry, _FILE_MODES[mode]))
                elif mode == _LINK_MODE:
                    links.append((path, entry))
                elif mode == _GITLINK_MODE:
                    raise GitObjectError(f"submodule {path} cannot be exported")
                else:
                    raise GitObjectError(f"{path} has an unsupported mode {mode.decode('ascii', 'replace')}")
        level = following

    blobs = _read_objects(checkout, [oid for _, oid, _ in files] + [oid for _, oid in links], b"blob")
    for path, oid, executable in files:
        target = destination / path
        try:
            with open(target, "xb") as handle:
                handle.write(blobs[oid])
            if executable and os.name != "nt":
                target.chmod(0o755)
        except FileExistsError as exc:
            raise GitObjectError(f"{path} collides with another file on this file system") from exc
        except OSError as exc:
            raise GitObjectError(f"{path} cannot be written here: {exc}") from exc
    for path, oid in links:
        try:
            link_target = blobs[oid].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GitObjectError(f"symbolic link {path} has a target that is not UTF-8") from exc
        if not _link_stays_inside(path, link_target):
            raise GitObjectError(f"symbolic link {path} points outside the commit's files")
        try:
            os.symlink(link_target, destination / path)
        except OSError as exc:
            raise GitObjectError(f"symbolic link {path} cannot be created here: {exc}") from exc
    if links and (escaping := escaping_symlinks(destination, [path for path, _ in links])):
        raise GitObjectError(f"symbolic links {escaping} resolve outside the commit's files")
    return ExportSummary(commit=commit, tree=tree, files=len(files) + len(links))


__all__ = ["ExportSummary", "GitObjectError", "export_commit", "resolve_commit"]
