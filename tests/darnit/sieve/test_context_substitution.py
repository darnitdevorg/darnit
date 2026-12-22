"""Context values are substituted once and unknown names stay intact."""

import subprocess
from types import SimpleNamespace

import pytest

from darnit.core import utils
from darnit.sieve import builtin_handlers
from darnit.sieve.builtin_handlers import exec_handler, gh_api_handler, mcp_handler
from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus
from darnit.sieve.mcp_pool import McpPool


@pytest.fixture(autouse=True)
def _no_program_lookup(monkeypatch):
    """``tool`` is not installed; keep the argv as written."""
    monkeypatch.setattr(builtin_handlers, "program_argv", lambda command, *args, **kwargs: command)


def test_exec_substitution_does_not_rescan_values_or_partial_names(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    context = HandlerContext(local_path=".", owner="org", repo="project", default_branch="fix/$PATH")
    result = exec_handler({"command": ["tool", "$BRANCH", "$OWNER_ID", "${REPO}", "$$"]}, context)
    assert result.status == HandlerResultStatus.PASS
    assert calls == [["tool", "fix/$PATH", "$OWNER_ID", "project", "$"]]


def test_gh_api_substitution_does_not_rescan_values_or_partial_names(monkeypatch):
    calls = []

    def respond(endpoint):
        calls.append(endpoint)
        return {}, 200, ""

    monkeypatch.setattr(utils, "gh_api_with_status", respond)
    context = HandlerContext(local_path=".", owner="org$REPO", repo="project", default_branch="main")
    result = gh_api_handler({"endpoint": "/repos/$OWNER/$REPO/$OWNER_ID/${BRANCH}"}, context)
    assert result.status == HandlerResultStatus.PASS
    assert calls == ["/repos/org$REPO/project/$OWNER_ID/main"]


def test_mcp_environment_keeps_existing_substitution_behavior(monkeypatch):
    monkeypatch.setenv("DARNIT_TEST_SOURCE", "value")
    monkeypatch.delenv("DARNIT_TEST_MISSING", raising=False)
    config = SimpleNamespace(env={"RESULT": "$DARNIT_TEST_SOURCE/${DARNIT_TEST_MISSING}/$$"})
    assert McpPool.build_child_env(config)["RESULT"] == "value//$"


@pytest.mark.parametrize("token", ["$OWNER", "${OWNER}", "$$$OWNER"])
def test_exec_refuses_missing_owner_for_supported_tokens(monkeypatch, token):
    def unexpected_run(*args, **kwargs):
        raise AssertionError("command must not run without its repository owner")

    monkeypatch.setattr(subprocess, "run", unexpected_run)
    context = HandlerContext(local_path=".", owner="", repo="project", default_branch="main")
    result = exec_handler({"command": ["tool", token]}, context)
    assert result.status == HandlerResultStatus.ERROR
    assert result.error_class == "unavailable"


def test_gh_api_refuses_missing_braced_repo(monkeypatch):
    def unexpected_call(endpoint):
        raise AssertionError("API must not be called without its repository name")

    monkeypatch.setattr(utils, "gh_api_with_status", unexpected_call)
    context = HandlerContext(local_path=".", owner="org", repo="", default_branch="main")
    result = gh_api_handler({"endpoint": "/repos/$OWNER/${REPO}"}, context)
    assert result.status == HandlerResultStatus.ERROR
    assert result.error_class == "unavailable"


def test_mcp_refuses_missing_braced_owner():
    class Pool:
        def call_tool(self, *args, **kwargs):
            raise AssertionError("MCP tool must not run without its repository owner")

    context = HandlerContext(local_path=".", owner="", repo="project", default_branch="main", mcp_pool=Pool())
    result = mcp_handler({"server": "s", "tool": "t", "args": {"repo": "${OWNER}/$REPO"}}, context)
    assert result.status == HandlerResultStatus.ERROR
    assert result.error_class == "unavailable"


@pytest.mark.parametrize("token", ["$OWNER_ID", "$$OWNER"])
def test_exec_does_not_require_owner_for_other_or_escaped_tokens(monkeypatch, token):
    monkeypatch.setattr(
        subprocess, "run", lambda command, **kwargs: subprocess.CompletedProcess(command, 0, stdout="", stderr="")
    )
    context = HandlerContext(local_path=".", owner="", repo="project", default_branch="main")
    result = exec_handler({"command": ["tool", token]}, context)
    assert result.status == HandlerResultStatus.PASS
