"""OSPS-QA-02.01 finds every manifest darnit's own detection knows.

``detect_package_manager_support`` took ``composer.json`` as proof that a package
manager is in use, so the control applied, and then it concluded FAIL because its
file list did not name ``composer.json``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from darnit.config.control_loader import control_from_framework
from darnit.config.merger import load_framework_by_name
from darnit.context.auto_detect import _PACKAGE_MANIFEST_NAMES
from darnit.sieve.models import CheckContext, SieveResult
from darnit.sieve.orchestrator import SieveOrchestrator

CONTROL_ID = "OSPS-QA-02.01"

# setup.cfg often holds only tool settings, so on its own it does not show a dependency list
MANIFESTS = sorted(_PACKAGE_MANIFEST_NAMES - {"setup.cfg"})


def _verify(local_path: Path) -> SieveResult:
    config = load_framework_by_name("openssf-baseline")
    control = control_from_framework(CONTROL_ID, config.controls[CONTROL_ID])
    context = CheckContext(
        owner="test", repo="test-repo", local_path=str(local_path), default_branch="main", control_id=CONTROL_ID
    )
    return SieveOrchestrator(stop_on_llm=False).verify(control, context)


@pytest.mark.parametrize("folder", ["", "backend"])
@pytest.mark.parametrize("manifest", MANIFESTS)
def test_known_manifest_is_found(tmp_path: Path, folder: str, manifest: str) -> None:
    path = tmp_path / folder / manifest
    path.parent.mkdir(exist_ok=True)
    path.write_text("dependencies\n", encoding="utf-8")

    result = _verify(tmp_path)

    assert result.status == "PASS", result.message
    assert result.evidence["relative_path"] == path.relative_to(tmp_path).as_posix()


def test_source_without_a_manifest_still_fails(tmp_path: Path) -> None:
    (tmp_path / "index.php").write_text("<?php\n", encoding="utf-8")
    (tmp_path / "setup.cfg").write_text("[flake8]\n", encoding="utf-8")

    assert _verify(tmp_path).status == "FAIL"
