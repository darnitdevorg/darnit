"""Regression tests for dependency-update and governance file discovery.

OSPS-VM-05.03 and OSPS-GV-01.01 looked for their file in fewer places than
the remediation scanner, so a repository with a Renovate config in
.github/renovate.json, or code owners in docs/CODEOWNERS, got FAIL from
file_exists even though the file was there.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from darnit.sieve.models import CheckContext, ControlSpec
from darnit.sieve.orchestrator import SieveOrchestrator

RENOVATE_TEXT = '{"extends": ["config:recommended"]}\n'
OWNERS_TEXT = "* @alice\n"

RENOVATE_FILENAMES = (
    "renovate.json",
    "renovate.json5",
    ".github/renovate.json",
    ".github/renovate.json5",
    ".renovaterc",
    ".renovaterc.json",
    ".renovaterc.json5",
)

GOVERNANCE_FILENAMES = (
    "MAINTAINERS.md",
    "MAINTAINERS",
    "docs/MAINTAINERS.md",
    ".github/MAINTAINERS.md",
    "CODEOWNERS",
    ".github/CODEOWNERS",
    "docs/CODEOWNERS",
)

MISSING_MESSAGE = "None of the required files found"


def _load_control(control_id: str) -> ControlSpec:
    from darnit.config.control_loader import control_from_framework
    from darnit.config.merger import load_framework_by_name

    config = load_framework_by_name("openssf-baseline")
    return control_from_framework(control_id, config.controls[control_id])


def _verify(repo: Path, control_id: str, *, stop_on_llm: bool = False):
    ctx = CheckContext(
        owner="test",
        repo="test-repo",
        local_path=str(repo),
        default_branch="main",
        control_id=control_id,
    )
    return SieveOrchestrator(stop_on_llm=stop_on_llm).verify(_load_control(control_id), ctx)


def _write(repo: Path, filename: str, text: str) -> None:
    path = repo / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("filename", RENOVATE_FILENAMES)
def test_vm_05_03_finds_renovate_config(tmp_path: Path, filename: str) -> None:
    _write(tmp_path, filename, RENOVATE_TEXT)

    result = _verify(tmp_path, "OSPS-VM-05.03")

    assert MISSING_MESSAGE not in (result.message or "")
    assert result.status != "FAIL", f"OSPS-VM-05.03 failed on {filename}: {result.message}"


@pytest.mark.parametrize("filename", GOVERNANCE_FILENAMES)
def test_gv_01_01_finds_maintainers_or_codeowners(tmp_path: Path, filename: str) -> None:
    _write(tmp_path, filename, OWNERS_TEXT)

    result = _verify(tmp_path, "OSPS-GV-01.01")

    assert MISSING_MESSAGE not in (result.message or "")
    assert result.status != "FAIL", f"OSPS-GV-01.01 failed on {filename}: {result.message}"


@pytest.mark.parametrize("control_id", ["OSPS-VM-05.03", "OSPS-GV-01.01"])
def test_still_fails_when_no_file_exists(tmp_path: Path, control_id: str) -> None:
    result = _verify(tmp_path, control_id)

    assert result.status == "FAIL"
    assert MISSING_MESSAGE in (result.message or "")


def test_vm_05_03_reads_the_extends_key_of_a_json5_config(tmp_path: Path) -> None:
    # JSON5 lets a Renovate config leave its keys unquoted
    _write(tmp_path, "renovate.json5", "{\n  // see docs\n  extends: ['config:recommended'],\n}\n")

    result = _verify(tmp_path, "OSPS-VM-05.03")

    assert "Pattern not found" not in (result.message or "")
    assert result.status != "FAIL"


@pytest.mark.parametrize("filename", ["docs/CODEOWNERS", ".github/CODEOWNERS", "docs/MAINTAINERS.md"])
def test_gv_01_01_asks_the_model_about_the_file_it_found(tmp_path: Path, filename: str) -> None:
    _write(tmp_path, filename, OWNERS_TEXT)
    _write(tmp_path, "README.md", "# demo\n")

    result = _verify(tmp_path, "OSPS-GV-01.01", stop_on_llm=True)

    assert result.status == "PENDING", result.message
    judged = list(result.evidence["llm_consultation"]["file_contents"])
    assert judged[0] == filename
    assert "README.md" in judged
