"""A fake plugin action driven through the gate end to end, and the terminal approver (#824).

``fake_rerun`` stands in for a plugin operation such as a reproducibility
rerun: plugin code builds the request, the gate decides and runs it with a
(fake) runner, the plugin keeps the outputs in its own directory, and attaches
references to them to the core record.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from darnit.execution import (
    ExecutionOutcome,
    ExecutionRequest,
    HostTarget,
    OutputReference,
    attach_outputs,
    describe_execution_plan,
    load_record,
    plan_execution,
    run_execution,
)
from darnit.remediation.plan import content_digest
from darnit.remediation.platform.policy import ResolvedPolicy, TerminalApprover
from tests.darnit.execution.conftest import REPOSITORY, FakeRunner, policy


def fake_rerun(
    checkout: Path, bundle: Path, *, policy_: ResolvedPolicy, runner: FakeRunner, approver=None
) -> ExecutionOutcome:
    """What a plugin does: describe the run, call the gate, keep its own outputs, reference them."""
    request = ExecutionRequest(
        requested_by="fake-plugin:rerun",
        argv=["sh", "run.sh", "--seed", "7"],
        target=HostTarget(),
        env={"SEED": "7"},
        timeout_s=600,
    )
    outcome = run_execution(
        request,
        checkout=checkout,
        repository=REPOSITORY,
        policy=policy_,
        runner=runner,
        approver=approver,
        output_dir=bundle,
    )
    if outcome.kind == "executed":
        (bundle / "stdout.txt").write_bytes(outcome.stdout)
        refs = [
            OutputReference(name=p.name, uri=p.as_uri(), digest=content_digest(p.read_bytes()))
            for p in sorted(bundle.iterdir())
        ]
        attach_outputs(REPOSITORY, outcome.record_id, refs, checkout=checkout)
    return outcome


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    path = tmp_path / "plugin-bundle"
    path.mkdir()
    return path


@pytest.mark.integration
class TestFakePluginAction:
    def test_approved_at_the_terminal_runs_and_references_the_plugins_outputs(self, repo: Path, bundle: Path) -> None:
        runner = FakeRunner(stdout=b"result: 42\n", write_outputs={"result.json": b'{"accuracy": 0.9}'})
        approver = TerminalApprover(io.StringIO("y\n"), io.StringIO())

        outcome = fake_rerun(repo, bundle, policy_=policy(), runner=runner, approver=approver)

        assert outcome.kind == "executed"
        record = load_record(REPOSITORY, outcome.record_id)
        assert record.state == "finished" and record.channel == "terminal"
        assert {ref.name for ref in record.outputs} == {"result.json", "stdout.txt"}
        assert {ref.digest for ref in record.outputs} == {
            content_digest(b'{"accuracy": 0.9}'),
            content_digest(b"result: 42\n"),
        }
        # Outputs stay where the plugin put them; core holds only references.
        assert (bundle / "result.json").read_bytes() == b'{"accuracy": 0.9}'
        assert '"accuracy"' not in record.model_dump_json()

    def test_without_a_terminal_it_needs_approval_and_runs_nothing(self, repo: Path, bundle: Path) -> None:
        runner = FakeRunner()

        outcome = fake_rerun(repo, bundle, policy_=policy(), runner=runner)

        assert outcome.kind == "needs_approval"
        assert runner.calls == []
        assert list(bundle.iterdir()) == []

    def test_end_of_input_at_the_terminal_is_a_refusal(self, repo: Path, bundle: Path) -> None:
        runner = FakeRunner()

        outcome = fake_rerun(
            repo, bundle, policy_=policy(), runner=runner, approver=TerminalApprover(io.StringIO(""), io.StringIO())
        )

        assert outcome.kind == "needs_approval"
        assert runner.calls == []

    def test_manual_policy_shows_the_plan_and_runs_nothing(self, repo: Path, bundle: Path) -> None:
        runner = FakeRunner()

        outcome = fake_rerun(repo, bundle, policy_=policy(host="manual"), runner=runner)

        assert outcome.kind == "manual"
        assert outcome.plan.request.argv == ["sh", "run.sh", "--seed", "7"]
        assert runner.calls == []


@pytest.mark.integration
class TestTerminalApproval:
    def test_the_person_sees_the_whole_plan_and_its_digest(self, repo: Path) -> None:
        shown = io.StringIO()
        request = ExecutionRequest(
            requested_by="fake-plugin:rerun",
            argv=["sh", "-c", "echo \x1b[2J; rm -rf ~", ""],
            target=HostTarget(),
            env={"SEED": "7"},
        )
        plan = plan_execution(request, checkout=repo, repository=REPOSITORY)

        assert TerminalApprover(io.StringIO("yes\n"), shown).approve_execution(plan, ["because"]) is True

        text = shown.getvalue()
        assert plan.digest in text
        assert plan.commit in text
        assert "this machine (host)" in text
        assert '[2] "echo \\u001b[2J; rm -rf ~"' in text
        assert '[3] ""' in text
        assert 'SEED="7"' in text
        assert "\x1b" not in text
        assert text.rstrip().endswith("Run this code? [y/N]")

    def test_no_value_reaches_the_terminal_unescaped(self, repo: Path) -> None:
        """Every line of the approval text is printable ASCII, whatever the plan's strings hold (R2-2)."""
        hostile = "a\nb\rc\x1b[2Jd\x07e\x7ff\x85g\u202eh"
        request = ExecutionRequest(
            requested_by=hostile,
            argv=["sh", hostile],
            target=HostTarget(),
            workdir=".",
            env={"SEED": hostile, "Z_9": "7"},
        )
        plan = plan_execution(request, checkout=repo, repository=REPOSITORY)

        lines = describe_execution_plan(plan, [hostile])

        assert all(" " <= ch <= "~" for line in lines for ch in line), [
            line for line in lines if not line.isprintable()
        ]

    @pytest.mark.parametrize("answer", ["n\n", "\n", "yes please\n", "Y E S\n"])
    def test_only_y_or_yes_approves(self, repo: Path, answer: str) -> None:
        plan = plan_execution(
            ExecutionRequest(requested_by="p", argv=["true"], target=HostTarget()), checkout=repo, repository=REPOSITORY
        )

        assert TerminalApprover(io.StringIO(answer), io.StringIO()).approve_execution(plan, []) is False

    def test_description_lists_every_line_a_person_needs(self, repo: Path) -> None:
        plan = plan_execution(
            ExecutionRequest(requested_by="p", argv=["true"], target=HostTarget()), checkout=repo, repository=REPOSITORY
        )

        lines = describe_execution_plan(plan)

        assert any(line.startswith("  Environment: empty") for line in lines)
        assert any(line.startswith("  Timeout: 3600 s") for line in lines)
        assert lines[-1] == f"  Digest: {plan.digest}"
