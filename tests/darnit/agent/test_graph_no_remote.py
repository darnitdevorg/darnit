"""The audit node of `darnit run` on a checkout with no repository identity."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

from darnit.agent.graph import audit
from darnit.agent.state import AuditState

NO_IDENTITY = "Could not auto-detect owner/repo. Please provide owner and repo parameters."


def _git_repo(tmp_path: Path, remote: str | None = None) -> Path:
    repo = tmp_path / "sample"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    if remote:
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", remote], check=True)
    return repo


def test_audit_runs_when_checkout_has_no_remote(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    results = [{"id": "CTRL-01", "status": "PASS"}]

    with patch("darnit.agent.graph.run_checks", return_value=(results, {})) as mock_run:
        state = audit(AuditState(local_path=str(repo)))

    assert state.error is None
    assert state.audit_results == results
    assert state.owner == ""
    assert state.repo == "sample"
    _, kwargs = mock_run.call_args
    assert kwargs["owner"] == ""
    assert kwargs["repo"] == "sample"
    assert kwargs["local_path"] == str(repo.resolve())


def test_audit_keeps_detected_identity(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path, remote="https://github.com/example/project.git")

    with patch("darnit.agent.graph.run_checks", return_value=([], {})):
        state = audit(AuditState(local_path=str(repo)))

    assert state.error is None
    assert state.owner == "example"
    assert state.repo == "project"


def test_audit_still_reports_other_prepare_errors(tmp_path: Path) -> None:
    missing = tmp_path / "missing"

    with patch("darnit.agent.graph.run_checks") as mock_run:
        state = audit(AuditState(local_path=str(missing)))

    assert state.error is not None
    assert state.error != NO_IDENTITY
    assert state.audit_results == []
    mock_run.assert_not_called()
