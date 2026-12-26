from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from darnit_baseline import tools

DIRECTORY_ONLY_TOOLS = ("audit_openssf_baseline", "get_project_config")
GIT_TOOLS = (
    "generate_threat_model",
    "init_project_config",
    "get_pending_data",
    "create_security_policy",
    "enable_branch_protection",
    "generate_attestation",
)
ALL_TOOLS = DIRECTORY_ONLY_TOOLS + GIT_TOOLS


def _call_tool(tool_name: str, local_path: str) -> str:
    calls = {
        "audit_openssf_baseline": lambda: tools.audit_openssf_baseline(
            owner="owner", repo="repo", local_path=local_path, level=1, output_format="json"
        ),
        "get_project_config": lambda: tools.get_project_config(local_path=local_path),
        "generate_threat_model": lambda: tools.generate_threat_model(
            owner="owner", repo="repo", local_path=local_path, output_path="docs/threatmodel/SUMMARY.md"
        ),
        "init_project_config": lambda: tools.init_project_config(local_path=local_path),
        "get_pending_data": lambda: tools.get_pending_data(local_path=local_path),
        "create_security_policy": lambda: tools.create_security_policy(
            owner="owner", repo="repo", local_path=local_path
        ),
        "enable_branch_protection": lambda: tools.enable_branch_protection(
            owner="owner", repo="repo", local_path=local_path
        ),
        "generate_attestation": lambda: tools.generate_attestation(
            owner="owner", repo="repo", local_path=local_path, sign=False
        ),
    }
    return calls[tool_name]()


def _tree(path: Path) -> dict[str, bytes]:
    return {str(item.relative_to(path)): item.read_bytes() for item in path.rglob("*") if item.is_file()}


@pytest.fixture(autouse=True)
def isolate_platform_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("darnit.remediation.github.enable_branch_protection", lambda **_kwargs: "called")
    monkeypatch.setattr("darnit.tools.audit.run_sieve_audit", lambda **_kwargs: ([], {}))
    monkeypatch.setattr(
        "darnit_baseline.attestation.generate_attestation_from_results",
        lambda *_args, **_kwargs: "attestation",
    )


@pytest.mark.parametrize("tool_name", ALL_TOOLS)
def test_file_local_path_is_rejected_without_writes(tool_name: str, tmp_path: Path) -> None:
    file_path = tmp_path / "notes.txt"
    file_path.write_text("notes", encoding="utf-8")
    before = _tree(tmp_path)

    result = _call_tool(tool_name, str(file_path))

    assert "Path is not a directory:" in result
    assert str(file_path.resolve()) in result
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("tool_name", ALL_TOOLS)
def test_non_git_directory_matches_each_tool_requirement(tool_name: str, tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / "projects" / "x").mkdir(parents=True)
    (project / "notes.txt").write_text("notes", encoding="utf-8")
    (project / "projects" / "x" / "a.py").write_text("print('x')\n", encoding="utf-8")

    result = _call_tool(tool_name, str(project))

    if tool_name in GIT_TOOLS:
        assert "Path is not a git repository (no .git directory):" in result
        assert str(project.resolve()) in result
        assert not (project / "docs" / "threatmodel").exists()
        assert not (project / ".project").exists()
        assert not (project / "SECURITY.md").exists()
    else:
        assert "not a git repository" not in result
        if tool_name == "get_project_config":
            assert "No .project.yaml found." in result
        else:
            assert "results" in json.loads(result)


@pytest.mark.parametrize("tool_name", GIT_TOOLS)
def test_dot_in_non_git_working_directory_uses_validate_local_path_message(
    tool_name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    result = _call_tool(tool_name, ".")

    assert f"Path '{os.path.abspath('.')}' is not a git repository." in result
    assert "'.' resolves to the MCP server's directory" in result
