"""Operator-side record of each approved execution (#824; framework-design 16.5).

A record names what ran (the plan: command, host or image, repository,
commit, digest), who or what approved it and how (the approval and its
channel), and what came of it (exit status, timeout, and the digests of its
standard output and error). It never holds the run's outputs: the plugin
that asked for the run keeps them, and may attach references to them
(:func:`attach_outputs`), which core stores without reading or copying.

Records live under the darnit data root at
``execution/<repository-identity>/<record_id>.json`` (mode 0600), never
inside the audited checkout, and are written with the remediation manifest's
writer. A record is written before the code runs (``state = "started"``), so
a run that never finishes still leaves a record.
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator, model_validator

from darnit.core.logging import get_logger
from darnit.execution.model import ExecutionPlan
from darnit.remediation import manifest
from darnit.remediation.plan import Approval, ErrorInfo
from darnit.stores.defaults.platform_paths import user_data_root

logger = get_logger("execution.record")

_FORBID = ConfigDict(extra="forbid", frozen=True)
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_RECORD_ID = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")

ApprovalChannel = Literal["terminal", "policy_auto"]
RecordState = Literal["started", "finished", "failed"]


class OutputReference(BaseModel):
    """Where a plugin keeps one output of a run, and the digest of its content; core never reads it."""

    model_config = _FORBID

    name: StrictStr = Field(min_length=1)
    uri: StrictStr = Field(min_length=1)
    digest: StrictStr

    @field_validator("digest")
    @classmethod
    def _digest(cls, value: str) -> str:
        if not _DIGEST.fullmatch(value):
            raise ValueError(f"not a sha256 digest: {value!r}")
        return value


class ExecutionRecord(BaseModel):
    model_config = _FORBID

    schema_version: Literal[1] = 1
    record_id: StrictStr
    plan: ExecutionPlan
    policy_mode: Literal["prompt", "auto"]
    channel: ApprovalChannel
    approval: Approval
    operator_config_digest: str | None
    state: RecordState
    started_at: datetime
    finished_at: datetime | None = None
    exit_code: StrictInt | None = None
    timed_out: StrictBool = False
    stdout_digest: str | None = None
    stderr_digest: str | None = None
    error: ErrorInfo | None = None
    outputs: list[OutputReference] = Field(default_factory=list)

    @field_validator("record_id")
    @classmethod
    def _record_id(cls, value: str) -> str:
        if not _RECORD_ID.fullmatch(value):
            raise ValueError(f"not an execution record id: {value!r}")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> ExecutionRecord:
        if self.approval.digest != self.plan.digest:
            raise ValueError("the approval names another plan's digest")
        if (self.policy_mode, self.channel) not in (("prompt", "terminal"), ("auto", "policy_auto")):
            raise ValueError(f"policy {self.policy_mode!r} is not approved through {self.channel!r}")
        if self.plan.kind == "host" and self.channel != "terminal":
            raise ValueError("host execution is approved only by a person at a terminal")
        if self.state == "finished" and (self.finished_at is None or (self.exit_code is None and not self.timed_out)):
            raise ValueError("a finished run records when it finished and its exit status or timeout")
        if self.state == "finished" and self.error is not None:
            raise ValueError("a finished run has no error; a run that went wrong is failed")
        if self.state == "failed" and self.error is None:
            raise ValueError("a failed run records its error")
        if self.state == "started" and (
            self.finished_at is not None
            or self.exit_code is not None
            or self.timed_out
            or self.stdout_digest is not None
            or self.stderr_digest is not None
            or self.error is not None
            or self.outputs
        ):
            raise ValueError("a started run has no result, error, or outputs yet")
        return self

    @property
    def repository(self) -> str:
        return self.plan.repository


def records_dir(repository: str) -> Path:
    return user_data_root() / "execution" / Path(*manifest._check_repository(repository).split("/"))


def record_path(repository: str, record_id: str) -> Path:
    if not _RECORD_ID.fullmatch(record_id):
        raise ValueError(f"not an execution record id: {record_id!r}")
    return records_dir(repository) / f"{record_id}.json"


def new_record_id() -> str:
    return manifest.new_run_id()


def write_record(record: ExecutionRecord, *, checkout: str | Path | None) -> Path:
    """Write ``record`` (atomic, 0600); refused when the data root lies inside ``checkout``."""
    path = record_path(record.repository, record.record_id)
    manifest.write_operator_record(path, record, checkout, what="execution record")
    return path


def load_record(repository: str, record_id: str, *, checkout: str | Path | None = None) -> ExecutionRecord | None:
    """The record, or None.

    A store inside the audited checkout is repository content and is not
    read. A file whose content names another record id or repository than
    the one asked for (copied or renamed into place) is not that record.
    """
    path = record_path(repository, record_id)
    if manifest._inside(path, checkout) or not path.is_file():
        return None
    try:
        record = ExecutionRecord.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        logger.warning("Ignoring unreadable execution record %s: %s", path, exc)
        return None
    if record.record_id != record_id or record.repository != repository:
        logger.warning(
            "Ignoring execution record %s: it names record %s for %s", path, record.record_id, record.repository
        )
        return None
    return record


def attach_outputs(
    repository: str,
    record_id: str,
    references: list[OutputReference],
    *,
    checkout: str | Path | None,
) -> ExecutionRecord:
    """Add references to outputs the plugin keeps. Core stores them as given and never reads the outputs.

    A reference is added once: the same name with another uri or digest is
    refused, so a record cannot be rewritten to point at different content.

    The read, merge, and write happen under ``<record_id>.lock`` beside the
    record, created exclusively: while another attach holds it, this one is
    refused (``RuntimeError``) and changes nothing, so no reference is lost.
    A process that dies while attaching leaves the lock behind, and attaching
    to that record stays refused until someone deletes the lock file, once
    no darnit process is attaching to that record.
    """
    path = record_path(repository, record_id)
    if manifest._inside(path, checkout):
        raise ValueError(f"refusing to update an execution record at {path}: it is inside the audited repository")
    lock = path.with_name(f"{record_id}.lock")
    try:
        lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise RuntimeError(
            f"execution record {record_id} is being updated by another process; if none is, delete {lock}"
        ) from exc
    os.close(fd)
    try:
        record = load_record(repository, record_id, checkout=checkout)
        if record is None:
            raise LookupError(f"no execution record {record_id} for {repository}")
        if record.state == "started":
            raise ValueError("outputs are attached after the run has ended")
        by_name = {ref.name: ref for ref in record.outputs}
        for ref in references:
            existing = by_name.get(ref.name)
            if existing is not None and existing != ref:
                raise ValueError(f"output {ref.name!r} is already recorded with another location or digest")
            by_name[ref.name] = ref
        updated = ExecutionRecord.model_validate(
            {**record.model_dump(), "outputs": [ref.model_dump() for ref in by_name.values()]}
        )
        write_record(updated, checkout=checkout)
        return updated
    finally:
        lock.unlink(missing_ok=True)


__all__ = [
    "ApprovalChannel",
    "ExecutionRecord",
    "OutputReference",
    "RecordState",
    "attach_outputs",
    "load_record",
    "new_record_id",
    "record_path",
    "records_dir",
    "write_record",
]
