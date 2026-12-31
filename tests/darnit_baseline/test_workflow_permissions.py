"""OSPS-AC-04.02 and the persona zizmor reports with.

zizmor's default persona leaves out workflow-level grants when the workflow has
one job, when every job sets its own permissions, or when it is only called by
other workflows. `permissions: write-all` on a one-job workflow is then a clean
run, and the control used to PASS it.

A stand-in for zizmor prints the findings recorded from zizmor 1.33.1 for each
workflow, and like the real one it withholds the pedantic ones unless it is
asked for them, so the tests do not depend on zizmor being installed.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from darnit.config import load_framework_config
from darnit.config.control_loader import control_from_framework
from darnit.sieve.handler_registry import reset_sieve_handler_registry
from darnit.sieve.models import CheckContext
from darnit.sieve.orchestrator import SieveOrchestrator
from tests.conftest_helpers import stand_in_tool

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_TOML = REPO_ROOT / "packages/darnit-baseline/src/darnit_baseline/openssf-baseline.toml"
CORPUS = Path(__file__).parent / "corpus"
CONTROL = "OSPS-AC-04.02"

WRITE_ALL = "uses write-all permissions"
READ_ALL = "uses read-all permissions"
DEFAULT = "default permissions used due to no permissions: block"
JOB = "this job"


def scope(name: str) -> str:
    return f"{name}: write is overly broad at the workflow level"


def finding(persona: str, *annotations: str, ident: str = "excessive-permissions") -> dict:
    return {
        "ident": ident,
        "determinations": {"confidence": "High", "severity": "High", "persona": persona},
        "locations": [{"symbolic": {"annotation": text}} for text in annotations],
    }


@pytest.fixture(autouse=True)
def _baseline_handlers():
    reset_sieve_handler_registry()
    from darnit.core.discovery import get_implementation

    impl = get_implementation("openssf-baseline")
    assert impl is not None
    impl.register_handlers()
    yield
    reset_sieve_handler_registry()


@pytest.fixture
def audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Audit a one-workflow repository whose zizmor findings are ``findings``."""

    def run(findings: list[dict], workflow: str = "on: push\n") -> str:
        repo = tmp_path / "repo"
        (repo / ".github/workflows").mkdir(parents=True)
        (repo / ".github/workflows/ci.yml").write_text(workflow, encoding="utf-8")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        outputs = {}
        for persona, shown in {
            "pedantic": findings,
            "regular": [f for f in findings if f["determinations"]["persona"] == "Regular"],
        }.items():
            outputs[persona] = bin_dir / f"{persona}.json"
            outputs[persona].write_text(json.dumps(shown), encoding="utf-8")
        stand_in_tool(
            monkeypatch,
            bin_dir,
            "zizmor",
            script=(
                f"out={shlex.quote(str(outputs['regular']))}\n"
                f'for a in "$@"; do [ "$a" = --persona=pedantic ] && out={shlex.quote(str(outputs["pedantic"]))}; done\n'
                'cat "$out"'
            ),
        )
        control = control_from_framework(CONTROL, load_framework_config(BASELINE_TOML).controls[CONTROL])
        context = CheckContext(
            owner="acme", repo="svc", local_path=str(repo), default_branch="main", control_id=CONTROL
        )
        return SieveOrchestrator(stop_on_llm=True).verify(control, context).status

    return run


@pytest.mark.parametrize(
    ("findings", "status"),
    [
        pytest.param([finding("Pedantic", WRITE_ALL)], "FAIL", id="write-all, one job"),
        pytest.param([finding("Pedantic", JOB, WRITE_ALL)], "FAIL", id="write-all on a job of a reusable workflow"),
        pytest.param([finding("Regular", DEFAULT)], "FAIL", id="no permissions block"),
        pytest.param([finding("Regular", scope("contents"))], "FAIL", id="workflow-level write shared by jobs"),
        pytest.param([finding("Pedantic", scope("contents"))], "WARN", id="contents: write, one job"),
        pytest.param([finding("Pedantic", "a finding zizmor adds later")], "WARN", id="unknown pedantic finding"),
        pytest.param([finding("Pedantic", READ_ALL)], "PASS", id="read-all, one job"),
        pytest.param([finding("Pedantic", DEFAULT)], "PASS", id="reusable workflow, permissions from the caller"),
        pytest.param([finding("Regular", "x", ident="unpinned-uses")], "PASS", id="other audits only"),
        pytest.param([], "PASS", id="no findings"),
    ],
)
def test_status(audit, findings: list[dict], status: str) -> None:
    assert audit(findings) == status


@pytest.mark.parametrize(
    ("fixture", "annotations"),
    [
        ("write-all-workflow", [WRITE_ALL]),
        (
            "listed-write-scopes",
            [
                scope(name)
                for name in (
                    "actions", "attestations", "checks", "contents", "deployments", "discussions", "id-token",
                    "issues", "packages", "pages", "pull-requests", "security-events", "statuses",
                )
            ],
        ),
    ],
)  # fmt: skip
def test_corpus_fixtures_labelled_fail_do_not_pass(audit, fixture: str, annotations: list[str]) -> None:
    """The corpus runs without zizmor, so its gate cannot see what the zizmor steps conclude here."""
    workflow = (CORPUS / fixture / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert audit([finding("Pedantic", text) for text in annotations], workflow) != "PASS"
