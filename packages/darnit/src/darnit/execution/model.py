"""What a plugin asks to run, and the plan a person approves (#824; framework-design 16.1).

An :class:`ExecutionRequest` is built by plugin code, which is trusted (6.6);
it is never accepted from a client. :class:`ExecutionPlan` adds what the gate
observed (the repository identity and the commit) and binds everything that
decides what runs into one digest, computed as for a remediation
``PlanItem`` (15.2). An approval names that digest, so a change to the
command, the working directory, the environment, the host or image, the
network, the timeout, the repository, or the commit needs a new approval.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator, model_validator

from darnit.remediation.plan import digest, normalize_repo_path
from darnit.trust.identity import canonical_identity

# Frozen: a field cannot be reassigned. Lists and dicts inside can still be
# changed in place, so the gate never shares a plan: it works from a private
# snapshot and checks each copy against the approved digest (gate.py).
_FORBID = ConfigDict(extra="forbid", frozen=True)

# Version of the fixed rules the gate applies around every run (what is
# exported, what the child environment holds). It is part of the digest, so
# changing those rules invalidates approvals given under the old ones.
PROFILE = "darnit-execution/1"
MAX_TIMEOUT_S = 24 * 60 * 60

_COMMIT = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _no_nul(value: str, what: str) -> str:
    if "\x00" in value:
        raise ValueError(f"{what} contains a NUL character")
    return value


class HostTarget(BaseModel):
    """Run on this machine, as the operator's user. Nothing isolates the code."""

    model_config = _FORBID

    kind: Literal["host"] = "host"


class ContainerTarget(BaseModel):
    """Run in a container started from an image named by its content digest."""

    model_config = _FORBID

    kind: Literal["container"] = "container"
    image: StrictStr
    network: Literal["none", "default"] = "none"

    @field_validator("image")
    @classmethod
    def _pinned_by_digest(cls, value: str) -> str:
        if not _IMAGE.fullmatch(value):
            raise ValueError(f"image must be named by digest (name@sha256:<64 hex>), not a tag: {value!r}")
        name = value.split("@", 1)[0]
        if ":" in name.rsplit("/", 1)[-1]:
            raise ValueError(f"image must not carry a tag beside its digest: {value!r}")
        return value


ExecutionTarget = Annotated[HostTarget | ContainerTarget, Field(discriminator="kind")]


class ExecutionRequest(BaseModel):
    """What a plugin asks the gate to run. Plugin code builds it; a client never supplies it."""

    model_config = _FORBID

    requested_by: StrictStr = Field(min_length=1)
    argv: list[StrictStr] = Field(min_length=1)
    target: ExecutionTarget
    workdir: StrictStr = "."
    env: dict[StrictStr, StrictStr] = Field(default_factory=dict)
    timeout_s: StrictInt = Field(default=3600, ge=1, le=MAX_TIMEOUT_S)
    # The commit to run; None means the checkout's HEAD when the plan is made.
    commit: StrictStr | None = None

    @field_validator("requested_by")
    @classmethod
    def _requested_by(cls, value: str) -> str:
        return _no_nul(value, "requested_by")

    @field_validator("argv")
    @classmethod
    def _argv(cls, value: list[str]) -> list[str]:
        if not value[0]:
            raise ValueError("argv[0] must name a program")
        return [_no_nul(arg, "argv") for arg in value]

    @field_validator("workdir")
    @classmethod
    def _workdir(cls, value: str) -> str:
        return "." if value == "." else normalize_repo_path(value)

    @field_validator("env")
    @classmethod
    def _env(cls, value: dict[str, str]) -> dict[str, str]:
        for name, val in value.items():
            if not _ENV_NAME.fullmatch(name):
                raise ValueError(f"not an environment variable name: {name!r}")
            _no_nul(val, f"env {name}")
        return value

    @field_validator("commit")
    @classmethod
    def _commit(cls, value: str | None) -> str | None:
        if value is not None and not _COMMIT.fullmatch(value):
            raise ValueError(f"commit must be a full lowercase hexadecimal object id: {value!r}")
        return value


class ExecutionPlan(BaseModel):
    """A request bound to the repository and commit it runs against, with the digest a person approves."""

    model_config = _FORBID

    profile: Literal["darnit-execution/1"] = PROFILE
    repository: StrictStr
    commit: StrictStr
    request: ExecutionRequest
    digest: str = ""

    @field_validator("repository")
    @classmethod
    def _repository(cls, value: str) -> str:
        if canonical_identity(value) != value:
            raise ValueError(f"not a canonical repository identity: {value!r}")
        return value

    @field_validator("commit")
    @classmethod
    def _commit(cls, value: str) -> str:
        if not _COMMIT.fullmatch(value):
            raise ValueError(f"commit must be a full lowercase hexadecimal object id: {value!r}")
        return value

    @model_validator(mode="after")
    def _bound(self) -> ExecutionPlan:
        if self.request.commit is not None and self.request.commit != self.commit:
            raise ValueError("the plan's commit differs from the commit the request names")
        expected = digest(self.model_dump(mode="json", exclude={"digest"}))
        if not self.digest:
            object.__setattr__(self, "digest", expected)  # set once, during validation, on a frozen model
        elif self.digest != expected:
            raise ValueError("digest does not match the plan")
        return self

    @property
    def kind(self) -> Literal["host", "container"]:
        return self.request.target.kind


__all__ = [
    "MAX_TIMEOUT_S",
    "PROFILE",
    "ContainerTarget",
    "ExecutionPlan",
    "ExecutionRequest",
    "ExecutionTarget",
    "HostTarget",
]
