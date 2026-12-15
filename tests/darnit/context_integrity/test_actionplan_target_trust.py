"""ActionPlan-driven audits keep the operator-named target and its trust decision."""

from __future__ import annotations

from pathlib import Path

import pytest

from darnit.core.action_plan import HarnessState, run_audit_step

from .conftest import write_operator_config

OWNER = "example-org"
REPO = "hello-repo"
IDENTITY = f"github.com/{OWNER}/{REPO}"
CLAIMED_CONTROL = "HELLO-01.01"


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    (repo / ".project").mkdir()
    (repo / ".project" / "darnit.yaml").write_text(
        'controls:\n  HELLO-01.01:\n    status: n/a\n    reason: "Example claim"\n',
        encoding="utf-8",
    )
    return repo


def _state(repo: Path) -> HarnessState:
    return HarnessState(
        local_path=str(repo),
        owner=OWNER,
        repo=REPO,
        target=IDENTITY,
        framework_name="hello",
        level=1,
    )


@pytest.mark.integration
def test_actionplan_audit_honors_a_trusted_repository_claim(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    write_operator_config(tmp_path / "operator.toml", trusted=[IDENTITY])

    result = run_audit_step(HarnessState.model_validate_json(_state(repo).model_dump_json()))

    claimed = next(r for r in result["audit_results"] if r["id"] == CLAIMED_CONTROL)
    assert claimed["status"] == "N/A"
    assert claimed["assertion"]["outcome"] == "honored"
    assert result["target"] == IDENTITY


@pytest.mark.integration
def test_actionplan_audit_keeps_an_untrusted_repository_claim_pending(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    write_operator_config(tmp_path / "operator.toml", trusted=[])

    result = run_audit_step(_state(repo))

    claimed = next(r for r in result["audit_results"] if r["id"] == CLAIMED_CONTROL)
    assert claimed["assertion"]["outcome"] == "pending"
    assert result["target"] == IDENTITY
