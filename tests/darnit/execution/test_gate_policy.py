"""Policy and approval at the execution gate (#824; framework-design 16.2-16.3).

Security regressions: nothing runs without an approval the policy accepts;
host execution is approved only by a person at a terminal, once per plan; a
digest the caller holds is never an approval.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from darnit.config.operator.schema import ExecutionSettings
from darnit.execution import gate, run_execution
from darnit.execution.record import load_record
from darnit.remediation.platform.policy import ResolvedPolicy
from tests.darnit.execution.conftest import (
    OPERATOR,
    REPOSITORY,
    FakeApprover,
    FakeRunner,
    container_request,
    host_request,
    make_link_loop,
    policy,
    simulate_link_loop,
)


def run(repo: Path, request, *, runner: FakeRunner, policy_: ResolvedPolicy, **kwargs):
    return run_execution(request, checkout=repo, repository=REPOSITORY, policy=policy_, runner=runner, **kwargs)


@pytest.mark.unit
class TestHost:
    def test_prompt_without_an_approver_runs_nothing(self, repo: Path) -> None:
        runner = FakeRunner()

        outcome = run(repo, host_request(), runner=runner, policy_=policy())

        assert outcome.kind == "needs_approval"
        assert outcome.plan is not None and outcome.plan.kind == "host"
        assert outcome.record_id is None and outcome.approval is None
        assert runner.calls == []

    def test_prompt_with_a_yes_runs_once_and_records_the_terminal_channel(self, repo: Path) -> None:
        runner, approver = FakeRunner(), FakeApprover(True)

        outcome = run(repo, host_request(), runner=runner, policy_=policy(), approver=approver)

        assert outcome.kind == "executed"
        assert outcome.channel == "terminal"
        assert outcome.approval is not None
        assert outcome.approval.digest == outcome.plan.digest
        assert outcome.approval.approved_by == OPERATOR
        assert len(runner.calls) == 1 and len(approver.asked) == 1
        assert approver.asked[0][0].digest == outcome.plan.digest

    @pytest.mark.parametrize("answer", [False, None, "yes", 1, "y"])
    def test_anything_but_true_is_a_refusal(self, repo: Path, answer) -> None:
        runner = FakeRunner()

        outcome = run(repo, host_request(), runner=runner, policy_=policy(), approver=FakeApprover(answer))

        assert outcome.kind == "needs_approval"
        assert runner.calls == []

    def test_an_approver_that_fails_has_not_approved(self, repo: Path) -> None:
        runner = FakeRunner()

        outcome = run(
            repo, host_request(), runner=runner, policy_=policy(), approver=FakeApprover(raises=OSError("no tty"))
        )

        assert outcome.kind == "needs_approval"
        assert runner.calls == []

    @pytest.mark.parametrize("channel", [None, "mcp", "client_digest", "policy_auto", "Terminal"])
    def test_an_approver_on_another_channel_is_not_asked(self, repo: Path, channel) -> None:
        runner, approver = FakeRunner(), FakeApprover(True)
        approver.channel = channel

        outcome = run(repo, host_request(), runner=runner, policy_=policy(), approver=approver)

        assert outcome.kind == "needs_approval"
        assert approver.asked == [] and runner.calls == []

    def test_holding_the_digest_approves_nothing(self, repo: Path) -> None:
        """An MCP client can echo a digest it was shown; that is not a person's approval (B2)."""
        runner = FakeRunner()
        shown = run(repo, host_request(), runner=runner, policy_=policy())

        outcome = run(repo, host_request(), runner=runner, policy_=policy(), expected_digest=shown.plan.digest)

        assert outcome.kind == "needs_approval"
        assert runner.calls == []

    def test_manual_runs_nothing_and_asks_nobody(self, repo: Path) -> None:
        runner, approver = FakeRunner(), FakeApprover(True)

        outcome = run(repo, host_request(), runner=runner, policy_=policy(host="manual"), approver=approver)

        assert outcome.kind == "manual"
        assert outcome.plan is not None
        assert approver.asked == [] and runner.calls == []

    def test_auto_cannot_be_configured_for_host(self) -> None:
        with pytest.raises(ValueError):
            ExecutionSettings(host="auto")

    def test_auto_smuggled_past_validation_is_refused(self, repo: Path) -> None:
        """Defense in depth: even a settings object built without validation cannot auto-run host code."""
        runner, approver = FakeRunner(), FakeApprover(True)
        smuggled = ResolvedPolicy(operator=OPERATOR, execution=ExecutionSettings.model_construct(host="auto"))

        outcome = run(repo, host_request(), runner=runner, policy_=smuggled, approver=approver)

        assert outcome.kind == "refused"
        assert approver.asked == [] and runner.calls == []

    def test_an_unknown_mode_is_refused(self, repo: Path) -> None:
        runner = FakeRunner()
        smuggled = ResolvedPolicy(operator=OPERATOR, execution=ExecutionSettings.model_construct(host="sometimes"))

        assert run(repo, host_request(), runner=runner, policy_=smuggled).kind == "refused"
        assert runner.calls == []

    def test_container_auto_does_not_cover_host(self, repo: Path) -> None:
        runner = FakeRunner()

        outcome = run(repo, host_request(), runner=runner, policy_=policy(container="auto"))

        assert outcome.kind == "needs_approval"
        assert runner.calls == []


