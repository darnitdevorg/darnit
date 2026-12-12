"""Issue #918: the OSPS-BR-07.01 patterns match the .gitignore lines they look for.

``env_files`` was ``'\\\\.env'`` in a TOML literal string, so the regex was a
literal backslash followed by any character and ``env``: a ``.env`` line never
matched, not even in darnit's own ``gitignore_secrets`` template.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from darnit.config.control_loader import load_controls_from_framework
from darnit.config.merger import load_framework_by_name
from darnit.sieve.models import CheckContext, ControlSpec
from darnit.sieve.orchestrator import SieveOrchestrator

CONTROL_ID = "OSPS-BR-07.01"

_PACKAGE = Path(__file__).resolve().parents[3] / "packages" / "darnit-baseline" / "src" / "darnit_baseline"
_TEMPLATE = _PACKAGE / "templates" / "gitignore_secrets.tmpl"


@pytest.fixture(scope="module")
def control() -> ControlSpec:
    framework = load_framework_by_name("openssf-baseline")
    return next(c for c in load_controls_from_framework(framework) if c.control_id == CONTROL_ID)


@pytest.fixture(scope="module")
def patterns() -> dict[str, str]:
    framework = load_framework_by_name("openssf-baseline")
    step = next(p for p in framework.controls[CONTROL_ID].passes if p.handler == "pattern")
    return dict(step.model_dump()["pattern"]["patterns"])


def _verify(control: ControlSpec, repo: Path, gitignore: str) -> dict[str, bool]:
    """Run the control through the sieve; return each pattern's ``matched``."""
    (repo / ".gitignore").write_text(gitignore, encoding="utf-8")
    context = CheckContext(
        owner="octo", repo="hello", local_path=str(repo), default_branch="main", control_id=CONTROL_ID
    )
    result = SieveOrchestrator().verify(control, context)
    return {r["pattern_name"]: r["matched"] for r in result.evidence["results"]}


@pytest.mark.parametrize(
    ("name", "line"),
    [("env_files", ".env"), ("key_files", "*.pem"), ("key_files", "*.key"), ("credential_files", "credentials.json")],
)
def test_each_pattern_matches_its_gitignore_line(patterns: dict[str, str], name: str, line: str) -> None:
    assert re.search(patterns[name], line), f"{name} = {patterns[name]!r} does not match {line!r}"


def test_env_pattern_is_a_single_escaped_dot(patterns: dict[str, str]) -> None:
    assert patterns["env_files"] == r"\.env"
    assert not re.search(patterns["env_files"], "environment")


def test_patterns_match_darnits_own_remediation_template(patterns: dict[str, str]) -> None:
    """The .gitignore the BR-07.01 remediation writes must satisfy every pattern."""
    template = _TEMPLATE.read_text(encoding="utf-8")
    for name, pattern in patterns.items():
        assert re.search(pattern, template, re.MULTILINE), f"{name} = {pattern!r} misses gitignore_secrets.tmpl"


def test_audit_evidence_reports_env_ignored(control: ControlSpec, tmp_path: Path) -> None:
    assert _verify(control, tmp_path, ".env\n")["env_files"] is True


def test_audit_evidence_with_remediation_template(control: ControlSpec, tmp_path: Path) -> None:
    matched = _verify(control, tmp_path, _TEMPLATE.read_text(encoding="utf-8"))
    assert matched == {"env_files": True, "key_files": True, "credential_files": True}


def test_audit_evidence_without_env_line(control: ControlSpec, tmp_path: Path) -> None:
    assert _verify(control, tmp_path, "node_modules/\n*.log\n")["env_files"] is False
