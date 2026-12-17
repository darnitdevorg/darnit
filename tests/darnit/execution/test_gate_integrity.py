"""One authorized snapshot: what is shown, approved, run, and recorded is the same plan (#824; framework-design 16.3-16.5).

Security regressions for the review finding that plans were shared and
mutable: a change to the caller's request, to the copy an approver shows, to
the copy a runner gets, or to the returned outcome must never change what
runs or what the record says ran. Fake runners only.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from darnit.execution import ContainerTarget, ExecutionPlan, gate, load_record, plan_execution, run_execution
from darnit.execution.record import records_dir
from tests.darnit.execution.conftest import IMAGE, REPOSITORY, FakeApprover, FakeRunner, host_request, policy


def run(repo: Path, request=None, *, runner: FakeRunner | None = None, approver: Any = None, **kwargs):
    runner = runner if runner is not None else FakeRunner()
    outcome = run_execution(
        request if request is not None else host_request(),
        checkout=repo,
        repository=REPOSITORY,
        policy=policy(),
        runner=runner,
        approver=approver if approver is not None else FakeApprover(True),
        **kwargs,
    )
    return outcome, runner


def no_records() -> bool:
    directory = records_dir(REPOSITORY)
    return not directory.exists() or not any(directory.glob("*.json"))


class HookedApprover(FakeApprover):
    """A terminal approver that runs ``hook(plan)`` while it is being asked, then answers yes."""

    def __init__(self, hook: Callable[[ExecutionPlan], None]) -> None:
        super().__init__(True)
        self.hook = hook

    def approve_execution(self, plan, reasons):
        answer = super().approve_execution(plan, reasons)
        self.hook(plan)
        return answer


class MutatingRunner(FakeRunner):
    """Records the call, then changes the plan it was given in place."""

    def run(self, plan, **kwargs):
        result = super().run(plan, **kwargs)
        plan.request.argv.append("--changed-by-runner")
        plan.request.env["CHANGED"] = "1"
        return result


@pytest.mark.unit
class TestNothingIsShared:
    def test_a_plan_shares_nothing_with_the_request(self, repo: Path) -> None:
        request = host_request(env={"A": "1"})

        plan = plan_execution(request, checkout=repo, repository=REPOSITORY)
        request.argv.append("--later")
        request.env["B"] = "2"

        assert plan.request is not request
        assert plan.request.argv == ["sh", "run.sh"] and plan.request.env == {"A": "1"}
        assert ExecutionPlan.model_validate(plan.model_dump()).digest == plan.digest

    @pytest.mark.parametrize(
        "change",
        [
            lambda p: setattr(p, "commit", "b" * 40),
            lambda p: setattr(p, "digest", "sha256:" + "0" * 64),
            lambda p: setattr(p.request, "argv", ["rm", "-rf", "/"]),
            lambda p: setattr(p.request, "timeout_s", 1),
            lambda p: setattr(p.request.target, "kind", "container"),
        ],
    )
    def test_fields_cannot_be_reassigned(self, repo: Path, change) -> None:
        plan = plan_execution(host_request(), checkout=repo, repository=REPOSITORY)

        with pytest.raises(ValidationError):
            change(plan)

    def test_a_container_target_cannot_be_reassigned(self) -> None:
        target = ContainerTarget(image=IMAGE)

        with pytest.raises(ValidationError):
            target.network = "default"


@pytest.mark.integration
class TestBeforeApproval:
    def test_a_request_changed_after_it_was_shown_is_stale(self, repo: Path) -> None:
        request = host_request()
        shown = plan_execution(request, checkout=repo, repository=REPOSITORY)
        request.argv.append("--changed")

        outcome, runner = run(repo, request, expected_digest=shown.digest)

        assert outcome.kind == "stale"
        assert runner.calls == [] and no_records()


@pytest.mark.integration
class TestDuringApproval:
    def test_the_callers_request_changed_while_asking_does_not_change_what_runs(self, repo: Path) -> None:
        request = host_request(env={"A": "1"})

        def change_the_callers_request(_plan):
            request.argv.append("--injected")
            request.env["LD_PRELOAD"] = "/tmp/evil.so"

        outcome, runner = run(repo, request, approver=HookedApprover(change_the_callers_request))

        assert outcome.kind == "executed"
        call = runner.calls[0]
        assert call.plan.request.argv == ["sh", "run.sh"]
        assert call.env == {"A": "1"}
        record = load_record(REPOSITORY, outcome.record_id)
        assert record.plan.request.argv == ["sh", "run.sh"] and record.plan.request.env == {"A": "1"}
        assert record.approval.digest == record.plan.digest == call.plan.digest

    @pytest.mark.parametrize(
        "change",
        [
            lambda p: p.request.argv.append("--injected"),
            lambda p: p.request.env.__setitem__("LD_PRELOAD", "/tmp/evil.so"),
            lambda p: object.__setattr__(p, "commit", "b" * 40),
            lambda p: object.__setattr__(p.request, "workdir", "src"),
            lambda p: object.__setattr__(p, "digest", "sha256:" + "0" * 64),
        ],
        ids=["argv", "env", "commit", "workdir", "digest"],
    )
    def test_a_plan_changed_while_being_shown_is_not_approved(self, repo: Path, change) -> None:
        outcome, runner = run(repo, approver=HookedApprover(change))

        assert outcome.kind == "refused"
        assert "changed during approval" in outcome.reason
        assert outcome.record_id is None and outcome.approval is None
        assert runner.calls == [] and no_records()


class _TamperedPlan(ExecutionPlan):
    """Stands in for the gate's plan class: once ``TAMPER`` is armed, the next copy made from the snapshot comes out changed."""

    @classmethod
    def model_validate_json(cls, data, **kwargs):
        plan = ExecutionPlan.model_validate_json(data, **kwargs)
        if TAMPER["armed"]:
            TAMPER["armed"] = False
            plan.request.argv.append("--tampered")
        return plan


