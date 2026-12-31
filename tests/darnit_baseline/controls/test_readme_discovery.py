"""Regression tests for README discovery.

OSPS-DO-01.01 did not list `Readme.md`, so expressjs/express and other
projects with that spelling failed for having no README, and remediation
added a second `README.md` next to the real one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from darnit.sieve.models import CheckContext
from darnit.sieve.orchestrator import SieveOrchestrator

CONTROL_ID = "OSPS-DO-01.01"


@pytest.mark.parametrize("filename", ["README.md", "README.rst", "README.txt", "README", "readme.md", "Readme.md"])
def test_readme_filename_variants_found(tmp_path: Path, filename: str) -> None:
    """Finding the file is evidence, not a verdict, so this asserts discovery (not FAIL, and the file recorded)."""
    from darnit.config.control_loader import control_from_framework
    from darnit.config.merger import load_framework_by_name

    (tmp_path / filename).write_text("# Demo\n\n" + "What the project does and how to use it. " * 10, encoding="utf-8")
    config = load_framework_by_name("openssf-baseline")
    control = control_from_framework(CONTROL_ID, config.controls[CONTROL_ID])
    context = CheckContext(
        owner="test", repo="test-repo", local_path=str(tmp_path), default_branch="main", control_id=CONTROL_ID
    )

    result = SieveOrchestrator(stop_on_llm=False).verify(control, context)

    assert result.status != "FAIL", f"{CONTROL_ID} failed on {filename}: {result.message}"
    assert result.evidence["relative_path"] == filename
