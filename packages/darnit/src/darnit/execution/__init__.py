"""Approval gate for running the audited project's own code (#824; framework-design 16).

Plugins describe a run as an :class:`ExecutionRequest` and call
:func:`run_execution`; nothing else in core runs project code on a plugin's
behalf. See :mod:`darnit.execution.gate` for the order of checks.
"""

from darnit.execution.describe import approval_reasons, describe_execution_plan
from darnit.execution.gate import (
    ExecutionApprover,
    ExecutionOutcome,
    ExecutionOutcomeKind,
    ExecutionRefused,
    Runner,
    RunnerResult,
    plan_execution,
    run_execution,
)
from darnit.execution.model import (
    MAX_TIMEOUT_S,
    PROFILE,
    ContainerTarget,
    ExecutionPlan,
    ExecutionRequest,
    HostTarget,
)
from darnit.execution.record import (
    ExecutionRecord,
    OutputReference,
    attach_outputs,
    load_record,
)

__all__ = [
    "MAX_TIMEOUT_S",
    "PROFILE",
    "ContainerTarget",
    "ExecutionApprover",
    "ExecutionOutcome",
    "ExecutionOutcomeKind",
    "ExecutionPlan",
    "ExecutionRecord",
    "ExecutionRefused",
    "ExecutionRequest",
    "HostTarget",
    "OutputReference",
    "Runner",
    "RunnerResult",
    "approval_reasons",
    "attach_outputs",
    "describe_execution_plan",
    "load_record",
    "plan_execution",
    "run_execution",
]
