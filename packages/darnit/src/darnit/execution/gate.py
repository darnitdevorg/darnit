"""The single gate in front of running the audited project's own code (#824; framework-design 16).

A plugin describes what it wants to run as an :class:`ExecutionRequest` and
calls :func:`run_execution`. The gate:

1. plans: resolves the commit with hardened git reads, binds request,
   repository, and commit into an :class:`ExecutionPlan` digest (nothing runs);
2. decides under the operator's ``[execution]`` policy, read only from
   operator configuration (feature 040): ``manual`` runs nothing; ``auto``
   (containers only) runs and records that the policy approved; ``prompt``
   runs only when an approver on the ``terminal`` channel says yes to this
   exact plan. A digest the caller merely holds approves nothing, and no
   approval of one plan covers another, so host execution, which has no
   ``auto``, is never approved in a batch;
3. writes an operator-side record (``started``) before anything runs;
4. prepares: exports the commit's files from verified git objects into a
   fresh directory outside the checkout, running nothing the repository
   controls (git_objects);
5. runs the plan with the runner for its target, passing exactly the
   request's environment, and records the exit status and output digests.

Every failure before the run leaves the code unrun. The runner's outputs go
back to the caller, which keeps them; the record stores only their digests.

One authorized snapshot. The plan is serialized once, right after planning,
and never shared. The approver, the record, the runner, and the caller each
get their own copy of that snapshot, so none of them can change what another
sees, and the copies given to the record and the runner are checked against
the approved digest just before use. An approver whose copy changed while it
was being shown has not approved this plan.

Trust boundary. The caller (plugin code, or a darnit driver) is trusted
in-process code, and it chooses the approver and the runner. An approver's
``channel`` is that code's declaration, not proof that a person answered:
the gate's guarantees hold against the audited repository and against MCP
clients, neither of which can supply an approver, a plan, or an approval.
In production the terminal approver is darnit's ``TerminalApprover``.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, model_validator

from darnit.core.logging import get_logger
from darnit.execution import git_objects
from darnit.execution.describe import approval_reasons
from darnit.execution.model import ExecutionPlan, ExecutionRequest
from darnit.execution.record import (
    ApprovalChannel,
    ExecutionRecord,
    new_record_id,
    write_record,
)
from darnit.remediation import manifest
from darnit.remediation.plan import Approval, ErrorInfo, content_digest, digest
from darnit.remediation.platform.policy import ResolvedPolicy

logger = get_logger("execution.gate")

ExecutionOutcomeKind = Literal["executed", "needs_approval", "manual", "stale", "refused", "error"]


class ExecutionRefused(RuntimeError):
    """The request cannot be planned or prepared safely; nothing runs."""


@dataclass(frozen=True)
class RunnerResult:
    exit_code: int | None
    timed_out: bool = False
    stdout: bytes = b""
    stderr: bytes = b""


class Runner(Protocol):
    """Runs an approved plan's command in the exported files. ``kind`` is the target it runs (``host`` or ``container``).

    A runner MUST pass the child exactly ``env`` (nothing inherited), MUST
    NOT write to the checkout, and returns the result; it does not record.
    """

    kind: str

    def run(
        self,
        plan: ExecutionPlan,
        *,
        root: Path,
        workdir: Path,
        env: Mapping[str, str],
        timeout_s: int,
        output_dir: Path | None,
    ) -> RunnerResult: ...


class ExecutionApprover(Protocol):
    """Asks a person to approve one plan. ``channel`` must be ``terminal`` for a ``prompt`` approval to count.

    ``channel`` is a declaration by the trusted code that supplies the
    approver, not proof that a person answered (see the module docstring).
    """

    channel: str

    def approve_execution(self, plan: ExecutionPlan, reasons: Sequence[str]) -> bool: ...


class ExecutionOutcome(BaseModel):
    """What the gate did with one request. ``stdout``/``stderr`` are returned to the caller and never stored by core."""

    model_config = ConfigDict(extra="forbid")

    kind: ExecutionOutcomeKind
    plan: ExecutionPlan | None = None
    reason: str | None = None
    approval: Approval | None = None
    channel: ApprovalChannel | None = None
    record_id: str | None = None
    exit_code: int | None = None
    timed_out: bool = False
    stdout: bytes = b""
    stderr: bytes = b""
    error: ErrorInfo | None = None

    @model_validator(mode="after")
    def _consistent(self) -> ExecutionOutcome:
        if self.kind == "executed" and (self.plan is None or self.approval is None or self.record_id is None):
            raise ValueError("an executed outcome names its plan, approval, and record")
        if self.kind == "error" and self.error is None:
            raise ValueError("an error outcome needs an error class and cause")
        if self.kind in ("needs_approval", "manual", "stale") and self.plan is None:
            raise ValueError(f"a {self.kind} outcome shows the plan")
        if self.kind != "executed" and self.kind != "error" and (self.approval is not None or self.record_id):
            raise ValueError(f"a {self.kind} outcome ran nothing and has no approval or record")
        return self


def plan_execution(request: ExecutionRequest, *, checkout: str | Path, repository: str) -> ExecutionPlan:
    """Bind ``request`` to ``repository`` and the commit it runs; reads refs only, runs nothing.

    Raises:
        ExecutionRefused: the checkout has no such commit, or git cannot be read safely.
    """
    try:
        commit = git_objects.resolve_commit(checkout, request.commit)
    except git_objects.GitObjectError as exc:
        raise ExecutionRefused(str(exc)) from exc
    try:
        # Built from a dump: the plan shares no list or dict with the caller's request.
        return ExecutionPlan(repository=repository, commit=commit, request=request.model_dump())
    except ValueError as exc:
        raise ExecutionRefused(str(exc)) from exc


def _digest_now(plan: ExecutionPlan) -> str:
    """The digest of ``plan`` as it is now, whatever its stored digest says."""
    return digest(plan.model_dump(mode="json", exclude={"digest"}))


class _IntegrityError(RuntimeError):
    """A copy of the approved plan no longer matches the approved digest."""


def _output_dir_problem(output_dir: Path | None, checkout: str | Path) -> tuple[str | None, Path | None]:
    """Why ``output_dir`` cannot be the run's one writable directory (or None), and the resolved path checked.

    It must exist, be empty, and be disjoint from the checkout: neither
    inside it nor containing it (a writable ancestor would expose the
    checkout's ``.git``), compared as written and once links are resolved.
    The resolved path is what the runner gets, so it is not resolved again.
    """
    if output_dir is None:
        return None, None
    try:
        written, resolved = Path(os.path.abspath(output_dir)), git_objects._resolve(output_dir, strict=True)
        roots = (Path(os.path.abspath(checkout)), git_objects._resolve(Path(checkout), strict=False))
        if not resolved.is_dir():
            return "output_dir must be an existing directory", None
        for path in (written, resolved):
            for root in roots:
                if path.is_relative_to(root):
                    return "output_dir must be outside the checkout", None
                if root.is_relative_to(path):
                    return "output_dir must not contain the checkout", None
        if any(resolved.iterdir()):
            return "output_dir must be empty", None
    except OSError as exc:
        return f"output_dir cannot be checked: {exc}", None
    return None, resolved


def _approve(
    fresh: Callable[[], ExecutionPlan], policy: ResolvedPolicy, approver: ExecutionApprover | None
) -> tuple[Literal["prompt", "auto"], ApprovalChannel] | ExecutionOutcome:
    """The policy mode and channel that approve the snapshot, or the outcome when nothing approves it."""
    plan = fresh()
    mode = policy.execution.host if plan.kind == "host" else policy.execution.container
    if mode == "manual":
        return ExecutionOutcome(kind="manual", plan=plan, reason=f"the {plan.kind} execution policy is manual")
    if mode == "auto":
        if plan.kind != "container":
            return ExecutionOutcome(kind="refused", plan=plan, reason="host execution has no auto policy")
        return "auto", "policy_auto"
    if mode != "prompt":
        return ExecutionOutcome(kind="refused", plan=plan, reason=f"unknown execution policy {mode!r}")
    if approver is None or getattr(approver, "channel", None) != "terminal":
        return ExecutionOutcome(
            kind="needs_approval",
            plan=plan,
            reason="a person must approve this plan's digest at a terminal",
        )
    shown = fresh()
    try:
        answer = approver.approve_execution(shown, approval_reasons(shown))
    except Exception as exc:  # an approver that fails has not approved
        logger.warning("Execution approver failed; treating as a refusal: %s", exc)
        answer = False
    if answer is not True:
        return ExecutionOutcome(kind="needs_approval", plan=plan, reason="the person did not approve this plan")
    if shown.digest != plan.digest or _digest_now(shown) != plan.digest:
        return ExecutionOutcome(
            kind="refused", plan=plan, reason="the plan shown changed during approval, so it was not approved"
        )
    return "prompt", "terminal"


def _discard(scratch: Path) -> None:
    """Remove the exported files; a failure is logged and never stops the record from being written."""
    try:
        shutil.rmtree(scratch)
    except OSError as exc:
        logger.warning("Could not remove the exported files at %s: %s", scratch, exc)


def _error(plan: ExecutionPlan | None, cause: str, error_class: str = "crashed", **extra) -> ExecutionOutcome:
    return ExecutionOutcome(
        kind="error", plan=plan, reason=cause, error=ErrorInfo(error_class=error_class, cause=cause), **extra
    )


def run_execution(
    request: ExecutionRequest,
    *,
    checkout: str | Path,
    repository: str,
    policy: ResolvedPolicy,
    runner: Runner,
    approver: ExecutionApprover | None = None,
    expected_digest: str | None = None,
    output_dir: str | Path | None = None,
    now: Callable[[], datetime] | None = None,
) -> ExecutionOutcome:
    """Plan ``request``, decide under ``policy``, and run it only when approved (framework-design 16.3).

    ``expected_digest`` is the digest a person was shown earlier. It approves
    nothing; when it differs from the plan made now, the outcome is ``stale``
    and nothing runs. ``output_dir`` is optional; without it the runner gets
    none. When given, it is owned by the caller and is the only place besides
    the exported files the runner may write. It must be an existing, empty
    directory that neither lies in the checkout nor contains it; that is
    checked before anyone is asked and again just before the run, and the
    runner gets the path that last check resolved. The caller owns it, so a
    change between the last check and the runner starting is not prevented.
    """
    clock = now or (lambda: datetime.now(UTC))
    try:
        planned = plan_execution(request, checkout=checkout, repository=repository)
    except ExecutionRefused as exc:
        return ExecutionOutcome(kind="refused", reason=str(exc))
    snapshot = planned.model_dump_json()  # the one authorized snapshot; never shared

    def fresh() -> ExecutionPlan:
        return ExecutionPlan.model_validate_json(snapshot)

    def verified(approved_digest: str) -> ExecutionPlan:
        copy = fresh()
        if copy.digest != approved_digest or _digest_now(copy) != approved_digest:
            raise _IntegrityError("the plan no longer matches the approved digest")
        return copy

    plan = fresh()
    if expected_digest is not None and expected_digest != plan.digest:
        return ExecutionOutcome(kind="stale", plan=fresh(), reason="the plan changed since it was shown")
    if getattr(runner, "kind", None) != plan.kind:
        return ExecutionOutcome(kind="refused", plan=fresh(), reason=f"no {plan.kind} runner was given")
    out = Path(output_dir) if output_dir is not None else None
    problem, _ = _output_dir_problem(out, checkout)
    if problem:
        return ExecutionOutcome(kind="refused", plan=fresh(), reason=problem)

    decided = _approve(fresh, policy, approver)
    if isinstance(decided, ExecutionOutcome):
        return decided
    mode, channel = decided
    approval = Approval(digest=plan.digest, approved_by=policy.operator, approved_at=clock())
    try:
        record = ExecutionRecord(
            record_id=new_record_id(),
            plan=verified(approval.digest),
            policy_mode=mode,
            channel=channel,
            approval=approval,
            operator_config_digest=policy.operator_config_digest,
            state="started",
            started_at=clock(),
        )
    except _IntegrityError as exc:
        return _error(fresh(), f"integrity: {exc}, so nothing ran")
    try:
        write_record(record, checkout=checkout)
    except (OSError, ValueError) as exc:
        return _error(fresh(), f"the execution record could not be written, so nothing ran: {exc}")
    approved = {"approval": approval, "channel": channel, "record_id": record.record_id}

    def failed(cause: str, error_class: str = "crashed") -> ExecutionOutcome:
        info = ErrorInfo(error_class=error_class, cause=cause)
        try:
            write_record(
                ExecutionRecord.model_validate(
                    {**record.model_dump(), "state": "failed", "finished_at": clock(), "error": info.model_dump()}
                ),
                checkout=checkout,
            )
        except (OSError, ValueError) as exc:
            logger.error("Execution record %s could not be updated: %s", record.record_id, exc)
            cause = f"{cause} (the execution record could not be updated and still reads started)"
        return _error(fresh(), cause, error_class, **approved)

    try:
        scratch = Path(tempfile.mkdtemp(prefix="darnit-exec-"))
    except OSError as exc:
        return failed(f"no directory could be made for the commit's files, so nothing ran: {exc}")
    try:
        root = scratch / "tree"
        try:
            root.mkdir()
        except OSError as exc:
            return failed(f"no directory could be made for the commit's files, so nothing ran: {exc}")
        if manifest._inside(root, checkout):
            return failed("the export directory would be inside the checkout, so nothing ran")
        try:
            git_objects.export_commit(checkout, plan.commit, root)
        except git_objects.GitObjectError as exc:
            return failed(f"the commit's files could not be prepared safely, so nothing ran: {exc}")
        workdir = root / plan.request.workdir
        if not workdir.is_dir() or not workdir.resolve().is_relative_to(root.resolve()):
            return failed(f"working directory {plan.request.workdir!r} is not a directory in the commit")
        problem, checked_out = _output_dir_problem(out, checkout)
        if problem:
            return failed(f"{problem} when the run was about to start, so nothing ran")
        try:
            to_run = verified(approval.digest)
        except _IntegrityError as exc:
            return failed(f"integrity: {exc}, so nothing ran")
        try:
            result = runner.run(
                to_run,
                root=root,
                workdir=workdir,
                env=dict(to_run.request.env),
                timeout_s=to_run.request.timeout_s,
                output_dir=checked_out,
            )
        except Exception as exc:  # the runner did not complete; record it
            return failed(f"the runner failed: {exc}")
    finally:
        _discard(scratch)
    if not isinstance(result, RunnerResult) or (result.exit_code is None and not result.timed_out):
        return failed("the runner returned no exit status")

    try:
        finished = ExecutionRecord.model_validate(
            {
                **record.model_dump(),
                "state": "finished",
                "finished_at": clock(),
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "stdout_digest": content_digest(result.stdout),
                "stderr_digest": content_digest(result.stderr),
            }
        )
        write_record(finished, checkout=checkout)
    except (OSError, ValueError) as exc:
        return _error(
            fresh(),
            f"the code ran, but its record could not be updated (it still reads started): {exc}",
            exit_code=result.exit_code,
            timed_out=result.timed_out,
            stdout=result.stdout,
            stderr=result.stderr,
            **approved,
        )
    return ExecutionOutcome(
        kind="executed",
        plan=fresh(),
        exit_code=result.exit_code,
        timed_out=result.timed_out,
        stdout=result.stdout,
        stderr=result.stderr,
        **approved,
    )


__all__ = [
    "ExecutionApprover",
    "ExecutionOutcome",
    "ExecutionOutcomeKind",
    "ExecutionRefused",
    "Runner",
    "RunnerResult",
    "plan_execution",
    "run_execution",
]
