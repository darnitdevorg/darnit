"""The text a person reads before approving an execution (framework-design 16.3).

Every value comes from the plan and is shown in full, each string as a JSON
string literal (ASCII only, control characters and non-ASCII escaped), so a
command, path, or environment value cannot drive the terminal or hide an
argument.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from darnit.execution.model import ExecutionPlan


def _q(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def approval_reasons(plan: ExecutionPlan) -> list[str]:
    """Why ``plan`` needs a person's approval, in words shown with it."""
    target = plan.request.target
    if target.kind == "host":
        return [
            "it runs the audited project's code on this machine, with your user's privileges and access to your files"
        ]
    reasons = [f"it runs the audited project's code in container image {target.image}"]
    if target.network == "default":
        reasons.append("the code can reach the network")
    return reasons


def describe_execution_plan(plan: ExecutionPlan, reasons: Sequence[str] = ()) -> list[str]:
    request = plan.request
    target = request.target
    lines = [f"Run the audited project's code, requested by {_q(request.requested_by)}"]
    lines += [f"  Needs approval: {_q(reason)[1:-1]}" for reason in reasons]
    lines.append(f"  Repository: {_q(plan.repository)}")
    lines.append(f"  Commit: {plan.commit} (files are exported from this commit; the working tree is not used)")
    if target.kind == "host":
        lines.append("  Where: this machine (host), not isolated")
    else:
        lines.append(f"  Where: container {_q(target.image)}")
        lines.append(f"  Network: {'none' if target.network == 'none' else 'default (the code can reach the network)'}")
    lines.append(f"  Working directory: {_q(request.workdir)}")
    lines.append(f"  Command ({len(request.argv)} arguments):")
    lines += [f"    [{i}] {_q(arg)}" for i, arg in enumerate(request.argv)]
    if request.env:
        lines.append("  Environment (nothing else is passed):")
        lines += [f"    {name}={_q(value)}" for name, value in sorted(request.env.items())]
    else:
        lines.append("  Environment: empty (nothing is passed from this process)")
    lines.append(f"  Timeout: {request.timeout_s} s")
    lines.append(f"  Digest: {plan.digest}")
    return lines


__all__ = ["approval_reasons", "describe_execution_plan"]
