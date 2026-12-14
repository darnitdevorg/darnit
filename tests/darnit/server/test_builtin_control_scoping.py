"""The built-in MCP tools audit one framework's controls, never another's (#1054).

The sieve control registry is process-wide and keyed by control id, so in a
long-lived server it holds every control an earlier audit registered (#442).
The built-in tools merged that registry into the audited framework's controls,
so an audit of one framework evaluated another framework's controls.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from darnit.config import load_controls_from_effective, load_effective_config_by_name
from darnit.core.discovery import discover_implementations
from darnit.server.tools.builtin_audit import builtin_audit
from darnit.server.tools.builtin_list import builtin_list_controls
from darnit.sieve.registry import get_control_registry
from darnit.tools.audit import run_sieve_audit


def _framework_control_ids(framework_name: str) -> list[str]:
    config = load_effective_config_by_name(framework_name)
    return sorted(c.control_id for c in load_controls_from_effective(config))


def _listed_ids(raw: str) -> list[str]:
    data = json.loads(raw)
    return [control["id"] for level in data if level.startswith("level_") for control in data[level]["controls"]]


async def _community_spec_audit(path: Path) -> None:
    """The community-spec audit a long-lived server ran earlier in this process.

    It goes through the canonical pipeline without a pre-loaded control list, so
    it registers community-spec's controls in the process-wide registry.
    """
    run_sieve_audit(
        "",
        "",
        str(path),
        default_branch="main",
        level=3,
        framework_name="community-spec",
        stop_on_llm=True,
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_list_controls_reports_only_the_selected_framework(tmp_path: Path) -> None:
    expected = _framework_control_ids("openssf-baseline")
    await _community_spec_audit(tmp_path)
    assert get_control_registry().has("CSL-01.01"), "the earlier audit registered community-spec's controls"

    raw = await builtin_list_controls(_framework_name="openssf-baseline")

    assert sorted(_listed_ids(raw)) == expected
    assert json.loads(raw)["total"] == len(expected)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_audit_evaluates_only_the_selected_framework(tmp_path: Path) -> None:
    expected = _framework_control_ids("openssf-baseline")
    await _community_spec_audit(tmp_path)
    assert get_control_registry().has("CSL-01.01"), "the earlier audit registered community-spec's controls"

    report = json.loads(
        await builtin_audit(
            local_path=str(tmp_path),
            level=3,
            output_format="json",
            _framework_name="openssf-baseline",
        )
    )

    assert sorted(result["id"] for result in report["results"]) == expected


@pytest.mark.unit
def test_every_installed_framework_defines_its_controls_in_its_own_toml() -> None:
    """Guard the premise of the fix: no framework depends on the registry for controls."""
    for framework_name in sorted(discover_implementations()):
        assert _framework_control_ids(framework_name), f"{framework_name} defines no controls in its own TOML"
