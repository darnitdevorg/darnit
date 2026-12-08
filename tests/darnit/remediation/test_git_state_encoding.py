"""Git output must preserve non-ASCII repository state."""

import subprocess
import sys
from pathlib import Path

from darnit.remediation import git_state
from darnit.remediation.git_state import current_branch


def test_current_branch_preserves_non_ascii_name(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "symbolic-ref", "HEAD", "refs/heads/日本語"], check=True)

    assert current_branch(tmp_path) == "日本語"


def test_git_output_preserves_non_utf8_bytes(tmp_path: Path, monkeypatch) -> None:
    run = subprocess.run

    def fake_git(_args, **kwargs):
        return run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'branch-\\xff')"], **kwargs)

    monkeypatch.setattr(git_state.subprocess, "run", fake_git)
    assert git_state.run_git(tmp_path, "branch").stdout.encode("utf-8", "surrogateescape") == b"branch-\xff"
