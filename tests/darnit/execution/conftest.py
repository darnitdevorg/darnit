"""Test-owned fixtures for the execution gate (#824).

Nothing here runs an audited project's code: the gate is always given a
:class:`FakeRunner`, which records what it would have run and returns a
canned result. Repositories are built by the tests themselves, including the
hostile ones (planted git configuration, crafted trees, altered objects).
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from darnit.config.operator.schema import ExecutionSettings
from darnit.execution import ContainerTarget, ExecutionRequest, HostTarget, RunnerResult
from darnit.remediation.platform.policy import ResolvedPolicy

REPOSITORY = "github.com/example-org/example"
IMAGE = "registry.example/lab/experiment@sha256:" + "a" * 64
OPERATOR = "alice"


def git(repo: Path, *args: str, stdin: bytes | None = None) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "init.defaultBranch=main",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        input=stdin,
        capture_output=True,
        check=True,
    )
    return result.stdout.decode("utf-8").strip()


def init_repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q")
    for name, content in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_bytes(content.encode("utf-8"))
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")
    return path


def head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD")


def blob(repo: Path, content: bytes) -> str:
    return git(repo, "hash-object", "-w", "--stdin", stdin=content)


def commit_tree(repo: Path, entries: list[tuple[str, str, str]]) -> str:
    """A commit whose root tree has exactly ``entries`` (mode, name, oid), written without git's name checks.

    Entries are put in git's tree order (a directory sorts as ``name/``).
    """
    ordered = sorted(entries, key=lambda e: e[1].encode() + (b"/" if e[0] == "40000" else b""))
    raw = b"".join(f"{mode} {name}".encode() + b"\0" + bytes.fromhex(oid) for mode, name, oid in ordered)
    tree = git(repo, "hash-object", "-w", "-t", "tree", "--literally", "--stdin", stdin=raw)
    return git(repo, "commit-tree", tree, "-m", "crafted")


def loose_object_path(repo: Path, oid: str) -> Path:
    return repo / ".git" / "objects" / oid[:2] / oid[2:]


def git_blob_id(content: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return init_repo(
        tmp_path / "checkout",
        {"run.sh": "echo experiment\n", "src/app.py": "print('v1')\n", "README.md": "readme\n"},
    )


@dataclass
class FakeRunner:
    """Stands in for a host or container runner: records the call and what the exported files held."""

    kind: str = "host"
    exit_code: int | None = 0
    timed_out: bool = False
    stdout: bytes = b"result: 42\n"
    stderr: bytes = b""
    raises: Exception | None = None
    write_outputs: dict[str, bytes] = field(default_factory=dict)
    calls: list[SimpleNamespace] = field(default_factory=list)

    def run(self, plan, *, root, workdir, env, timeout_s, output_dir) -> Any:
        files = {
            p.relative_to(root).as_posix(): (None if p.is_symlink() else p.read_bytes())
            for p in sorted(root.rglob("*"))
            if p.is_file() or p.is_symlink()
        }
        self.calls.append(
            SimpleNamespace(
                plan=plan,
                root=root,
                workdir=workdir,
                env=dict(env),
                timeout_s=timeout_s,
                output_dir=output_dir,
                files=files,
                git_dir_present=(root / ".git").exists(),
            )
        )
        if self.raises is not None:
            raise self.raises
        for name, content in self.write_outputs.items():
            (output_dir / name).write_bytes(content)
        return RunnerResult(exit_code=self.exit_code, timed_out=self.timed_out, stdout=self.stdout, stderr=self.stderr)


class FakeApprover:
    """A terminal-channel approver with a scripted answer; ``only`` approves just those digests."""

    channel = "terminal"

    def __init__(self, answer: Any = True, only: set[str] | None = None, raises: Exception | None = None) -> None:
        self.answer = answer
        self.only = only
        self.raises = raises
        self.asked: list[tuple[Any, list[str]]] = []

    def approve_execution(self, plan, reasons) -> Any:
        self.asked.append((plan, list(reasons)))
        if self.raises is not None:
            raise self.raises
        if self.only is not None:
            return plan.digest in self.only
        return self.answer


def policy(host: str = "prompt", container: str = "prompt") -> ResolvedPolicy:
    return ResolvedPolicy(
        operator_config_digest="sha256:" + "0" * 64,
        operator=OPERATOR,
        execution=ExecutionSettings(host=host, container=container),
    )


def host_request(**overrides: Any) -> ExecutionRequest:
    values: dict[str, Any] = {"requested_by": "fake-plugin:rerun", "argv": ["sh", "run.sh"], "target": HostTarget()}
    values.update(overrides)
    return ExecutionRequest(**values)


def simulate_link_loop(monkeypatch: pytest.MonkeyPatch, loops: Callable[[Path], bool]) -> None:
    """Make ``Path.resolve`` fail for the paths ``loops`` selects, as Python 3.11 and 3.12 report a link loop.

    Those versions raise ``RuntimeError("Symlink loop from ...")``, strict or
    not, rather than an ``OSError`` (R2-4). Simulated so the test runs where no
    link can be created.
    """
    real = Path.resolve

    def resolve(self: Path, strict: bool = False) -> Path:
        if loops(self):
            raise RuntimeError(f"Symlink loop from {str(self)!r}")
        return real(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)


def make_link_loop(path: Path) -> None:
    """A real link loop at ``path`` (a link to itself, or two junctions on Windows); skips when none can be made."""
    try:
        path.symlink_to(path, target_is_directory=True)
    except OSError as exc:
        reason = str(exc)
        other = path.with_name(path.name + "-other")
        made = (
            all(
                subprocess.run(["cmd", "/c", "mklink", "/J", str(a), str(b)], capture_output=True).returncode == 0
                for a, b in ((other, path), (path, other))
            )
            if os.name == "nt"
            else False
        )
        if not made:
            pytest.skip(f"no link loop can be created here: {reason}")
    try:
        path.resolve(strict=True)
    except (RuntimeError, OSError):
        return
    pytest.skip("the link loop created here resolves, so it is not a loop")


def container_request(network: str = "none", **overrides: Any) -> ExecutionRequest:
    values: dict[str, Any] = {
        "requested_by": "fake-plugin:rerun",
        "argv": ["python", "src/app.py"],
        "target": ContainerTarget(image=IMAGE, network=network),
    }
    values.update(overrides)
    return ExecutionRequest(**values)
