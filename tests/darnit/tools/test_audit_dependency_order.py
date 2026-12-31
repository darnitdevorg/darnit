"""Audit dependency ordering must not depend on framework declaration order."""

from pathlib import Path
from typing import Any

import pytest

from darnit.config.framework_schema import ControlConfig, FrameworkConfig, FrameworkMetadata, HandlerInvocation
from darnit.sieve.models import ControlSpec
from darnit.sieve.orchestrator import SieveOrchestrator
from darnit.tools import audit


def _control(control_id: str, *, level: int = 1, tags: dict | None = None, **metadata: Any) -> ControlSpec:
    return ControlSpec(
        control_id=control_id,
        level=level,
        domain=None,
        name=control_id,
        description="Dependency ordering test",
        tags=tags or {},
        metadata=metadata,
    )


def _base(**kwargs: Any) -> ControlSpec:
    return _control(
        "BASE",
        handler_invocations=[HandlerInvocation(handler="file_exists", files=["README.md"], existence=True)],
        **kwargs,
    )


@pytest.fixture
def run_audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "README.md").write_text("# Repository\n", encoding="utf-8")
    calls: list[str] = []
    evidence: dict[str, dict] = {}
    verify = SieveOrchestrator.verify

    def record_verification(self, spec, context):
        calls.append(spec.control_id)
        result = verify(self, spec, context)
        evidence[spec.control_id] = dict(context.gathered_evidence)
        return result

    monkeypatch.setattr(SieveOrchestrator, "verify", record_verification)

    def run(controls: list[ControlSpec] | None, **kwargs: Any):
        results, _ = audit.run_sieve_audit(
            owner="o",
            repo="r",
            local_path=str(tmp_path),
            default_branch="main",
            controls=controls,
            framework_name="hello",
            evaluate_claims=False,
            write_cache=False,
            **kwargs,
        )
        return results

    return run, calls, evidence


def test_depends_on_runs_prerequisite_first_and_supplies_its_evidence(run_audit):
    run, calls, evidence = run_audit
    run([_control("DERIVED", depends_on=["BASE"]), _base()])

    assert calls == ["BASE", "DERIVED"]
    assert evidence["DERIVED"]["dependency.BASE.status"] == "PASS"


@pytest.mark.parametrize("explicit_dependency", [False, True])
def test_inferred_control_passes_even_when_declared_first(run_audit, explicit_dependency):
    run, calls, _ = run_audit
    metadata = {"inferred_from": "BASE"}
    if explicit_dependency:
        metadata["depends_on"] = ["BASE"]
    results = run([_control("DERIVED", **metadata), _base()])

    assert calls == ["BASE", "DERIVED"]
    assert [r["status"] for r in results] == ["PASS", "PASS"]
    assert results[1]["concluded_by"] == "inferred_from"


def test_orders_transitive_dependencies_and_multiple_prerequisites(run_audit):
    run, calls, evidence = run_audit
    results = run(
        [
            _control("DERIVED", depends_on=["MIDDLE", "OTHER"]),
            _control("MIDDLE", inferred_from="BASE"),
            _control("OTHER"),
            _base(),
        ]
    )

    assert calls == ["OTHER", "BASE", "MIDDLE", "DERIVED"]
    assert {r["id"]: r["status"] for r in results}["MIDDLE"] == "PASS"
    assert evidence["DERIVED"]["dependency.MIDDLE.status"] == "PASS"
    assert evidence["DERIVED"]["dependency.OTHER.status"] == "WARN"


@pytest.mark.parametrize("dependent", [False, True])
def test_preserves_declaration_order_when_it_already_satisfies_dependencies(run_audit, dependent):
    run, calls, _ = run_audit
    metadata = {"depends_on": ["BASE"]} if dependent else {}
    run([_base(), _control("DERIVED", **metadata), _control("UNRELATED")])

    assert calls == ["BASE", "DERIVED", "UNRELATED"]


def test_unresolved_prerequisite_does_not_skip_dependent_control(run_audit):
    run, calls, evidence = run_audit
    results = run([_control("DERIVED", depends_on=["BASE"]), _control("BASE")])

    assert calls == ["BASE", "DERIVED"]
    assert [r["status"] for r in results] == ["WARN", "WARN"]
    assert evidence["DERIVED"]["dependency.BASE.status"] == "WARN"


@pytest.mark.parametrize("selection", ["ids", "tags", "level"])
def test_filtered_audit_does_not_add_excluded_dependencies(run_audit, selection):
    run, calls, _ = run_audit
    controls = [_control("DERIVED", depends_on=["BASE"], tags={"group": "selected"}), _base(level=2)]
    kwargs = {
        "ids": {"control_ids": ["DERIVED"]},
        "tags": {"tags": ["group=selected"]},
        "level": {"level": 1},
    }[selection]
    results = run(controls, **kwargs)

    assert calls == ["DERIVED"]
    assert [r["id"] for r in results] == ["DERIVED"]


@pytest.mark.parametrize("metadata", [{"depends_on": ["MISSING"]}, {"inferred_from": "MISSING"}])
def test_dependency_outside_selected_controls_is_not_executed(run_audit, metadata):
    run, calls, _ = run_audit
    run([_control("DERIVED", **metadata)])

    assert calls == ["DERIVED"]


@pytest.mark.parametrize(
    "controls",
    [
        [_control("A", depends_on=["A"])],
        [_control("A", inferred_from="A")],
        [_control("A", depends_on=["B"]), _control("B", depends_on=["A"])],
        [_control("A", inferred_from="B"), _control("B", inferred_from="A")],
        [_control("A", depends_on=["B"]), _control("B", inferred_from="A")],
    ],
)
def test_cycles_are_rejected_before_any_control_runs(run_audit, controls):
    run, calls, _ = run_audit
    with pytest.raises(ValueError, match="Control dependency cycle") as raised:
        run([_control("UNRELATED"), *controls])

    assert "A" in str(raised.value)
    if len(controls) > 1:
        assert "B" in str(raised.value)
    assert calls == []


def test_framework_loaded_controls_use_dependency_order(run_audit, monkeypatch):
    framework = FrameworkConfig(
        metadata=FrameworkMetadata(name="hello", display_name="Hello", version="1.0.0"),
        controls={
            "DERIVED": ControlConfig(name="Derived", description="Inferred control", level=1, inferred_from="BASE"),
            "BASE": ControlConfig(
                name="Base",
                description="Prerequisite",
                level=1,
                passes=[HandlerInvocation(handler="file_exists", files=["README.md"], existence=True)],
            ),
        },
    )
    monkeypatch.setattr(audit, "_load_framework", lambda _name: framework)
    run, calls, _ = run_audit
    results = run(None)

    assert calls == ["BASE", "DERIVED"]
    assert [r["status"] for r in results] == ["PASS", "PASS"]
