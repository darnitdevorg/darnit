"""Unit tests for CODEOWNERS owner validation in remediation templates (#1165)."""

from __future__ import annotations

from pathlib import Path

import pytest

import darnit_baseline
from darnit.config.merger import load_framework_config
from darnit.remediation.executor import RemediationExecutor, TemplateRenderError, _check_structured


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("CODEOWNERS", "# header\n* @alice\n"),
        (".github/CODEOWNERS", "* @alice @bob\n"),
        (r".github\CODEOWNERS", "* @johndoe_octo\n"),
        ("docs/CODEOWNERS", "* @my-org/maintainers\n"),
        ("CODEOWNERS", "* alice@example.com\n"),
        ("CODEOWNERS", "* @alice @org/team_1 alice+dev@sub.example.co.uk\n"),
        ("CODEOWNERS", "*.js @js-owner #This is an inline comment.\n"),
        ("CODEOWNERS", "* @alice @bob # team leads\n"),
        ("CODEOWNERS", r"docs/my\ file.md @alice # inline comment" + "\n"),
    ],
)
def test_check_structured_accepts_valid_codeowners(path: str, content: str) -> None:
    _check_structured("codeowners_template", path, content)


@pytest.mark.parametrize(
    ("content", "expected_bad"),
    [
        ("* alice\n", "'alice'"),
        ("* Alice Smith\n", "'Alice', 'Smith'"),
        ("* test <test@example.invalid>\n", "'test', '<test@example.invalid>'"),
        ("* MAINTAINERS.md\n", "'MAINTAINERS.md'"),
        ("* @alice, @bob\n", "'@alice,'"),
        ("* alice@example.com,\n", "'alice@example.com,'"),
        ("* (alice@example.com)\n", "'(alice@example.com)'"),
        ("* .alice@example.com\n", "'.alice@example.com'"),
        ("* alice..bob@example.com\n", "'alice..bob@example.com'"),
        ("* @alice bad-owner # inline comment\n", "'bad-owner'"),
        ("* @alice Alice\n", "'Alice'"),
        ("* @foo--bar\n", "'@foo--bar'"),
        ("* @org/\n", "'@org/'"),
        ("* @-alice\n", "'@-alice'"),
        ("* @_alice\n", "'@_alice'"),
        ("* @alice_\n", "'@alice_'"),
    ],
)
def test_check_structured_rejects_invalid_codeowners_owners(content: str, expected_bad: str) -> None:
    with pytest.raises(TemplateRenderError) as exc_info:
        _check_structured("codeowners_template", "CODEOWNERS", content)
    assert expected_bad in str(exc_info.value)


def test_check_structured_rejects_codeowners_without_any_owners() -> None:
    with pytest.raises(TemplateRenderError, match="no valid CODEOWNERS owners"):
        _check_structured("codeowners_template", "CODEOWNERS", "# comment only\n* \n")
    with pytest.raises(TemplateRenderError, match="no valid CODEOWNERS owners"):
        _check_structured("codeowners_template", "CODEOWNERS", "* # inline comment without owners\n")


@pytest.mark.parametrize(
    "bad_maintainers",
    [
        ["alice"],
        ["Alice Smith"],
        ["test <test@example.invalid>"],
        ["MAINTAINERS.md"],
        [""],
    ],
)
def test_osps_gv_04_01_rejects_invalid_maintainers_without_writing(tmp_path: Path, bad_maintainers: list[str]) -> None:
    fw_path = Path(darnit_baseline.__file__).parent / "openssf-baseline.toml"
    fw = load_framework_config(fw_path)
    ctrl = fw.controls["OSPS-GV-04.01"]
    assert ctrl.remediation is not None

    executor = RemediationExecutor(
        local_path=str(tmp_path),
        owner="example-org",
        repo="demo-repo",
        templates=fw.templates,
        framework_path=str(fw_path),
        context_values={"maintainers": bad_maintainers},
    )

    for dry_run in (True, False):
        result = executor.execute("OSPS-GV-04.01", ctrl.remediation, dry_run=dry_run)
        assert result.success is False
        assert "template_error" in result.details
        assert not (tmp_path / "CODEOWNERS").exists()


@pytest.mark.parametrize(
    ("valid_maintainers", "expected_line"),
    [
        (["@alice"], "* @alice"),
        (["@alice", "@bob"], "* @alice @bob"),
        (["@org/maintainers"], "* @org/maintainers"),
        (["alice@example.com"], "* alice@example.com"),
    ],
)
def test_osps_gv_04_01_accepts_valid_codeowners_maintainers(
    tmp_path: Path, valid_maintainers: list[str], expected_line: str
) -> None:
    fw_path = Path(darnit_baseline.__file__).parent / "openssf-baseline.toml"
    fw = load_framework_config(fw_path)
    ctrl = fw.controls["OSPS-GV-04.01"]
    assert ctrl.remediation is not None

    executor = RemediationExecutor(
        local_path=str(tmp_path),
        owner="example-org",
        repo="demo-repo",
        templates=fw.templates,
        framework_path=str(fw_path),
        context_values={"maintainers": valid_maintainers},
    )

    result = executor.execute("OSPS-GV-04.01", ctrl.remediation, dry_run=True)
    assert result.success is True
    assert result.plan and result.plan[0].file_changes
    rendered = result.plan[0].file_changes[0].content or ""
    assert expected_line in rendered.splitlines()


def test_maintainers_md_still_allows_plain_names(tmp_path: Path) -> None:
    fw_path = Path(darnit_baseline.__file__).parent / "openssf-baseline.toml"
    fw = load_framework_config(fw_path)
    ctrl = fw.controls["OSPS-GV-01.02"]
    assert ctrl.remediation is not None

    executor = RemediationExecutor(
        local_path=str(tmp_path),
        owner="example-org",
        repo="demo-repo",
        templates=fw.templates,
        framework_path=str(fw_path),
        context_values={"maintainers": ["Alice Smith"]},
    )

    result = executor.execute("OSPS-GV-01.02", ctrl.remediation, dry_run=True)
    assert result.success is True
