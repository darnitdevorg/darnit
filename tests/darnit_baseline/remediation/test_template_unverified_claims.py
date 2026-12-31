"""Regression tests ensuring baseline remediation templates do not assert unverified claims (#1487)."""

from __future__ import annotations

from pathlib import Path

import pytest

from darnit.config.merger import load_framework_by_name, resolve_framework_path
from darnit.remediation.executor import RemediationExecutor


def _render(template_name: str, tmp_path: Path, scan_values: dict | None = None) -> str:
    fw_path = resolve_framework_path("openssf-baseline")
    assert fw_path is not None
    fw = load_framework_by_name("openssf-baseline")
    executor = RemediationExecutor(
        local_path=str(tmp_path),
        owner="example-org",
        repo="example-repo",
        templates=fw.templates,
        scan_values=scan_values or {},
        framework_path=str(fw_path),
    )
    raw = executor._get_template_content(template_name)
    assert raw is not None
    return executor._substitute(raw, "TEST-01", template_name)


@pytest.mark.unit
def test_architecture_template_has_no_unverified_validation_claims(tmp_path: Path) -> None:
    rendered = _render("architecture_template", tmp_path)
    assert "All user input is validated at the API layer" not in rendered
    assert "TODO:" in rendered


@pytest.mark.unit
def test_dependency_management_template_without_config_uses_todos(tmp_path: Path) -> None:
    rendered = _render("dependency_management_template", tmp_path)
    assert "Dependencies are regularly updated" not in rendered
    assert "within 48 hours for critical" not in rendered
    assert "Reviewed and applied monthly" not in rendered
    assert "TODO:" in rendered


@pytest.mark.unit
def test_dependency_management_template_with_config_links_tool(tmp_path: Path) -> None:
    rendered = _render(
        "dependency_management_template",
        tmp_path,
        scan_values={"dependency_config_path": ".github/dependabot.yml", "dependency_tool": "Dependabot"},
    )
    assert "Dependabot" in rendered
    assert "../.github/dependabot.yml" in rendered


@pytest.mark.unit
def test_support_template_has_no_unverified_eol_notice_promise(tmp_path: Path) -> None:
    rendered = _render("support_template", tmp_path)
    assert "minimum of 30 days notice" not in rendered
    assert "TODO:" in rendered


@pytest.mark.unit
def test_contributing_template_gates_code_of_conduct_on_scan(tmp_path: Path) -> None:
    without_coc = _render("contributing_standard", tmp_path)
    assert "Please read and follow our" not in without_coc
    assert "TODO: No CODE_OF_CONDUCT.md was found" in without_coc

    with_coc = _render(
        "contributing_standard",
        tmp_path,
        scan_values={"code_of_conduct_link": "[Code of Conduct](CODE_OF_CONDUCT.md)"},
    )
    assert "[Code of Conduct](CODE_OF_CONDUCT.md)" in with_coc
    assert "TODO: No CODE_OF_CONDUCT.md was found" not in with_coc
