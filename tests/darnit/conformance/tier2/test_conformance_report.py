"""The Tier 2 runner writes a typed conformance report (#390)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from darnit.conformance import ConformanceReport
from tests.darnit.conformance.tier1.comparator import AuditResult
from tests.darnit.conformance.tier2.backends.base import SkillInvocationResult
from tests.darnit.conformance.tier2.backends.noop import NoopBackend
from tests.darnit.conformance.tier2.run import main


def test_runner_writes_conformance_report(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts"
    main(
        argv=[
            "--backend",
            "noop",
            "--model",
            "noop-model",
            "--fixture-glob",
            "all_pass_repo",
            "--artifact-dir",
            str(artifact_dir),
            "--max-turns",
            "1",
        ],
        backends={"noop": NoopBackend},
    )

    path = artifact_dir / "conformance-report.json"
    report = ConformanceReport.model_validate_json(path.read_text(encoding="utf-8"))
    assert report.tier == "tier2"
    assert report.reference_client == "mcp_tool"
    assert report.candidate_client == "noop"
    assert [f.fixture for f in report.fixtures] == ["all_pass_repo"]
    assert not any(e.startswith("mcp_tool ") for e in report.fixtures[0].contract_errors)


@pytest.mark.parametrize("problem", [None, "malformed", "missing"])
def test_contract_validation_controls_runner_exit(tmp_path, monkeypatch, problem):
    results = [
        {"id": cid, "status": "PASS", "details": "checked", "level": 1} for cid in ["OSPS-LE-03.01", "OSPS-QA-05.01"]
    ]
    if problem == "malformed":
        results[0].pop("level")
    elif problem == "missing":
        results.pop()
    payload = {"results": results}
    monkeypatch.setattr(
        "tests.darnit.conformance.tier2.run._run_mcp_tool",
        lambda _: (json.dumps(payload), AuditResult.from_mcp_json(payload)),
    )

    class MatchingBackend(NoopBackend):
        async def invoke(self, fixture_dir, model, max_turns):
            return SkillInvocationResult(
                final_message=f"Passed: {len(results)}\nFailed: 0\n" + "\n".join(f"{r['id']}: PASS" for r in results),
                model=model,
                turn_count=1,
            )

    code = main(
        argv=[
            "--backend",
            "matching",
            "--model",
            "test",
            "--fixture-glob",
            "all_pass_repo",
            "--artifact-dir",
            str(tmp_path),
        ],
        backends={"matching": MatchingBackend},
    )
    report = ConformanceReport.model_validate_json((tmp_path / "conformance-report.json").read_text())
    assert report.passed is (problem is None)
    assert code == (0 if problem is None else 1)