@pytest.mark.unit
class TestNoBatch:
    def test_approving_one_plan_never_covers_another(self, repo: Path) -> None:
        runner = FakeRunner()
        first, second = host_request(), host_request(argv=["sh", "other.sh"])
        approved = run(repo, first, runner=FakeRunner(), policy_=policy()).plan.digest
        approver = FakeApprover(only={approved})

        outcomes = [run(repo, r, runner=runner, policy_=policy(), approver=approver) for r in (first, second)]

        assert [o.kind for o in outcomes] == ["executed", "needs_approval"]
        assert len(runner.calls) == 1
        assert len(approver.asked) == 2

    def test_the_same_plan_is_asked_again_every_time(self, repo: Path) -> None:
        runner, approver = FakeRunner(), FakeApprover(True)

        for _ in range(3):
            run(repo, host_request(), runner=runner, policy_=policy(), approver=approver)

        assert len(approver.asked) == 3
        assert len(runner.calls) == 3
        assert len({o[0].digest for o in approver.asked}) == 1

    def test_each_run_has_its_own_record(self, repo: Path) -> None:
        approver = FakeApprover(True)

        ids = {
            run(repo, host_request(), runner=FakeRunner(), policy_=policy(), approver=approver).record_id
            for _ in range(2)
        }

        assert len(ids) == 2


@pytest.mark.unit
class TestContainer:
    def test_auto_runs_without_asking_and_records_the_policy(self, repo: Path) -> None:
        runner, approver = FakeRunner(kind="container"), FakeApprover(True)

        outcome = run(repo, container_request(), runner=runner, policy_=policy(container="auto"), approver=approver)

        assert outcome.kind == "executed"
        assert outcome.channel == "policy_auto"
        assert approver.asked == []
        record = load_record(REPOSITORY, outcome.record_id)
        assert record is not None and record.policy_mode == "auto" and record.channel == "policy_auto"

    def test_prompt_asks_with_the_image_and_network_in_the_reasons(self, repo: Path) -> None:
        runner, approver = FakeRunner(kind="container"), FakeApprover(True)

        outcome = run(repo, container_request(network="default"), runner=runner, policy_=policy(), approver=approver)

        assert outcome.kind == "executed"
        reasons = approver.asked[0][1]
        assert any("container image" in r for r in reasons)
        assert any("network" in r for r in reasons)

    def test_prompt_without_an_approver_runs_nothing(self, repo: Path) -> None:
        runner = FakeRunner(kind="container")

        assert run(repo, container_request(), runner=runner, policy_=policy()).kind == "needs_approval"
        assert runner.calls == []

    def test_manual_runs_nothing(self, repo: Path) -> None:
        runner = FakeRunner(kind="container")

        assert run(repo, container_request(), runner=runner, policy_=policy(container="manual")).kind == "manual"
        assert runner.calls == []

    def test_host_auto_is_not_implied_by_container_auto(self, repo: Path) -> None:
        assert policy(container="auto").execution.host == "prompt"


