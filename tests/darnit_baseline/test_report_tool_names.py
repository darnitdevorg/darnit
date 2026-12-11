"""Issue #932: every tool the Baseline report names is on the Baseline server."""

from __future__ import annotations

import asyncio
import re
from importlib.resources import files
from pathlib import Path
from unittest.mock import patch

import pytest

from darnit.config.context_schema import ContextDefinition, ContextPromptRequest, ContextType
from darnit.tools.audit import format_results_markdown
from darnit_baseline.tools import OSPS_REMEDIATION_MAP

_CALL = re.compile(r"(?m)(?:`|^)([a-z_][a-z0-9_]*)\(")


@pytest.mark.unit
def test_every_tool_the_baseline_report_names_is_on_its_server() -> None:
    from darnit.server.factory import create_server

    server = create_server(Path(str(files("darnit_baseline") / "openssf-baseline.toml")))
    tools = {t.name for t in asyncio.run(server.list_tools())}

    # Failures in both remediation groups, more than two of them (bulk tool), and pending context.
    results = [
        {"id": cid, "status": "FAIL", "level": 1, "details": "missing"}
        for cid in ("OSPS-AC-03.01", "OSPS-VM-02.01", "OSPS-DO-01.01")
    ]
    pending = [
        ContextPromptRequest(
            key="maintainers",
            definition=ContextDefinition(type=ContextType.STRING, prompt="Who maintains?"),
            control_ids=["OSPS-GV-01.01"],
            priority=1,
        )
    ]
    with patch("darnit.config.context_storage.get_pending_context", return_value=pending):
        md = format_results_markdown(
            owner="octo",
            repo="hello",
            results=results,
            summary={"PASS": 0, "FAIL": 3, "WARN": 0, "N/A": 0, "ERROR": 0, "total": 3},
            compliance={1: False},
            level=1,
            local_path="/repo",
            remediation_map=OSPS_REMEDIATION_MAP,
            framework_name="openssf-baseline",
        )

    named = set(_CALL.findall(md))
    assert {
        "remediate_audit_findings",
        "enable_branch_protection",
        "create_security_policy",
        "create_remediation_branch",
        "commit_remediation_changes",
        "create_remediation_pr",
        "get_remediation_status",
        "get_pending_data",
    } <= named
    assert named <= tools


@pytest.mark.unit
def test_every_tool_in_the_baseline_map_is_on_its_server() -> None:
    """#1015: the report names the map's tools, so each must exist on the server."""
    from darnit.server.factory import create_server

    server = create_server(Path(str(files("darnit_baseline") / "openssf-baseline.toml")))
    tools = {t.name for t in asyncio.run(server.list_tools())}
    m = OSPS_REMEDIATION_MAP

    in_map = {
        m["bulk_tool"],
        m["pending_data_tool"],
        *(g["tool"] for g in m["groups"]),
        *(b["tool"] for b in m["banner_tools"]),
        *m["git_workflow"].values(),
    }
    assert in_map <= tools
