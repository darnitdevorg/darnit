# SPDX-License-Identifier: Apache-2.0
"""Node remediation through the CLI graph and the Baseline tool."""

import json
from pathlib import Path

import pytest
import yaml

from darnit.agent.graph import remediate
from darnit.agent.state import AuditState
from darnit_baseline.tools import remediate_audit_findings


def test_run_uses_existing_docs_and_test_script(tmp_path: Path) -> None:
    """#1281: preview and apply use the files present before remediation."""
    (tmp_path / "README.md").write_text("# Demo\n")
    (tmp_path / "CONTRIBUTING.md").write_text("# Contributing\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/guide.md").write_text("# Guide\n")
    (tmp_path / "package.json").write_text('{"scripts":{"test":"node --test"}}')
    (tmp_path / "pnpm-lock.yaml").touch()
    state = AuditState(
        local_path=str(tmp_path),
        audit_results=[
            {"id": "OSPS-DO-03.01", "status": "FAIL", "level": 3, "details": "Missing support guide"},
            {"id": "OSPS-QA-06.02", "status": "FAIL", "level": 3, "details": "Missing testing guide"},
        ],
    )

    preview = remediate(state).remediation_results
    planned = {f["path"]: f["content"] for r in preview for f in r["file_changes"] if f["action"] == "create"}
    assert not (tmp_path / "SUPPORT.md").exists()
    assert not (tmp_path / "docs/TESTING.md").exists()

    remediate(state, dry_run=False)
    support = (tmp_path / "SUPPORT.md").read_text(encoding="utf-8")
    testing = (tmp_path / "docs/TESTING.md").read_text(encoding="utf-8")
    assert support == planned["SUPPORT.md"]
    assert testing == planned["docs/TESTING.md"]
    assert "[README](README.md)" in support
    assert "[docs/](docs/)" in support
    assert "[Contributing Guide](CONTRIBUTING.md)" in support
    assert "pnpm install --frozen-lockfile" in testing
    assert "pnpm test" in testing.splitlines()


@pytest.mark.parametrize(
    ("lockfile", "declared", "cache", "install", "test"),
    [
        ("pnpm-lock.yaml", None, "pnpm", "pnpm install --frozen-lockfile", "pnpm test"),
        ("pnpm-lock.yaml", "pnpm@9.0.0", "pnpm", "pnpm install --frozen-lockfile", "pnpm test"),
        (None, "pnpm@9.0.0", None, "pnpm install", "pnpm test"),
        ("package-lock.json", None, "npm", "npm ci", "npm test"),
    ],
    ids=["pnpm-lock-only", "pnpm-version-and-lock", "pnpm-version-only", "npm-lock"],
)
def test_quality_workflow_matches_testing_guide(
    temp_git_repo: Path, lockfile: str | None, declared: str | None, cache: str | None, install: str, test: str
) -> None:
    """#1280: explicit quality remediation on a checkout with no remote."""
    package: dict[str, object] = {"scripts": {"test": "node --test"}}
    if declared:
        package["packageManager"] = declared
    (temp_git_repo / "package.json").write_text(json.dumps(package))
    if lockfile:
        (temp_git_repo / lockfile).touch()

    remediate_audit_findings(local_path=str(temp_git_repo), categories=["quality"], dry_run=False)

    guide = (temp_git_repo / "docs/TESTING.md").read_text(encoding="utf-8").splitlines()
    workflow = yaml.safe_load((temp_git_repo / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["test"]["steps"]
    assert [s["run"] for s in steps if "run" in s] == [install, test]
    assert install in guide and test in guide
    node = next(s for s in steps if s.get("uses", "").startswith("actions/setup-node@"))
    assert node["with"].get("cache") == cache
    setup = [s for s in steps if s.get("uses", "").startswith("pnpm/action-setup@")]
    if install.startswith("pnpm"):
        [pnpm] = setup
        assert steps.index(pnpm) < steps.index(node)
        assert pnpm.get("with", {}).get("version") == (10 if declared is None else None)
    else:
        assert not setup


def test_pnpm_without_test_script_reports_missing_command(temp_git_repo: Path) -> None:
    (temp_git_repo / "package.json").write_text("{}")
    (temp_git_repo / "pnpm-lock.yaml").touch()
    remediate_audit_findings(local_path=str(temp_git_repo), categories=["quality"], dry_run=False)

    workflow = yaml.safe_load((temp_git_repo / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    command = workflow["jobs"]["test"]["steps"][-1]["run"]
    assert "No test command was found" in command
    assert "exit 1" in command
