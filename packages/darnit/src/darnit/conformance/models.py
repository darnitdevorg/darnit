"""Pydantic models for the darnit conformance contract (#390)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, computed_field, model_validator

from darnit.sieve.models import CHECK_STATUSES, PENDING_KINDS, CheckStatus

CONTRACT_VERSION = 1

Authority = Literal["dispositive", "suggestive", "asserted"]


class ControlResult(BaseModel):
    """One control's result, as every darnit consumer must report it.

    Mirrors ``darnit.sieve.models.CheckResult`` (the wire shape of
    ``SieveResult.to_legacy_dict()``) and enforces the same invariants as
    ``SieveResult``. Keys outside the contract are kept, so a newer darnit
    may add fields without breaking an older consumer.
    """

    model_config = ConfigDict(extra="allow", frozen=True)

    id: str = Field(min_length=1)
    status: CheckStatus
    details: str
    level: int = Field(strict=True)

    authority: Authority | None = None
    concluded_by: str | None = None
    sieve_phase: str | None = None
    error_class: str | None = None
    error: dict[str, str] | None = None
    pending: dict[str, str] | None = None
    candidate: dict[str, Any] | None = None
    confirmation: dict[str, Any] | None = None
    evidence: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _status_invariants(self) -> ControlResult:
        if self.status == "ERROR" and not (self.error and self.error.get("class") and self.error.get("cause")):
            raise ValueError("an ERROR result needs error.class and error.cause")
        if self.status == "PENDING":
            kind = (self.pending or {}).get("kind")
            if kind not in PENDING_KINDS:
                raise ValueError(f"a PENDING result needs pending.kind in {sorted(PENDING_KINDS)}, got {kind!r}")
            if kind == "confirmation" and not self.candidate:
                raise ValueError("a PENDING result awaiting confirmation needs its candidate block")
        return self


def contract_errors(results: list[dict[str, Any]], *, expected_control_ids: Iterable[str] | None = None) -> list[str]:
    """Return one message per result that breaks the contract, or [] if all conform."""
    errors: list[str] = []
    seen: set[str] = set()
    for index, raw in enumerate(results):
        label = raw.get("id") if isinstance(raw, dict) and raw.get("id") else f"#{index}"
        try:
            ControlResult.model_validate(raw)
        except ValidationError as exc:
            reasons = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'result'}: {e['msg']}" for e in exc.errors())
            errors.append(f"{label}: {reasons}")
            continue
        if label in seen:
            errors.append(f"{label}: reported more than once")
        seen.add(label)
    if expected_control_ids is not None:
        errors.extend(f"{cid}: missing from audit results" for cid in sorted(set(expected_control_ids) - seen))
    return errors


def _drop_computed(data: Any) -> Any:
    """Accept a dumped report: ``passed`` is recomputed, never trusted from input."""
    if isinstance(data, dict) and "passed" in data:
        data = {k: v for k, v in data.items() if k != "passed"}
    return data


class ControlDrift(BaseModel):
    """A control whose status differs between the reference and the candidate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    control_id: str
    reference_status: str
    candidate_status: str
    allowed: bool
    note: str = ""


class FixtureOutcome(BaseModel):
    """The result of one fixture repository in a conformance run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _ignore_passed(cls, data: Any) -> Any:
        return _drop_computed(data)

    fixture: str
    controls_compared: int = Field(ge=0)
    agreements: int = Field(ge=0)
    drift: list[ControlDrift] = Field(default_factory=list)
    contract_errors: list[str] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def passed(self) -> bool:
        return (
            self.controls_compared > 0
            and self.agreements + len(self.drift) == self.controls_compared
            and len({d.control_id for d in self.drift}) == len(self.drift)
            and not self.contract_errors
            and all(
                d.allowed
                and d.reference_status in {"PENDING", "PENDING_LLM"}
                and d.candidate_status in CHECK_STATUSES - {"PENDING"}
                for d in self.drift
            )
        )


class ConformanceReport(BaseModel):
    """Evidence a conformance run produces, attachable to a client onboarding PR."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _ignore_passed(cls, data: Any) -> Any:
        return _drop_computed(data)

    contract_version: Literal[1] = CONTRACT_VERSION
    tier: Literal["tier1", "tier2"]
    reference_client: str
    candidate_client: str
    darnit_version: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    fixtures: list[FixtureOutcome]
    suite_errors: list[str] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def passed(self) -> bool:
        return (
            bool(self.fixtures)
            and len({f.fixture for f in self.fixtures}) == len(self.fixtures)
            and not self.suite_errors
            and all(f.passed for f in self.fixtures)
            and (self.tier == "tier1" or not any(f.drift for f in self.fixtures))
        )
