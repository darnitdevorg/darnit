"""The MCP tool surface an agent sees is recorded for each shipped framework.

Each framework's tools (name, description, input and output schema), as
``darnit serve --framework <name>`` lists them, are kept in
``tests/darnit/server/tool_surface/<framework>.json``. A change to any of them
fails this test until the file is updated, so what an agent will see differently
shows in the change's diff. To update the files after an intended change:

    DARNIT_UPDATE_TOOL_SURFACE=1 uv run pytest tests/darnit/server/test_tool_surface.py
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from darnit.config.merger import resolve_framework_path
from darnit.server.factory import create_server

SURFACE = Path(__file__).parent / "tool_surface"
FRAMEWORKS = ["openssf-baseline", "gittuf", "amber"]


def _surface(framework: str) -> list[dict]:
    path = resolve_framework_path(framework)
    assert path is not None, f"framework {framework!r} is not registered"
    tools = asyncio.run(create_server(path).list_tools())
    return sorted((t.model_dump(mode="json", exclude_none=True) for t in tools), key=lambda t: t["name"])


def _changes(recorded: list[dict], measured: list[dict]) -> list[str]:
    rec = {t["name"]: t for t in recorded}
    now = {t["name"]: t for t in measured}
    out = [f"added: {n}" for n in sorted(set(now) - set(rec))]
    out += [f"removed: {n}" for n in sorted(set(rec) - set(now))]
    for name in sorted(set(rec) & set(now)):
        fields = sorted(k for k in set(rec[name]) | set(now[name]) if rec[name].get(k) != now[name].get(k))
        if fields:
            out.append(f"changed: {name} ({', '.join(fields)})")
    return out


@pytest.mark.parametrize("framework", FRAMEWORKS)
def test_tool_surface_matches_record(framework: str) -> None:
    measured = _surface(framework)
    text = json.dumps(measured, indent=2, sort_keys=True) + "\n"
    path = SURFACE / f"{framework}.json"
    if os.environ.get("DARNIT_UPDATE_TOOL_SURFACE") == "1":
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return
    assert path.is_file(), f"no recorded tool surface for {framework}; run with DARNIT_UPDATE_TOOL_SURFACE=1"
    recorded_text = path.read_text(encoding="utf-8")
    if recorded_text != text:
        changes = _changes(json.loads(recorded_text), measured) or ["formatting only"]
        pytest.fail(
            f"The MCP tool surface of {framework} differs from {path.name}:\n  "
            + "\n  ".join(changes)
            + "\nIf intended, run with DARNIT_UPDATE_TOOL_SURFACE=1 and commit the file with the change."
        )


@pytest.mark.parametrize("framework", FRAMEWORKS)
def test_every_tool_declares_annotations(framework: str) -> None:
    """Every registered MCP tool must declare ToolAnnotations (#1482)."""
    path = resolve_framework_path(framework)
    assert path is not None
    tools = asyncio.run(create_server(path).list_tools())
    missing = [t.name for t in tools if t.annotations is None]
    assert not missing, f"Tools missing annotations in {framework}: {missing}"
    by_name = {t.name: t.annotations for t in tools}
    assert by_name["run_next_action"].readOnlyHint is True
    assert by_name["submit_action_result"].readOnlyHint is False
    if framework == "openssf-baseline":
        assert by_name["get_pending_data"].readOnlyHint is True
        assert by_name["get_remediation_status"].readOnlyHint is True
        assert by_name["create_remediation_pr"].readOnlyHint is False
        assert by_name["create_remediation_pr"].destructiveHint is None
        assert by_name["enable_branch_protection"].destructiveHint is None
        assert by_name["remediate_audit_findings"].destructiveHint is None
        assert by_name["confirm_pass_candidate"].readOnlyHint is False
        assert by_name["confirm_pass_candidate"].destructiveHint is None


def test_unknown_annotation_key_raises_value_error() -> None:
    """Unknown annotation keys must fail framework load instead of being dropped (#1482)."""
    from darnit.server.registry import ToolRegistry

    cfg = {
        "mcp": {
            "tools": {
                "bad_tool": {
                    "handler": "some.mod:fn",
                    "description": "bad",
                    "annotations": {"readOnlyHint": True, "bogusHint": True},
                }
            }
        }
    }
    with pytest.raises(ValueError, match="unknown annotation key"):
        ToolRegistry.from_toml(cfg)
