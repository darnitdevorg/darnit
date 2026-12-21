from pathlib import Path
from typing import Any

import pytest

from darnit.config.control_loader import load_controls_from_framework
from darnit.config.merger import load_framework_by_name
from darnit.config.operator.loader import LoadedOperatorConfig
from darnit.config.operator.schema import OperatorConfig
from darnit.core.utils import RecordedGhApi, set_gh_api_responder
from darnit.sieve.models import CheckContext, ControlSpec, SieveResult
from darnit.sieve.orchestrator import SieveOrchestrator
from darnit.tools.audit import run_sieve_audit

REPO_ENDPOINT = "/repos/octo/hello"
ORG_ENDPOINT = "/orgs/octo"
WORKFLOW_ENDPOINT = "/repos/octo/hello/actions/permissions/workflow"


def _load_control(control_id: str) -> ControlSpec:
    framework = load_framework_by_name("openssf-baseline")
    return next(c for c in load_controls_from_framework(framework) if c.control_id == control_id)


def run_check(tmp_path: Path, control_id: str, endpoint: str, response: dict[str, Any]) -> SieveResult:
    control = _load_control(control_id)
    context = CheckContext(
        owner="octo", repo="hello", local_path=str(tmp_path), default_branch="main", control_id=control_id
    )
    previous = set_gh_api_responder(RecordedGhApi({endpoint: response}))
    try:
        return SieveOrchestrator().verify(control, context)
    finally:
        set_gh_api_responder(previous)


def run_audit_check(tmp_path: Path, control_id: str, responses: dict[str, Any]) -> tuple[dict[str, Any], RecordedGhApi]:
    operator = LoadedOperatorConfig(
        config=OperatorConfig.model_validate({"schema_version": 1}),
        source="test",
        digest=None,
        permission_check="ok",
        strict=False,
    )
    responder = RecordedGhApi(responses)
    previous = set_gh_api_responder(responder)
    try:
        results, _ = run_sieve_audit(
            owner="octo",
            repo="hello",
            local_path=str(tmp_path),
            default_branch="main",
            level=1,
            controls=[_load_control(control_id)],
            framework_name="openssf-baseline",
            operator_config=operator,
        )
        return results[0], responder
    finally:
        set_gh_api_responder(previous)


@pytest.mark.parametrize("permission", ["none", "read", "write", "admin"])
def test_collaborator_permissions_need_manual_review(tmp_path, permission):
    body = {"default_repository_permission": permission}
    result = run_check(tmp_path, "OSPS-AC-02.01", ORG_ENDPOINT, {"body": body})

    assert result.status == "WARN"
    assert result.evidence["response"]["body"] == body
    assert any("outside collaborators" in step for step in result.evidence["verification_steps"])


def test_user_owned_repo_skips_org_permission_lookup(tmp_path):
    result, responder = run_audit_check(
        tmp_path,
        "OSPS-AC-02.01",
        {
            REPO_ENDPOINT: {"body": {"owner": {"type": "User"}}},
            ORG_ENDPOINT: {"status": 404},
        },
    )

    assert result["status"] == "WARN"
    assert result.get("error_class") is None
    assert [call.endpoint for call in responder.calls] == [REPO_ENDPOINT]
    assert any("personal repositories" in step for step in result["evidence"]["verification_steps"])


def test_org_owned_repo_queries_org_permission_setting(tmp_path):
    body = {"default_repository_permission": "read"}
    result, responder = run_audit_check(
        tmp_path,
        "OSPS-AC-02.01",
        {
            REPO_ENDPOINT: {"body": {"owner": {"type": "Organization"}}},
            ORG_ENDPOINT: {"body": body},
        },
    )

    assert result["status"] == "WARN"
    assert [call.endpoint for call in responder.calls] == [REPO_ENDPOINT, ORG_ENDPOINT]
    assert result["evidence"]["response"]["body"] == body


def test_failed_owner_lookup_preserves_org_api_error(tmp_path):
    result, responder = run_audit_check(
        tmp_path,
        "OSPS-AC-02.01",
        {
            REPO_ENDPOINT: {"status": 403},
            ORG_ENDPOINT: {"status": 403},
        },
    )

    assert result["status"] == "ERROR"
    assert result["error_class"] == "auth"
    assert [call.endpoint for call in responder.calls] == [REPO_ENDPOINT, ORG_ENDPOINT]


@pytest.mark.parametrize(("permission", "expected"), [("read", "PASS"), ("write", "FAIL")])
def test_workflow_default_decides_the_result(tmp_path, permission, expected):
    body = {"default_workflow_permissions": permission}
    result = run_check(tmp_path, "OSPS-AC-04.01", WORKFLOW_ENDPOINT, {"body": body})

    assert result.status == expected
    assert result.concluded_by == "gh_api"


@pytest.mark.parametrize(
    ("control_id", "endpoint", "response"),
    [
        ("OSPS-AC-02.01", ORG_ENDPOINT, {"body": {}}),
        ("OSPS-AC-02.01", ORG_ENDPOINT, {"status": 404}),
        ("OSPS-AC-04.01", WORKFLOW_ENDPOINT, {"body": {}}),
        ("OSPS-AC-04.01", WORKFLOW_ENDPOINT, {"body": {"default_workflow_permissions": "unknown"}}),
        ("OSPS-AC-04.01", WORKFLOW_ENDPOINT, {"status": 403}),
    ],
)
def test_unreadable_permissions_report_an_error(tmp_path, control_id, endpoint, response):
    result = run_check(tmp_path, control_id, endpoint, response)

    assert result.status == "ERROR"