@pytest.mark.unit
class TestRefusedBeforeAsking:
    def test_a_runner_for_another_target_is_refused_before_anyone_is_asked(self, repo: Path) -> None:
        runner, approver = FakeRunner(kind="container"), FakeApprover(True)

        outcome = run(repo, host_request(), runner=runner, policy_=policy(), approver=approver)

        assert outcome.kind == "refused"
        assert approver.asked == [] and runner.calls == []

    def test_an_output_directory_inside_the_checkout_is_refused(self, repo: Path) -> None:
        runner, approver = FakeRunner(), FakeApprover(True)
        inside = repo / "out"
        inside.mkdir()

        outcome = run(repo, host_request(), runner=runner, policy_=policy(), approver=approver, output_dir=inside)

        assert outcome.kind == "refused"
        assert approver.asked == [] and runner.calls == []

    def test_an_output_directory_that_contains_the_checkout_is_refused(self, repo: Path) -> None:
        """A writable ancestor would expose the checkout's .git (finding 2)."""
        runner, approver = FakeRunner(), FakeApprover(True)

        outcome = run(repo, host_request(), runner=runner, policy_=policy(), approver=approver, output_dir=repo.parent)

        assert outcome.kind == "refused"
        assert "contain the checkout" in outcome.reason
        assert approver.asked == [] and runner.calls == []

    def test_an_output_directory_that_is_not_empty_is_refused(self, repo: Path, tmp_path: Path) -> None:
        runner, approver = FakeRunner(), FakeApprover(True)
        out = tmp_path / "out"
        out.mkdir()
        (out / "left-over").write_text("x")

        outcome = run(repo, host_request(), runner=runner, policy_=policy(), approver=approver, output_dir=out)

        assert outcome.kind == "refused"
        assert "empty" in outcome.reason
        assert approver.asked == [] and runner.calls == []

    def test_an_output_directory_linked_into_the_checkout_is_refused(self, repo: Path, tmp_path: Path) -> None:
        runner, approver = FakeRunner(), FakeApprover(True)
        target = repo / "out"
        target.mkdir()
        link = tmp_path / "out-link"
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            # Windows without the symlink privilege: a directory junction needs none and resolves the same way.
            made = sys.platform == "win32" and (
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True).returncode
                == 0
            )
            if not made:
                pytest.skip(f"neither a symbolic link nor a junction can be created here: {exc}")

        outcome = run(repo, host_request(), runner=runner, policy_=policy(), approver=approver, output_dir=link)

        assert outcome.kind == "refused"
        assert "outside the checkout" in outcome.reason
        assert approver.asked == [] and runner.calls == []

    def test_the_output_directory_is_checked_again_just_before_the_run(self, repo: Path, tmp_path: Path) -> None:
        runner = FakeRunner()
        out = tmp_path / "out"
        out.mkdir()

        class FillsTheOutputDirectory(FakeApprover):
            def approve_execution(self, plan, reasons):
                (out / "planted").write_text("x")
                return super().approve_execution(plan, reasons)

        outcome = run(
            repo,
            host_request(),
            runner=runner,
            policy_=policy(),
            approver=FillsTheOutputDirectory(True),
            output_dir=out,
        )

        assert outcome.kind == "error"
        assert "about to start" in outcome.reason and "nothing ran" in outcome.reason
        assert runner.calls == []
        record = load_record(REPOSITORY, outcome.record_id)
        assert record is not None and record.state == "failed"

    def test_the_runner_gets_the_resolved_output_directory(self, repo: Path, tmp_path: Path) -> None:
        runner = FakeRunner()
        out = tmp_path / "out"
        out.mkdir()

        outcome = run(
            repo, host_request(), runner=runner, policy_=policy(), approver=FakeApprover(True), output_dir=out
        )

        assert outcome.kind == "executed"
        assert runner.calls[0].output_dir == out.resolve()

    def test_the_runner_gets_the_path_the_last_check_resolved(
        self, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The checked path is passed on, not resolved again after the last check (R2-3)."""
        runner = FakeRunner()
        out = tmp_path / "out"
        out.mkdir()
        checked: list[Path | None] = []
        real_check = gate._output_dir_problem

        def recording(output_dir, checkout):
            problem, resolved = real_check(output_dir, checkout)
            checked.append(resolved)
            return problem, resolved

        monkeypatch.setattr(gate, "_output_dir_problem", recording)

        outcome = run(
            repo, host_request(), runner=runner, policy_=policy(), approver=FakeApprover(True), output_dir=out
        )

        assert outcome.kind == "executed"
        assert len(checked) == 2
        assert runner.calls[0].output_dir is checked[-1]

    def test_an_output_directory_in_a_link_loop_is_refused_before_asking(
        self, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Python 3.12 reports a loop as RuntimeError; it is a failed check, not a crash (R2-4)."""
        runner, approver = FakeRunner(), FakeApprover(True)
        out = tmp_path / "out-loop"
        simulate_link_loop(monkeypatch, lambda path: path.name == "out-loop")

        outcome = run(repo, host_request(), runner=runner, policy_=policy(), approver=approver, output_dir=out)

        assert outcome.kind == "refused"
        assert "output_dir cannot be checked" in outcome.reason
        assert approver.asked == [] and runner.calls == []

    def test_an_output_directory_that_becomes_a_loop_during_approval_runs_nothing(
        self, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        runner = FakeRunner()
        out = tmp_path / "out"
        out.mkdir()

        class LoopsTheOutputDirectory(FakeApprover):
            def approve_execution(self, plan, reasons):
                simulate_link_loop(monkeypatch, lambda path: path == out)
                return super().approve_execution(plan, reasons)

        outcome = run(
            repo,
            host_request(),
            runner=runner,
            policy_=policy(),
            approver=LoopsTheOutputDirectory(True),
            output_dir=out,
        )

        assert outcome.kind == "error"
        assert "cannot be checked" in outcome.reason and "nothing ran" in outcome.reason
        assert runner.calls == []
        record = load_record(REPOSITORY, outcome.record_id)
        assert record is not None and record.state == "failed"

    def test_a_checkout_that_cannot_be_resolved_fails_the_output_check(
        self, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        out = tmp_path / "out"
        out.mkdir()
        simulate_link_loop(monkeypatch, lambda path: path == repo)

        problem, resolved = gate._output_dir_problem(out, repo)

        assert problem is not None and "cannot be checked" in problem
        assert resolved is None

    def test_a_real_link_loop_as_output_directory_is_refused(self, repo: Path, tmp_path: Path) -> None:
        runner, approver = FakeRunner(), FakeApprover(True)
        out = tmp_path / "out-loop"
        make_link_loop(out)

        outcome = run(repo, host_request(), runner=runner, policy_=policy(), approver=approver, output_dir=out)

        assert outcome.kind == "refused"
        assert approver.asked == [] and runner.calls == []

    def test_a_checkout_without_the_commit_is_refused(self, tmp_path: Path) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        runner, approver = FakeRunner(), FakeApprover(True)

        outcome = run(empty, host_request(), runner=runner, policy_=policy(), approver=approver)

        assert outcome.kind == "refused"
        assert outcome.plan is None
        assert approver.asked == [] and runner.calls == []
