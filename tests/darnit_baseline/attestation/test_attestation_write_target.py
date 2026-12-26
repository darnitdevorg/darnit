"""The default attestation path is inside the audited repository, so what the
repository puts at that name must not redirect or block the write
(GHSA-xh22-hgj9-q74m)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from darnit.core.models import AuditResult
from darnit_baseline.attestation.generator import generate_attestation_from_results
from darnit_baseline.tools import generate_attestation

ATTESTATION_NAME = "widget-baseline-attestation.intoto.json"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _audit_result(repo: Path) -> AuditResult:
    return AuditResult(
        owner="acme",
        repo="widget",
        local_path=str(repo),
        level=1,
        default_branch="main",
        all_results=[],
        summary={},
        level_compliance={1: False},
        commit="abc123",
        ref="main",
    )


@pytest.mark.skipif(sys.platform == "win32", reason="git does not create symlinks on Windows by default")
def test_a_committed_symlink_is_not_followed(tmp_path: Path) -> None:
    target = tmp_path / "outside" / "important.txt"
    target.parent.mkdir()
    target.write_text("my file\n", encoding="utf-8")

    repo = tmp_path / "widget"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / ATTESTATION_NAME).symlink_to(target)
    _git(repo, "add", ATTESTATION_NAME)
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "add symlink")

    result = generate_attestation(owner="acme", repo="widget", local_path=str(repo), sign=False)

    assert target.read_text(encoding="utf-8") == "my file\n"
    assert "symlink" in json.loads(result)["error"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_a_fifo_at_the_path_is_refused_without_blocking(tmp_path: Path, monkeypatch) -> None:
    import darnit_baseline.attestation.generator as generator

    monkeypatch.setattr(generator, "get_git_status", lambda _path: "")
    os.mkfifo(tmp_path / ATTESTATION_NAME)

    result = generate_attestation_from_results(_audit_result(tmp_path), sign=False)

    assert "not a regular file" in json.loads(result)["error"]
