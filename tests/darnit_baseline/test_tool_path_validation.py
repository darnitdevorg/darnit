from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from darnit_baseline import tools

_TOOLS_REQUIRING_GIT = [
    tools.create_security_policy,
    tools.enable_branch_protection,
    tools.init_project_config,
    tools.get_pending_data,
    tools.generate_threat_model,
    tools.generate_attestation,
]
_TOOLS_REQUIRING_DIRECTORY = [
    tools.audit_openssf_baseline,
    tools.get_project_config,
]


@pytest.mark.parametrize("tool", [*_TOOLS_REQUIRING_GIT, *_TOOLS_REQUIRING_DIRECTORY])
def test_tools_reject_file_paths_before_work(tool, tmp_path: Path) -> None:
    file_path = tmp_path / "notes.txt"
    file_path.write_text("keep me\n", encoding="utf-8")
    before = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*"))

    result = tool(local_path=str(file_path))

    assert "Path is not a directory:" in result
    assert str(file_path.resolve()) in result
    assert sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*")) == before
    assert file_path.read_text(encoding="utf-8") == "keep me\n"


@pytest.mark.parametrize("tool", _TOOLS_REQUIRING_GIT)
def test_tools_reject_non_git_directories_before_work(tool, tmp_path: Path) -> None:
    non_repo = tmp_path / "project"
    non_repo.mkdir()
    (non_repo / "notes.txt").write_text("keep me\n", encoding="utf-8")
    before = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*"))

    result = tool(local_path=str(non_repo))

    assert "not a git repository" in result
    assert str(non_repo.resolve()) in result
    assert sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*")) == before


def test_directory_tools_still_accept_non_git_directories(tmp_path: Path, monkeypatch) -> None:
    from darnit.config.operator.loader import OperatorConfigError

    def stop_audit_at_config(_path: Path) -> None:
        raise OperatorConfigError("path validation passed")

    monkeypatch.setattr(
        "darnit.config.operator.loader.resolve_operator_config",
        stop_audit_at_config,
    )

    audit_result = tools.audit_openssf_baseline(local_path=str(tmp_path))
    config_result = tools.get_project_config(local_path=str(tmp_path))

    assert "path validation passed" in audit_result
    assert "No .project.yaml found" in config_result


def test_git_required_tools_accept_git_checkouts(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)

    resolved, error = tools._validate_tool_path(str(tmp_path))

    assert error is None
    assert resolved == tmp_path.resolve()
