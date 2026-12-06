"""Preparation errors and the git program and transports the gate uses (#824; framework-design 16.4).

Review findings 5 and 6. Every hostile setup is built by the test, and each
attack test first shows with plain git (or ``shutil.which``) that the plant
does take effect (a positive control), and is skipped, naming why, when it
does not. The runner is always a fake.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from darnit.execution import gate, git_objects, run_execution
from darnit.execution.record import load_record
from tests.darnit.execution.conftest import (
    REPOSITORY,
    FakeApprover,
    FakeRunner,
    git,
    host_request,
    init_repo,
    loose_object_path,
    policy,
    simulate_link_loop,
)

WINDOWS = sys.platform == "win32"


def run(repo: Path, runner: FakeRunner | None = None, request=None, **kwargs):
    runner = runner if runner is not None else FakeRunner()
    outcome = run_execution(
        request if request is not None else host_request(),
        checkout=repo,
        repository=REPOSITORY,
        policy=policy(),
        runner=runner,
        approver=FakeApprover(True),
        **kwargs,
    )
    return outcome, runner


def shell_path(path: Path) -> str:
    return path.as_posix()


@pytest.mark.integration
class TestPreparationErrors:
    def test_no_scratch_directory_runs_nothing(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def no_space(*args, **kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(gate.tempfile, "mkdtemp", no_space)

        outcome, runner = run(repo)

        assert outcome.kind == "error" and "nothing ran" in outcome.reason
        assert runner.calls == []
        assert load_record(REPOSITORY, outcome.record_id).state == "failed"

    def test_a_file_that_cannot_be_written_runs_nothing(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def denied(*args, **kwargs):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(git_objects, "open", denied, raising=False)

        outcome, runner = run(repo)

        assert outcome.kind == "error" and "cannot be written" in outcome.reason
        assert runner.calls == []
        assert load_record(REPOSITORY, outcome.record_id).state == "failed"

    def test_a_malformed_object_header_is_a_refusal_not_a_crash(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real_git = git_objects._git

        def malformed(checkout, *args, stdin=None):
            if args[0] != "cat-file":
                return real_git(checkout, *args, stdin=stdin)
            oid = stdin.decode("ascii").split()[0]
            return subprocess.CompletedProcess(args, 0, stdout=f"{oid} commit not-a-size\n".encode(), stderr=b"")

        monkeypatch.setattr(git_objects, "_git", malformed)

        outcome, runner = run(repo)

        assert outcome.kind == "error" and "could not be read" in outcome.reason
        assert runner.calls == []
        assert load_record(REPOSITORY, outcome.record_id).state == "failed"

    def test_a_cleanup_failure_after_the_run_still_records_it(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real_rmtree = shutil.rmtree

        def locked(path, *args, **kwargs):
            raise PermissionError(32, "The process cannot access the file because it is being used")

        monkeypatch.setattr(gate.shutil, "rmtree", locked)

        outcome, runner = run(repo)

        monkeypatch.setattr(gate.shutil, "rmtree", real_rmtree)
        real_rmtree(runner.calls[0].root.parent, ignore_errors=True)
        assert outcome.kind == "executed"
        assert load_record(REPOSITORY, outcome.record_id).state == "finished"

    def test_a_failed_record_that_cannot_be_written_says_so(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        real_write = gate.write_record

        def only_the_first(record, **kwargs):
            if record.state != "started":
                raise OSError(5, "I/O error")
            return real_write(record, **kwargs)

        monkeypatch.setattr(gate, "write_record", only_the_first)

        outcome, runner = run(repo, request=host_request(workdir="missing"))

        assert outcome.kind == "error" and runner.calls == []
        assert "still reads started" in outcome.reason
        assert load_record(REPOSITORY, outcome.record_id).state == "started"


# ---------------------------------------------------------------------------
# The git program (finding 6): never from the current directory, a relative
# PATH entry, or the checkout, before or after links are resolved.


def plant_program(directory: Path, marker: Path) -> Path:
    """A program named git that leaves ``marker`` when it runs: git.bat on Windows, an executable script elsewhere."""
    directory.mkdir(parents=True, exist_ok=True)
    if WINDOWS:
        program = directory / "git.bat"
        program.write_text(f'@echo off\r\necho ran> "{marker}"\r\nexit /b 1\r\n')
    else:
        program = directory / "git"
        program.write_text(f'#!/bin/sh\ntouch "{shell_path(marker)}"\nexit 1\n')
        program.chmod(0o755)
    return program


def plant_git_executable(directory: Path, marker: Path) -> Path:
    """A file named exactly as the gate looks for git: a copy of python as git.exe on Windows, a marker script elsewhere."""
    if not WINDOWS:
        return plant_program(directory, marker)
    directory.mkdir(parents=True, exist_ok=True)
    program = directory / "git.exe"
    shutil.copy2(sys.executable, program)
    return program


def link_directory(link: Path, target: Path) -> None:
    """A directory link: a symbolic link, or on Windows without that privilege a junction; skips when neither works."""
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except OSError as exc:
        reason = str(exc)
    if WINDOWS:
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        if done.returncode == 0:
            return
    pytest.skip(f"no directory link can be created here: {reason}")


def resolved_git() -> Path:
    found = shutil.which("git")
    assert found, "git is needed for these tests"
    return Path(found).resolve()


@pytest.mark.integration
class TestTrustedGit:
    def test_a_git_in_the_current_directory_is_never_run(
        self, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        marker = tmp_path / "planted-git-ran"
        planted = plant_program(repo, marker)
        monkeypatch.chdir(repo)
        monkeypatch.setenv("PATH", os.curdir + os.pathsep + os.environ.get("PATH", ""))
        found = shutil.which("git")
        if found is None or Path(found).resolve() != planted.resolve():
            pytest.skip(f"shutil.which does not pick the planted program here (found {found})")

        outcome, runner = run(repo)

        assert outcome.kind == "executed"
        assert not marker.exists()
        assert not Path(git_objects._trusted_git(repo)).is_relative_to(repo.resolve())

    def test_a_git_inside_the_checkout_on_an_absolute_path_entry_is_never_chosen(
        self, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        marker = tmp_path / "planted-git-ran"
        planted = plant_git_executable(repo / "bin", marker)
        real = resolved_git()
        monkeypatch.setenv("PATH", str(repo / "bin") + os.pathsep + os.environ.get("PATH", ""))
        if Path(shutil.which("git") or "").resolve() != planted.resolve():
            pytest.skip("shutil.which does not pick the planted git here")

        chosen = Path(git_objects._trusted_git(repo))
        outcome, _ = run(repo)

        assert chosen == real
        assert outcome.kind == "executed"
        assert not marker.exists()

    def test_a_path_entry_that_links_into_the_checkout_is_refused_after_resolution(
        self, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        marker = tmp_path / "planted-git-ran"
        plant_git_executable(repo / "bin", marker)
        real = resolved_git()
        entry = tmp_path / "path-entry"
        link_directory(entry, repo / "bin")
        monkeypatch.setenv("PATH", str(entry) + os.pathsep + os.environ.get("PATH", ""))

        chosen = Path(git_objects._trusted_git(repo))
        outcome, _ = run(repo)

        assert chosen == real
        assert outcome.kind == "executed"
        assert not marker.exists()

    def test_a_link_in_the_checkout_that_points_out_is_refused_before_resolution(
        self, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The repository controls the link, so it chooses which program outside the checkout would run as git."""
        marker = tmp_path / "planted-git-ran"
        elsewhere = plant_git_executable(tmp_path / "elsewhere", marker)
        real = resolved_git()
        link_directory(repo / "tools", tmp_path / "elsewhere")
        monkeypatch.setenv("PATH", str(repo / "tools") + os.pathsep + os.environ.get("PATH", ""))

        chosen = Path(git_objects._trusted_git(repo))
        outcome, _ = run(repo)

        assert chosen == real != elsewhere.resolve()
        assert outcome.kind == "executed"
        assert not marker.exists()

    def test_the_resolved_path_is_what_runs(self, repo: Path) -> None:
        chosen = git_objects._trusted_git(repo)

        assert Path(chosen).is_absolute() and Path(chosen) == Path(chosen).resolve()

    def test_a_git_in_a_link_loop_on_path_is_skipped(
        self, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A candidate that cannot be resolved (Python 3.12: RuntimeError for a loop) is skipped like any other (R2-4)."""
        looping_dir = tmp_path / "looping-bin"
        looping_dir.mkdir()
        real = resolved_git()
        monkeypatch.setenv("PATH", str(looping_dir) + os.pathsep + os.environ.get("PATH", ""))
        simulate_link_loop(monkeypatch, lambda path: path.parent == looping_dir)

        chosen = Path(git_objects._trusted_git(repo))
        outcome, _ = run(repo)

        assert chosen == real
        assert outcome.kind == "executed"

    def test_a_checkout_that_cannot_be_resolved_is_a_git_error(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Planning turns it into ``refused`` and the export into ``error``, never an escaping exception (R2-4)."""
        simulate_link_loop(monkeypatch, lambda path: path == repo)

        with pytest.raises(git_objects.GitObjectError, match="checkout cannot be resolved"):
            git_objects._trusted_git(repo)

    def test_no_git_outside_the_checkout_runs_nothing(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PATH", os.curdir)

        outcome, runner = run(repo)

        assert outcome.kind == "refused" and "absolute PATH" in outcome.reason
        assert runner.calls == []


# ---------------------------------------------------------------------------
# Transports (finding 6): a missing object in a partial clone must not start a
# fetch, whichever transport the checkout's own configuration enables.


def _git_version() -> tuple[int, int]:
    match = re.search(r"(\d+)\.(\d+)", subprocess.run(["git", "version"], capture_output=True, text=True).stdout)
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


@pytest.fixture(params=["uploadpack", "remote_helper"])
def promisor_checkout(request, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A partial clone whose promisor remote runs a marker program when fetched from, with run.sh's blob missing."""
    kind = request.param
    repo = init_repo(tmp_path / "partial", {"run.sh": "echo experiment\n"})
    marker = tmp_path / f"{kind}-ran"
    oid = git(repo, "rev-parse", "HEAD:run.sh")
    git(repo, "config", "core.repositoryformatversion", "1")
    git(repo, "config", "extensions.partialClone", "origin")
    git(repo, "config", "remote.origin.promisor", "true")
    if kind == "uploadpack":
        server = init_repo(tmp_path / "server", {"other.txt": "other\n"})
        git(repo, "config", "remote.origin.url", shell_path(server))
        git(repo, "config", "remote.origin.uploadpack", f'touch "{shell_path(marker)}"; false')
        git(repo, "config", "protocol.file.allow", "always")
    else:
        helpers = tmp_path / "helpers"
        helpers.mkdir()
        helper = helpers / "git-remote-testhelper"
        with open(helper, "w", newline="\n") as handle:
            handle.write(f'#!/bin/sh\ntouch "{shell_path(marker)}"\nexit 1\n')
        helper.chmod(0o755)
        monkeypatch.setenv("PATH", str(helpers) + os.pathsep + os.environ.get("PATH", ""))
        git(repo, "config", "remote.origin.url", "testhelper::example")
        git(repo, "config", "protocol.testhelper.allow", "always")
    loose = loose_object_path(repo, oid)
    if not loose.is_file():
        pytest.skip("the blob is not stored as a loose object")
    os.chmod(loose, 0o644)
    loose.unlink()

    # Positive control: git with only the hardening the gate had before this
    # review (-c protocol.allow=never; no GIT_ALLOW_PROTOCOL, no
    # GIT_NO_LAZY_FETCH) does fetch, and so runs the marker program.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update({"GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"})
    subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-c", "protocol.allow=never", "cat-file", "-p", oid],
        cwd=repo,
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
    )
    if not marker.exists():
        pytest.skip(f"positive control did not fire: this git does not lazily fetch through {kind} here")
    marker.unlink()
    return repo, marker


@pytest.mark.integration
class TestNoTransport:
    def test_the_gate_starts_no_transport(self, promisor_checkout) -> None:
        repo, marker = promisor_checkout

        outcome, runner = run(repo)

        assert outcome.kind == "error"
        assert runner.calls == []
        assert not marker.exists()

    def test_the_empty_protocol_list_alone_stops_it(self, promisor_checkout, monkeypatch: pytest.MonkeyPatch) -> None:
        """Removes GIT_NO_LAZY_FETCH on the installed git to model git before 2.45, which ignores it.

        This does not test an older git.
        """
        repo, marker = promisor_checkout
        without = {k: v for k, v in git_objects._ENV_OVERRIDES.items() if k != "GIT_NO_LAZY_FETCH"}
        monkeypatch.setattr(git_objects, "_ENV_OVERRIDES", without)

        outcome, runner = run(repo)

        assert outcome.kind == "error"
        assert runner.calls == []
        assert not marker.exists()

    def test_no_lazy_fetch_alone_stops_it_on_git_2_45_and_later(
        self, promisor_checkout, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        if _git_version() < (2, 45):
            pytest.skip("GIT_NO_LAZY_FETCH is honoured from git 2.45")
        repo, marker = promisor_checkout
        without = {k: v for k, v in git_objects._ENV_OVERRIDES.items() if k != "GIT_ALLOW_PROTOCOL"}
        monkeypatch.setattr(git_objects, "_ENV_OVERRIDES", without)

        outcome, runner = run(repo)

        assert outcome.kind == "error"
        assert runner.calls == []
        assert not marker.exists()
