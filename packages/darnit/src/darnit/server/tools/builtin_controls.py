"""The control set the built-in MCP tools report (#1054).

`audit` and `list_controls` report the controls of the framework the server was
started for, taken from that framework's own definition (its TOML merged with
operator configuration). The process-wide sieve control registry is never added:
it is keyed by control id and holds every control any earlier audit in the same
process registered (#442), so reading it made an audit of one framework evaluate
another framework's controls (#1054).
"""

from __future__ import annotations

from collections.abc import Iterable

from darnit.sieve.models import ControlSpec


def framework_control_set(controls: Iterable[ControlSpec]) -> list[ControlSpec]:
    """The framework's own controls, sorted by control id."""
    return sorted(controls, key=lambda c: c.control_id)


__all__ = ["framework_control_set"]
