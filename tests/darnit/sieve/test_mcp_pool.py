"""Lifecycle tests for the MCP pool through the sieve orchestrator.

Locks SC-002 (single spawn across N controls; single teardown).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from darnit.config.framework_schema import HandlerInvocation, McpServerConfig
from darnit.core.models import ExecutionContext
from darnit.sieve.models import CheckContext, ControlSpec
from darnit.sieve.orchestrator import SieveOrchestrator


def _read_counter(counter_file: Path) -> list[dict[str, Any]]:
    if not counter_file.exists():
        return []
    return [json.loads(line) for line in counter_file.read_text().splitlines() if line]


def _build_control(control_id: str) -> ControlSpec:
    invocation = HandlerInvocation(
        handler="mcp",
        server="mock",
        tool="get_score",
        args={},
        expr="result.score >= 7.0",
    )
    return ControlSpec(
        control_id=control_id,
        level=1,
        domain=None,
        name=f"Mock-{control_id}",
        description="",
        metadata={"handler_invocations": [invocation]},
    )


# ---------------------------------------------------------------------------
# T044: teardown on the success path (single spawn, single teardown)
# ---------------------------------------------------------------------------


def test_teardown_on_success_path(tmp_path, mock_mcp_server_command, mcp_counter_file):
    os.environ["DARNIT_MOCK_MCP_COUNTER_FILE_SRC"] = str(mcp_counter_file)
    server_config = McpServerConfig(
        command=mock_mcp_server_command,
        env={"DARNIT_MOCK_MCP_COUNTER_FILE": "$DARNIT_MOCK_MCP_COUNTER_FILE_SRC"},
    )

    execution_context = ExecutionContext(
        owner="octo",
        repo="hello",
        local_path=str(tmp_path),
        mcp_servers={"mock": server_config},
    )
    controls = [_build_control("CTRL-01"), _build_control("CTRL-02")]

    def _factory(_cid: str) -> CheckContext:
        return CheckContext(
            owner="octo",
            repo="hello",
            local_path=str(tmp_path),
            default_branch="main",
            control_id=_cid,
            execution_context=execution_context,
        )

    orchestrator = SieveOrchestrator(stop_on_llm=False)
    results = [orchestrator.verify(spec, _factory(spec.control_id)) for spec in controls]
    for r in results:
        assert r.status == "PASS", f"{r.control_id}: {r.status} -- {r.message}"
    orchestrator.reset_caches()

    events = _read_counter(mcp_counter_file)
    spawn_events = [e for e in events if e.get("kind") == "spawn"]
    teardown_events = [e for e in events if e.get("kind") == "teardown"]
    assert len(spawn_events) == 1, (
        f"SC-002: expected exactly ONE spawn across {len(controls)} controls, got {len(spawn_events)}"
    )
    assert len(teardown_events) == 1, f"expected exactly ONE teardown after reset_caches, got {len(teardown_events)}"


@pytest.mark.integration
@pytest.mark.parametrize("failure", [None, "verify", "summary"])
def test_audit_tears_down_mcp_pool(tmp_path, mock_mcp_server_command, mcp_counter_file, monkeypatch, request, failure):
    """The audit driver owns teardown, even when verification or reporting fails."""
    from darnit.sieve import orchestrator as orchestrator_module
    from darnit.stores.selection import resolve_stores
    from darnit.tools import audit

    monkeypatch.setenv("DARNIT_MOCK_MCP_COUNTER_FILE_SRC", str(mcp_counter_file))
    server_config = McpServerConfig(
        command=mock_mcp_server_command,
        env={"DARNIT_MOCK_MCP_COUNTER_FILE": "$DARNIT_MOCK_MCP_COUNTER_FILE_SRC"},
    )
    monkeypatch.setattr(audit, "_load_merged_mcp_servers", lambda *_args: {"mock": server_config})

    bundle = resolve_stores(None, repo_path=tmp_path)
    project = bundle.project
    closed = []
    monkeypatch.setattr(project, "close", lambda: closed.append("project"))
    monkeypatch.setattr("darnit.stores.selection.resolve_stores", lambda *_args, **_kwargs: bundle)

    pools = []
    build_pool = orchestrator_module._build_mcp_pool

    def capture_pool(context):
        pool = build_pool(context)
        pools.append(pool)
        # Keep a failing regression test from leaving its own child process behind.
        request.addfinalizer(pool.teardown_all)
        return pool

    monkeypatch.setattr(orchestrator_module, "_build_mcp_pool", capture_pool)
    error = RuntimeError("audit interrupted")
    if failure == "verify":
        verify = SieveOrchestrator.verify

        def fail_second_control(self, spec, context):
            if spec.control_id == "CTRL-02":
                raise error
            return verify(self, spec, context)

        monkeypatch.setattr(SieveOrchestrator, "verify", fail_second_control)
    elif failure == "summary":

        def fail_summary(_results):
            raise error

        monkeypatch.setattr(audit, "summarize_results", fail_summary)

    def run():
        return audit.run_sieve_audit(
            owner="octo",
            repo="hello",
            local_path=str(tmp_path),
            default_branch="main",
            controls=[_build_control("CTRL-01"), _build_control("CTRL-02")],
            framework_name="hello",
            write_cache=False,
        )

    if failure:
        with pytest.raises(RuntimeError) as raised:
            run()
        assert raised.value is error
    else:
        results, summary = run()
        assert [r["status"] for r in results] == ["PASS", "PASS"]
        assert summary["PASS"] == 2

    events = _read_counter(mcp_counter_file)
    assert sum(e["kind"] == "spawn" for e in events) == 1
    assert sum(e["kind"] == "teardown" for e in events) == 1
    assert len(pools) == 1
    assert pools[0]._sessions == {}
    assert pools[0]._bridge is None
    assert closed == ["project"]


def test_audit_closes_stores_when_context_resolution_fails(tmp_path, monkeypatch):
    """Setup failures after store construction must release the stores too."""
    from darnit.stores.selection import resolve_stores
    from darnit.tools import audit

    bundle = resolve_stores(None, repo_path=tmp_path)
    project = bundle.project
    closed = []
    monkeypatch.setattr(project, "close", lambda: closed.append("project"))
    monkeypatch.setattr("darnit.stores.selection.resolve_stores", lambda *_args, **_kwargs: bundle)
    error = RuntimeError("context resolution failed")

    def fail_context(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(audit, "_resolve_audit_context", fail_context)
    with pytest.raises(RuntimeError) as raised:
        audit.run_sieve_audit(
            owner="octo",
            repo="hello",
            local_path=str(tmp_path),
            default_branch="main",
            controls=[],
            framework_name="hello",
            write_cache=False,
        )

    assert raised.value is error
    assert closed == ["project"]
