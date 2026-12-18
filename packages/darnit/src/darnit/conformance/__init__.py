"""Conformance contract for darnit consumers (#390).

A coding agent with a darnit skill, the MCP audit tool, and the harness all
report per-control results. This package is the stable, typed statement of
that shape (:class:`ControlResult`) and of the report a conformance run
produces (:class:`ConformanceReport`). See framework-design.md section 10.6.
"""

from darnit.conformance.models import (
    CONTRACT_VERSION,
    ConformanceReport,
    ControlDrift,
    ControlResult,
    FixtureOutcome,
    contract_errors,
)

__all__ = [
    "CONTRACT_VERSION",
    "ConformanceReport",
    "ControlDrift",
    "ControlResult",
    "FixtureOutcome",
    "contract_errors",
]
