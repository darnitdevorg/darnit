"""Regression tests for dependency-update, governance, and community file discovery.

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
RELEASE_TEXT = "Verify the release author's identity with the published signing key."
SUPPORT_TEXT = "The support period for each release is twelve months."
EOL_TEXT = "We announce end of life six months before updates stop."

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


@pytest.mark.parametrize("directory", ["", ".github/", "docs/"], ids=["root", "github", "docs"])
@pytest.mark.parametrize(
    ("control_id", "filename", "text"),
    [
        ("OSPS-GV-03.01", "contributing.md", "Fork the repository and submit a pull request for review."),
        ("OSPS-DO-06.01", "contributing.rst", "We track approved dependencies from PyPI and update them weekly."),
        ("OSPS-DO-03.02", "contributing.md", RELEASE_TEXT),
        ("OSPS-DO-03.02", "security.rst", RELEASE_TEXT),
        ("OSPS-DO-04.01", "security.md", SUPPORT_TEXT),
        ("OSPS-DO-04.01", "support.rst", SUPPORT_TEXT),
        ("OSPS-DO-05.01", "contributing.md", EOL_TEXT),
        ("OSPS-DO-05.01", "security.md", EOL_TEXT),
        ("OSPS-DO-05.01", "support.rst", EOL_TEXT),
    ],
)
def test_lowercase_community_file_reaches_review(
    tmp_path: Path, directory: str, control_id: str, filename: str, text: str
) -> None:
    path = directory + filename
    _write(tmp_path, path, text)

    result = _verify(tmp_path, control_id, stop_on_llm=True)

    assert result.status == "PENDING", result.message
    assert result.evidence["llm_consultation"]["file_contents"][path] == text


@pytest.mark.parametrize("filename", ["contributing.rst", ".github/contributing.md"])
def test_lowercase_contributing_requires_test_instructions(tmp_path: Path, filename: str) -> None:
    _write(tmp_path, filename, "Please follow the code of conduct.")
    assert _verify(tmp_path, "OSPS-QA-06.02", stop_on_llm=True).status == "FAIL"

    text = "Run the tests with pytest before opening a pull request."
    _write(tmp_path, filename, text)
    result = _verify(tmp_path, "OSPS-QA-06.02", stop_on_llm=True)

    assert result.status == "PENDING", result.message
    assert result.evidence["llm_consultation"]["file_contents"][filename] == text
