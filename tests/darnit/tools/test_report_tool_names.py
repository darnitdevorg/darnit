"""Issue #932: the audit report names only tools the implementation said it has.

The markdown report used to name Baseline's remediation, git workflow, and
pending-data tools on every server, so a plugin built on ``builtin = "audit"``
told the agent to call tools its server does not have.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
from importlib.resources import files
from pathlib import Path
from unittest.mock import patch

import pytest

from darnit.config.context_schema import ContextDefinition, ContextPromptRequest, ContextType
from darnit.tools.audit import format_results_markdown

BASELINE_TOOLS = (
    "remediate_audit_findings",
    "enable_branch_protection",
    "create_security_policy",
    "create_remediation_branch",
    "commit_remediation_changes",
    "create_remediation_pr",
    "get_remediation_status",
    "get_pending_data",
)

# A tool call written in the report: `name(` in backticks, or name( starting a code line.
_CALL = re.compile(r"(?m)(?:`|^)([a-z_][a-z0-9_]*)\(")

_RESULTS = [
    {"id": "T-01", "status": "FAIL", "level": 1, "details": "missing"},
    {"id": "T-02", "status": "FAIL", "level": 1, "details": "missing"},
    {"id": "T-03", "status": "FAIL", "level": 1, "details": "missing"},
    {"id": "T-04", "status": "WARN", "level": 1, "details": "unverified"},
]
_SUMMARY = {"PASS": 0, "FAIL": 3, "WARN": 1, "N/A": 0, "ERROR": 0, "total": 4}

_PENDING = [
    ContextPromptRequest(
        key="maintainers",
        definition=ContextDefinition(type=ContextType.STRING, prompt="Who maintains?"),
        control_ids=["T-01"],
        priority=1,
    )
]


def _report(remediation_map: dict | None) -> str:
    with patch("darnit.config.context_storage.get_pending_context", return_value=_PENDING):
        return format_results_markdown(
            owner="octo",
            repo="hello",
            results=_RESULTS,
            summary=_SUMMARY,
            compliance={1: False},
            level=1,
            local_path="/repo",
            remediation_map=remediation_map,
        )


@pytest.mark.unit
class TestFormatter:
    def test_without_a_map_no_tool_is_named(self) -> None:
        md = _report(None)

        assert _CALL.findall(md) == []
        for name in BASELINE_TOOLS:
            assert name not in md
        assert "Do NOT run" not in md
        assert "Never run" not in md

    def test_without_a_map_the_generic_remediation_section_remains(self) -> None:
        """framework-agnostic-reporting.md: no map shows the generic section, without tool suggestions."""
        md = _report(None)
        section = md.split("## 🔧 Recommended Remediation", 1)[1].split("## Next Steps", 1)[0]

        assert "Each ❌ item above says what was checked" in section
        assert "Available MCP Tools" not in section
        assert "Git Workflow" not in section

    def test_without_a_map_next_steps_still_lists_every_step(self) -> None:
        md = _report(None)

        assert "Step 1: Confirm project context" in md
        assert "Step 2: Remediate failures" in md
        assert "Step 3: Review manual controls" in md

    def test_next_steps_name_the_maps_tools(self) -> None:
        md = _report({"bulk_tool": "fix_everything", "pending_data_tool": "ask_person"})

        assert 'ask_person(local_path="/repo")' in md
        assert 'fix_everything(local_path="/repo", dry_run=True)' in md

    def test_a_map_without_tool_names_names_none_in_next_steps(self) -> None:
        md = _report({"branch_name": "fix/x", "framework_name": "X"})
        next_steps = md.split("## Next Steps", 1)[1]

        assert _CALL.findall(next_steps) == []


_ACME_GIT = {
    "branch_tool": "acme_branch",
    "commit_tool": "acme_commit",
    "pr_tool": "acme_pr",
    "status_tool": "acme_status",
}
_ACME_MAP = {
    "groups": [{"name": "Docs", "tool": "acme_create_doc", "description": "Write the doc", "control_ids": {"T-01"}}],
    "bulk_tool": "acme_fix_all",
    "bulk_description": "Fix everything",
    "branch_name": "fix/acme",
    "framework_name": "Acme",
    "pending_data_tool": "acme_ask",
    "banner_tools": [{"tool": "acme_fix_all", "description": "Fix everything"}],
    "git_workflow": _ACME_GIT,
}
_ACME_TOOLS = {"acme_create_doc", "acme_fix_all", "acme_ask", *_ACME_GIT.values()}


@pytest.mark.unit
class TestMapToolNames:
    """Issue #1015: with a map, the report names only the map's tools."""

    def test_a_plugins_map_names_only_its_own_tools(self) -> None:
        md = _report(_ACME_MAP)

        assert set(_CALL.findall(md)) == _ACME_TOOLS
        for name in BASELINE_TOOLS:
            assert name not in md

    def test_banner_lists_the_maps_banner_tools(self) -> None:
        md = _report(_ACME_MAP)
        banner = md.split("## Level Compliance", 1)[0]

        assert "> - `acme_fix_all()` - Fix everything" in banner
        assert "> - `acme_branch()` → `acme_commit()` → `acme_pr()`" in banner

    def test_git_workflow_uses_the_maps_tools(self) -> None:
        md = _report(_ACME_MAP)
        section = md.split("### 🔀 Git Workflow for Remediations", 1)[1].split("## Next Steps", 1)[0]

        assert 'acme_branch(branch_name="fix/acme", local_path="/path/to/repo")' in section
        assert 'acme_commit(message="Add Acme compliance files", local_path="/path/to/repo")' in section
        assert 'acme_pr(title="Acme Compliance", local_path="/path/to/repo")' in section
        assert "Use `acme_status()` at any time" in section

    def test_without_git_workflow_the_report_has_no_git_workflow_and_does_not_forbid_git(self) -> None:
        md = _report({k: v for k, v in _ACME_MAP.items() if k != "git_workflow"})

        assert "Git Workflow" not in md
        assert "Do NOT run `gh` or `git`" not in md
        assert "Never run `gh api`, `git`" not in md
        assert set(_CALL.findall(md)) == {"acme_create_doc", "acme_fix_all", "acme_ask"}

    def test_an_incomplete_git_workflow_is_not_shown(self) -> None:
        partial = {k: v for k, v in _ACME_GIT.items() if k != "pr_tool"}
        md = _report({**_ACME_MAP, "git_workflow": partial})

        assert "Git Workflow" not in md
        assert "acme_branch" not in md

    def test_git_workflow_without_a_status_tool_names_none(self) -> None:
        git = {k: v for k, v in _ACME_GIT.items() if k != "status_tool"}
        md = _report({**_ACME_MAP, "git_workflow": git})

        assert "### 🔀 Git Workflow for Remediations" in md
        assert "at any time to check current git state" not in md

    def test_without_a_bulk_tool_there_is_no_fallback_name(self) -> None:
        no_bulk = {k: v for k, v in _ACME_MAP.items() if k not in ("bulk_tool", "bulk_description", "banner_tools")}
        md = _report(no_bulk)

        assert set(_CALL.findall(md)) == {"acme_create_doc", "acme_ask", *_ACME_GIT.values()}
        assert "Example Usage" not in md
        assert "# Use the remediation tools above." in md

    def test_without_banner_tools_the_banner_lists_no_remediation_tools(self) -> None:
        md = _report({k: v for k, v in _ACME_MAP.items() if k != "banner_tools"})
        banner = md.split("## Level Compliance", 1)[0]

        assert "🔧 Remediation:" not in banner
        assert "🔀 Git Workflow:" in banner


def _git_repo(path: Path) -> Path:
    path.mkdir()
    for args in (
        ["init", "-q"],
        ["remote", "add", "origin", "https://github.com/octo/hello.git"],
    ):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
    return path


@pytest.mark.integration
def test_builtin_audit_report_names_only_the_servers_tools(tmp_path: Path) -> None:
    """The hello plugin's server, as `darnit serve --framework hello` builds it."""
    from darnit.server.factory import create_server

    repo = _git_repo(tmp_path / "repo")  # no README: HELLO-01.01 fails
    server = create_server(Path(str(files("darnit_hello") / "hello.toml")))

    async def run() -> tuple[set[str], str]:
        tools = {t.name for t in await server.list_tools()}
        result = await server.call_tool("audit_hello", {"local_path": str(repo), "owner": "octo", "repo": "hello"})
        content = result[0] if isinstance(result, tuple) else result
        return tools, content[0].text

    tools, md = asyncio.run(run())

    assert "HELLO-01.01" in md and "FAIL" in md
    assert set(_CALL.findall(md)) <= tools
    for name in BASELINE_TOOLS:
        assert name not in md
