"""Operator-side execution records (#824; framework-design 16.5)."""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from darnit.execution import ExecutionPlan, OutputReference, attach_outputs, load_record, run_execution
from darnit.execution import record as record_module
from darnit.execution.record import ExecutionRecord, new_record_id, record_path
from darnit.remediation.plan import Approval, content_digest
from tests.darnit.execution.conftest import (
    IMAGE,
    OPERATOR,
    REPOSITORY,
    FakeApprover,
    FakeRunner,
    container_request,
    host_request,
    policy,
)

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def execute(repo: Path, request=None, runner: FakeRunner | None = None, **kwargs):
    runner = runner if runner is not None else FakeRunner()
    outcome = run_execution(
        request if request is not None else host_request(),
        checkout=repo,
        repository=REPOSITORY,
        policy=policy(),
        runner=runner,
        approver=FakeApprover(True),
        now=lambda: NOW,
        **kwargs,
    )
    return outcome, runner


@pytest.mark.integration
class TestWrittenByTheGate:
    def test_the_record_names_the_action_its_approval_and_its_result(self, repo: Path) -> None:
        outcome, _ = execute(repo, runner=FakeRunner(exit_code=3, stdout=b"out\n", stderr=b"err\n"))

        record = load_record(REPOSITORY, outcome.record_id)
        assert record is not None
        assert record.state == "finished"
        assert record.plan == outcome.plan
        assert record.plan.request.argv == ["sh", "run.sh"]
        assert record.plan.request.target.kind == "host"
        assert record.plan.commit == outcome.plan.commit
        assert record.approval == Approval(digest=outcome.plan.digest, approved_by=OPERATOR, approved_at=NOW)
        assert (record.policy_mode, record.channel) == ("prompt", "terminal")
        assert record.operator_config_digest == "sha256:" + "0" * 64
        assert record.exit_code == 3 and record.timed_out is False
        assert record.stdout_digest == content_digest(b"out\n")
        assert record.stderr_digest == content_digest(b"err\n")
        assert record.outputs == []

    def test_the_record_holds_no_output_content(self, repo: Path) -> None:
        outcome, _ = execute(repo, runner=FakeRunner(stdout=b"UNIQUE-STDOUT-CONTENT", stderr=b"UNIQUE-STDERR"))

        text = record_path(REPOSITORY, outcome.record_id).read_text(encoding="utf-8")
        assert "UNIQUE-STDOUT-CONTENT" not in text and "UNIQUE-STDERR" not in text
        assert outcome.stdout == b"UNIQUE-STDOUT-CONTENT"

    def test_a_container_record_names_the_image(self, repo: Path) -> None:
        outcome, _ = execute(repo, container_request(), runner=FakeRunner(kind="container"))

        record = load_record(REPOSITORY, outcome.record_id)
        assert record.plan.request.target.image == IMAGE
        assert record.plan.request.target.network == "none"

    def test_a_timeout_is_recorded(self, repo: Path) -> None:
        outcome, _ = execute(repo, runner=FakeRunner(exit_code=None, timed_out=True))

        assert outcome.kind == "executed" and outcome.timed_out
        assert load_record(REPOSITORY, outcome.record_id).timed_out is True

    def test_a_runner_failure_is_recorded_as_failed(self, repo: Path) -> None:
        outcome, runner = execute(repo, runner=FakeRunner(raises=RuntimeError("boom")))

        assert outcome.kind == "error"
        assert outcome.error.error_class == "crashed"
        record = load_record(REPOSITORY, outcome.record_id)
        assert record.state == "failed" and "boom" in record.error.cause

    def test_a_runner_without_an_exit_status_is_an_error(self, repo: Path) -> None:
        outcome, _ = execute(repo, runner=FakeRunner(exit_code=None, timed_out=False))

        assert outcome.kind == "error"
        assert load_record(REPOSITORY, outcome.record_id).state == "failed"

    @pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
    def test_written_with_mode_0600(self, repo: Path) -> None:
        outcome, _ = execute(repo)

        path = record_path(REPOSITORY, outcome.record_id)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700

    def test_stored_under_the_data_root_by_repository(self, repo: Path) -> None:
        outcome, _ = execute(repo)

        path = record_path(REPOSITORY, outcome.record_id)
        assert path.parts[-5:] == ("execution", "github.com", "example-org", "example", f"{outcome.record_id}.json")
        assert json.loads(path.read_text(encoding="utf-8"))["record_id"] == outcome.record_id

    def test_no_record_inside_the_checkout_means_nothing_runs(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(record_module, "user_data_root", lambda: repo / ".darnit-data")

        outcome, runner = execute(repo)

        assert outcome.kind == "error"
        assert "nothing ran" in outcome.reason
        assert runner.calls == []
        assert not (repo / ".darnit-data").exists()

    def test_a_store_inside_the_checkout_is_not_read(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        outcome, _ = execute(repo)
        monkeypatch.setattr(record_module, "user_data_root", lambda: repo / ".darnit-data")

        assert load_record(REPOSITORY, outcome.record_id, checkout=repo) is None


@pytest.mark.integration
class TestOutputReferences:
    def test_references_are_stored_without_reading_the_outputs(self, repo: Path, tmp_path: Path) -> None:
        outcome, _ = execute(repo)
        ref = OutputReference(name="result.json", uri=str(tmp_path / "does-not-exist.json"), digest=content_digest("x"))

        updated = attach_outputs(REPOSITORY, outcome.record_id, [ref], checkout=repo)

        assert updated.outputs == [ref]
        assert load_record(REPOSITORY, outcome.record_id).outputs == [ref]

    def test_a_reference_cannot_be_repointed(self, repo: Path) -> None:
        outcome, _ = execute(repo)
        first = OutputReference(name="result.json", uri="bundle://a", digest=content_digest("a"))
        attach_outputs(REPOSITORY, outcome.record_id, [first], checkout=repo)

        with pytest.raises(ValueError, match="already recorded"):
            attach_outputs(
                REPOSITORY,
                outcome.record_id,
                [OutputReference(name="result.json", uri="bundle://b", digest=content_digest("b"))],
                checkout=repo,
            )
        attach_outputs(REPOSITORY, outcome.record_id, [first], checkout=repo)
        assert load_record(REPOSITORY, outcome.record_id).outputs == [first]

    def test_an_unknown_record_is_refused(self, repo: Path) -> None:
        with pytest.raises(LookupError):
            attach_outputs(REPOSITORY, new_record_id(), [], checkout=repo)

    def test_an_attach_in_progress_refuses_another_and_changes_nothing(self, repo: Path) -> None:
        outcome, _ = execute(repo)
        path = record_path(REPOSITORY, outcome.record_id)
        before = path.read_bytes()
        lock = path.with_name(f"{outcome.record_id}.lock")
        lock.write_text("")
        ref = OutputReference(name="result.json", uri="bundle://a", digest=content_digest("a"))

        with pytest.raises(RuntimeError, match="being updated"):
            attach_outputs(REPOSITORY, outcome.record_id, [ref], checkout=repo)

        assert path.read_bytes() == before
        assert lock.exists()
        lock.unlink()  # the documented recovery for a stale lock
        assert attach_outputs(REPOSITORY, outcome.record_id, [ref], checkout=repo).outputs == [ref]
        assert not lock.exists()

    def test_the_lock_is_released_when_an_attach_is_refused(self, repo: Path) -> None:
        outcome, _ = execute(repo)
        first = OutputReference(name="result.json", uri="bundle://a", digest=content_digest("a"))
        attach_outputs(REPOSITORY, outcome.record_id, [first], checkout=repo)

        with pytest.raises(ValueError, match="already recorded"):
            attach_outputs(
                REPOSITORY,
                outcome.record_id,
                [OutputReference(name="result.json", uri="bundle://b", digest=content_digest("b"))],
                checkout=repo,
            )

        assert not record_path(REPOSITORY, outcome.record_id).with_name(f"{outcome.record_id}.lock").exists()


@pytest.mark.integration
class TestRecordIdentity:
    """A record file is that record only when its content says so (finding 4)."""

    def test_a_record_copied_under_another_id_is_not_that_record(self, repo: Path) -> None:
        outcome, _ = execute(repo)
        other = new_record_id()
        record_path(REPOSITORY, other).write_bytes(record_path(REPOSITORY, outcome.record_id).read_bytes())

        assert load_record(REPOSITORY, other) is None
        with pytest.raises(LookupError):
            attach_outputs(REPOSITORY, other, [], checkout=repo)

    def test_a_record_copied_under_another_repository_is_not_that_repositorys(self, repo: Path) -> None:
        outcome, _ = execute(repo)
        elsewhere = "github.com/example-org/other"
        target = record_path(elsewhere, outcome.record_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(record_path(REPOSITORY, outcome.record_id).read_bytes())

        assert load_record(elsewhere, outcome.record_id) is None
        assert load_record(REPOSITORY, outcome.record_id) is not None

    @pytest.mark.parametrize("digest", ["abc", "sha256:" + "A" * 64, "sha1:" + "a" * 40, "sha256:" + "a" * 64 + "\n"])
    def test_a_reference_needs_a_sha256_digest(self, digest: str) -> None:
        with pytest.raises(ValidationError):
            OutputReference(name="x", uri="bundle://x", digest=digest)


def _plan(kind: str = "host") -> ExecutionPlan:
    request = host_request() if kind == "host" else container_request()
    return ExecutionPlan(repository=REPOSITORY, commit="1" * 40, request=request)


def _record(plan: ExecutionPlan, **overrides) -> ExecutionRecord:
    values = {
        "record_id": new_record_id(),
        "plan": plan,
        "policy_mode": "prompt",
        "channel": "terminal",
        "approval": Approval(digest=plan.digest, approved_by=OPERATOR, approved_at=NOW),
        "operator_config_digest": None,
        "state": "started",
        "started_at": NOW,
    }
    values.update(overrides)
    return ExecutionRecord(**values)


@pytest.mark.unit
class TestRecordModel:
    def test_host_is_never_recorded_as_approved_by_policy(self) -> None:
        with pytest.raises(ValidationError, match="host"):
            _record(_plan("host"), policy_mode="auto", channel="policy_auto")

    def test_container_auto_is_recorded_as_policy(self) -> None:
        assert _record(_plan("container"), policy_mode="auto", channel="policy_auto").channel == "policy_auto"

    @pytest.mark.parametrize(("mode", "channel"), [("prompt", "policy_auto"), ("auto", "terminal")])
    def test_mode_and_channel_must_agree(self, mode: str, channel: str) -> None:
        with pytest.raises(ValidationError):
            _record(_plan("container"), policy_mode=mode, channel=channel)

    def test_the_approval_must_name_this_plans_digest(self) -> None:
        plan = _plan()
        with pytest.raises(ValidationError, match="another plan"):
            _record(plan, approval=Approval(digest="sha256:" + "f" * 64, approved_by=OPERATOR, approved_at=NOW))

    def test_a_finished_record_has_a_result(self) -> None:
        with pytest.raises(ValidationError):
            _record(_plan(), state="finished")

    def test_a_failed_record_has_an_error(self) -> None:
        with pytest.raises(ValidationError):
            _record(_plan(), state="failed", finished_at=NOW)

    @pytest.mark.parametrize(
        "result",
        [
            {"finished_at": NOW},
            {"exit_code": 0},
            {"timed_out": True},
            {"stdout_digest": "sha256:" + "0" * 64},
            {"stderr_digest": "sha256:" + "0" * 64},
            {"error": {"class": "crashed", "cause": "x"}},
            {"outputs": [{"name": "r", "uri": "bundle://r", "digest": "sha256:" + "0" * 64}]},
        ],
        ids=["finished_at", "exit_code", "timed_out", "stdout", "stderr", "error", "outputs"],
    )
    def test_a_started_record_has_no_result_error_or_outputs(self, result: dict) -> None:
        with pytest.raises(ValidationError, match="started"):
            _record(_plan(), **result)

    def test_a_finished_record_has_no_error(self) -> None:
        with pytest.raises(ValidationError, match="no error"):
            _record(_plan(), state="finished", finished_at=NOW, exit_code=0, error={"class": "crashed", "cause": "x"})

    @pytest.mark.parametrize("record_id", ["../x", "abc", "01ARZ3NDEKTSV4RRFFQ69G5FA", "01ARZ3NDEKTSV4RRFFQ69G5FAV\n"])
    def test_record_ids_are_ulids(self, record_id: str) -> None:
        with pytest.raises((ValidationError, ValueError)):
            _record(_plan(), record_id=record_id)
        with pytest.raises(ValueError):
            record_path(REPOSITORY, record_id)
