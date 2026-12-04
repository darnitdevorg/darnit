"""Tests for OSPS-GV-04.01 collaborator review policy checks."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from darnit.cli import main


@pytest.mark.unit
def test_gv_04_01_does_not_fail_without_codeowners_when_policy_in_governance(tmp_path: Path, capsys) -> None:
    """Policy documented in GOVERNANCE.md should not fail just because CODEOWNERS is absent."""
    (tmp_path / "README.md").write_text("# Example\n")
    (tmp_path / "GOVERNANCE.md").write_text(
        "# Governance\n\n"
        "Collaborators must be reviewed and approved by existing maintainers "
        "before being granted escalated permissions.\n"
    )

    exit_code = main(
        [
            "audit",
            "-f",
            "openssf-baseline",
            "--include",
            "OSPS-GV-04.01",
            "-o",
            "json",
            "--no-fail",
            str(tmp_path),
        ]
    )
    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    result = report["results"][0]
    assert result["id"] == "OSPS-GV-04.01"
    assert result["status"] == "PENDING"
    assert result["sieve_phase"] == "llm"
    assert result["pending"]["kind"] == "llm_judgment"


@pytest.mark.unit
def test_gv_04_01_plain_words_policy_reaches_llm_eval(tmp_path: Path, capsys) -> None:
    """Plain-wording policy that misses the regex should not FAIL before llm_eval runs."""
    (tmp_path / "README.md").write_text("# Example\n")
    (tmp_path / "GOVERNANCE.md").write_text(
        "# Governance\n\n"
        "An existing committer nominates you, the others vote, and access is granted after a majority agrees.\n"
    )

    exit_code = main(
        [
            "audit",
            "-f",
            "openssf-baseline",
            "--include",
            "OSPS-GV-04.01",
            "-o",
            "json",
            "--no-fail",
            str(tmp_path),
        ]
    )
    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    result = report["results"][0]
    assert result["id"] == "OSPS-GV-04.01"
    assert result["status"] == "PENDING"
    assert result["sieve_phase"] == "llm"
    assert result["pending"]["kind"] == "llm_judgment"