TAMPER = {"armed": False}


@pytest.fixture
def tamper(monkeypatch: pytest.MonkeyPatch):
    TAMPER["armed"] = False
    monkeypatch.setattr(gate, "ExecutionPlan", _TamperedPlan)
    yield TAMPER
    TAMPER["armed"] = False


@pytest.mark.integration
class TestAtTheBoundary:
    def test_a_record_copy_that_differs_from_the_approval_is_not_written(self, repo: Path, tamper) -> None:
        outcome, runner = run(repo, approver=HookedApprover(lambda _plan: tamper.update(armed=True)))

        assert outcome.kind == "error"
        assert outcome.reason.startswith("integrity:") and "nothing ran" in outcome.reason
        assert runner.calls == [] and no_records()

    def test_a_runner_copy_that_differs_from_the_approval_never_runs(
        self, repo: Path, tamper, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real_write = gate.write_record

        def write_then_arm(record, **kwargs):
            path = real_write(record, **kwargs)
            if record.state == "started":
                tamper["armed"] = True  # the next copy made is the runner's
            return path

        monkeypatch.setattr(gate, "write_record", write_then_arm)

        outcome, runner = run(repo)

        assert outcome.kind == "error"
        assert outcome.reason.startswith("integrity:")
        assert runner.calls == []
        record = load_record(REPOSITORY, outcome.record_id)
        assert record.state == "failed" and record.error.cause.startswith("integrity:")
        assert record.plan.request.argv == ["sh", "run.sh"]


@pytest.mark.integration
class TestAfterApproval:
    def test_a_runner_that_changes_its_plan_does_not_change_the_record(self, repo: Path) -> None:
        outcome, runner = run(repo, runner=MutatingRunner())

        assert outcome.kind == "executed"
        assert runner.calls[0].plan.request.argv[-1] == "--changed-by-runner"
        assert outcome.plan.request.argv == ["sh", "run.sh"]
        record = load_record(REPOSITORY, outcome.record_id)
        assert record.state == "finished"
        assert record.plan.request.argv == ["sh", "run.sh"] and record.plan.request.env == {}
        assert record.approval.digest == record.plan.digest == outcome.plan.digest

    def test_changing_the_outcome_or_a_loaded_record_changes_nothing_stored(self, repo: Path) -> None:
        outcome, _ = run(repo)
        loaded = load_record(REPOSITORY, outcome.record_id)

        outcome.plan.request.argv.append("--after")
        loaded.plan.request.env["AFTER"] = "1"

        again = load_record(REPOSITORY, outcome.record_id)
        assert again.plan.request.argv == ["sh", "run.sh"] and again.plan.request.env == {}
        assert again.approval.digest == again.plan.digest
