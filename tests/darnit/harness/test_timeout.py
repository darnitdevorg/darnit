"""A timed-out synchronous audit must not delay loop or CLI shutdown."""

import asyncio
import subprocess
import sys
import threading
import time
from pathlib import Path
from textwrap import dedent

import pytest

from darnit.harness.driver import HarnessRun, HarnessRunTimeout
from darnit.harness.exit_codes import HarnessExitCode


@pytest.mark.parametrize("termination", ["timeout", "cancel"])
@pytest.mark.parametrize("late_error", [False, True])
def test_stopped_audit_does_not_join_worker_on_loop_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, termination: str, late_error: bool
) -> None:
    release = threading.Event()
    started = threading.Event()
    workers: list[threading.Thread] = []
    thread_errors = []
    monkeypatch.setattr(threading, "excepthook", thread_errors.append)

    def blocked_audit():
        workers.append(threading.current_thread())
        started.set()
        release.wait()
        if late_error:
            raise RuntimeError("worker finished after cancellation")
        return [], "o", "r", "main"

    run = HarnessRun(local_path=str(tmp_path), total_run_timeout_s=0.05 if termination == "timeout" else 60)
    monkeypatch.setattr(run, "_initial_audit", blocked_audit)
    monkeypatch.setattr(run, "_resolve_operator_config", lambda: None)
    monkeypatch.setattr(run, "_check_credentials", lambda: None)

    async def execute():
        if termination == "timeout":
            await run.run()
        else:
            task = asyncio.create_task(run.run())
            while not started.is_set():
                await asyncio.sleep(0.001)
            task.cancel()
            await task

    # Let the old, broken executor eventually finish so this regression
    # fails with an assertion rather than hanging the test runner.
    fallback = threading.Timer(2, release.set)
    fallback.daemon = True
    fallback.start()
    try:
        before = time.monotonic()
        expected = HarnessRunTimeout if termination == "timeout" else asyncio.CancelledError
        with pytest.raises(expected):
            asyncio.run(execute())
        elapsed = time.monotonic() - before
        assert started.is_set()
        assert elapsed < 1, f"Loop shutdown waited {elapsed:.2f}s for the blocked audit"
    finally:
        release.set()
        fallback.cancel()
        for worker in workers:
            worker.join(timeout=2)

    assert all(not worker.is_alive() for worker in workers)
    assert thread_errors == []


def test_cli_process_exits_after_total_timeout(tmp_path: Path) -> None:
    """The interpreter must exit even if the audit worker never returns."""
    script = dedent("""\
        import sys
        import threading
        from unittest.mock import patch

        from darnit.cli import main
        from darnit.config.operator.loader import LoadedOperatorConfig
        from darnit.config.operator.schema import OperatorConfig
        from darnit.harness.answer_sources import AnswerResolver
        from darnit.harness.driver import HarnessRun

        def blocked_audit(self):
            print("audit started", flush=True)
            threading.Event().wait()

        operator = LoadedOperatorConfig(OperatorConfig(schema_version=1), "test", None, "test", False)
        with (
            patch("darnit.cli._load_operator_config", return_value=operator),
            patch.object(HarnessRun, "build_default_resolver", return_value=AnswerResolver()),
            patch.object(HarnessRun, "_check_credentials", return_value=None),
            patch.object(HarnessRun, "_initial_audit", blocked_audit),
        ):
            raise SystemExit(main(["harness", sys.argv[1], "--total-run-timeout", "1"]))
        """)
    try:
        result = subprocess.run(
            [sys.executable, "-c", script, str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=12,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("The CLI remained alive after the harness timeout")

    assert result.returncode == int(HarnessExitCode.INTERNAL_ERROR), result.stderr
    assert "audit started" in result.stdout
    assert "audit exceeded total-run timeout of 1s" in result.stderr
    assert "Traceback" not in result.stderr
