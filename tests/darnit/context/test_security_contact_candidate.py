"""security_contact proposed from private vulnerability reporting stays a candidate (#649)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from darnit.config.context_resolve import resolve_context
from darnit.config.context_schema import ContextDefinition, ContextType, OriginKind, Standing
from darnit.config.operator.schema import OperatorConfig
from darnit.core.utils import RecordedGhApi, set_gh_api_responder

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def _definitions() -> dict[str, ContextDefinition]:
    return {
        "security_contact": ContextDefinition(
            prompt="security_contact?",
            type=ContextType.STRING,
            affects=["OSPS-VM-03.01"],
            auto_detect=False,
            allow_sieve_hints=True,
        )
    }


def _resolve(repo: Path, owner: str = "acme", repo_name: str = "widgets"):
    return resolve_context(
        str(repo),
        _definitions(),
        owner=owner,
        repo=repo_name,
        operator=OperatorConfig.model_validate({"schema_version": 1}),
        now=NOW,
        env={},
        auto_accept_confidence=0.8,
    )


@pytest.mark.unit
def test_policy_text_is_an_unconfirmed_candidate(tmp_path: Path) -> None:
    (tmp_path / "SECURITY.md").write_text(
        "Please use private vulnerability reporting.\n",
        encoding="utf-8",
    )

    resolved = _resolve(tmp_path)
    value = resolved.values["security_contact"]

    assert value.standing is Standing.CANDIDATE
    assert value.value == "https://github.com/acme/widgets/security/advisories/new"
    assert value.origin.kind is OriginKind.SIEVE_HINT
    assert "SECURITY.md" in value.origin.method
    assert "security_contact" not in resolved.usable()


@pytest.mark.unit
def test_enabled_endpoint_is_an_unconfirmed_candidate(tmp_path: Path) -> None:
    responder = RecordedGhApi({
        "/repos/acme/widgets/private-vulnerability-reporting": {
            "status": 200,
            "body": {"enabled": True},
        }
    })
    previous = set_gh_api_responder(responder)
    try:
        resolved = _resolve(tmp_path)
    finally:
        set_gh_api_responder(previous)

    value = resolved.values["security_contact"]

    assert value.standing is Standing.CANDIDATE
    assert value.value == "https://github.com/acme/widgets/security/advisories/new"
    assert value.origin.kind is OriginKind.SIEVE_HINT
    assert value.origin.method == "GitHub private vulnerability reporting"
    assert "security_contact" not in resolved.usable()
