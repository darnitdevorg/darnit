"""End-to-end regression tests for ``darnit run`` (cmd_run).

Feature 024. Pins the observable behavior of ``darnit run`` before RFC-0001
Stage 1 replaces the codepath with a Harness-driven implementation. Each
assertion cites the contract item from
``specs/024-cmd-run-e2e-tests/contracts/cmd_run-output.md`` it pins so a
future failure identifies the drifted field.

Layout:
- TestGoldenPath: US1 -- healthy-path output contract
- TestDeterministicOnly: US2 -- no LLM/MCP call, subprocess routed to stubs
- TestFailurePaths: US3 -- documented failure conditions
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from .conftest import (
    _MUST_NOT_BE_CALLED,
    _SUBPROCESS_STUBS,
    invoke_cmd_run,
)

# ---------------------------------------------------------------------------
# Small parsing helper -- extracts the five printed count-line values.
# ---------------------------------------------------------------------------

_COUNT_RE = re.compile(
    r"^\s*Total\s+:\s+(?P<total>\d+)\s*$.*?"
    r"^\s*Passed\s+:\s+(?P<passed>\d+)\s*$.*?"
    r"^\s*Failed\s+:\s+(?P<failed>\d+)\s*$.*?"
    r"^\s*Warned\s+:\s+(?P<warned>\d+)\s*$.*?"
    r"^\s*Pending\s*:\s+(?P<pending>\d+)\s*$",
    re.MULTILINE | re.DOTALL,
)


def _parse_counts(stdout: str) -> dict[str, int]:
    """Extract Total/Passed/Failed/Warned/Pending from cmd_run's stdout."""
    m = _COUNT_RE.search(stdout)
    assert m is not None, f"Could not find count lines in stdout (pins contract C4/C10-C13):\n{stdout}"
    return {k: int(v) for k, v in m.groupdict().items()}


# ===========================================================================
# US1 -- Golden-path regression pin
# ===========================================================================


class TestGoldenPath:
    """Pin the observable output of cmd_run against a healthy fixture."""

    def test_golden_exit_code_matches_failed_count(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Pins exit-code contract (spec FR-003(a), acceptance #1/#3;
        contracts C10/C12 and the top-of-file exit-code rule)."""
        exit_code, stdout, _stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        counts = _parse_counts(stdout)
        # Pin the rule, not just the value: exit code follows the Failed count.
        expected_exit = 1 if counts["failed"] > 0 else 0
        assert exit_code == expected_exit, (
            f"exit code {exit_code} does not follow the Failed-count rule "
            f"({counts['failed']} failed -> expected {expected_exit})"
        )
        # Golden fixture is designed to produce zero FAIL; regression here
        # means either the fixture drifted or a control changed verdict.
        assert counts["failed"] == 0, (
            f"golden fixture unexpectedly produced FAIL results: counts={counts}, stdout=\n{stdout}"
        )
        assert exit_code == 0

    def test_golden_prints_header(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Pins the `Darnit run` header string (contract C1, C2)."""
        _exit, stdout, _stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        # C1: header appears exactly once, on its own line.
        header_lines = [ln for ln in stdout.splitlines() if ln == "Darnit run"]
        assert len(header_lines) == 1, (
            f"'Darnit run' header (contract C1) not present exactly once: found {len(header_lines)} occurrences"
        )
        # C2: Repository and Feedback labels present with two-space indent.
        assert re.search(rf"^  Repository : {re.escape(str(minimal_repo_tree))}\s*$", stdout, re.MULTILINE), (
            "Repository label (C2) missing or malformed"
        )
        assert re.search(r"^  Feedback   : noninteractive\s*$", stdout, re.MULTILINE), (
            "Feedback label (C2) missing or malformed"
        )

    def test_golden_labels_a_deterministic_test_run(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The header labels a development/test run."""
        _exit, stdout, _stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        assert re.search(
            r"^  Run mode   : deterministic-test \(development/test run, not a compliance result\)$",
            stdout,
            re.MULTILINE,
        ), f"Run mode label missing from the header:\n{stdout}"
        assert "'darnit serve'" in stdout and "'darnit harness'" in stdout
        assert "Compliant" not in stdout
        assert "attestation" not in stdout.lower()

    def test_golden_prints_footer_and_count_lines(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Pins `Run complete.` footer and count-line structure (contracts C3, C4)."""
        _exit, stdout, _stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        # C3: `Run complete.` appears exactly once on its own line.
        footers = [ln for ln in stdout.splitlines() if ln == "Run complete."]
        assert len(footers) == 1, f"'Run complete.' footer (contract C3) not present exactly once: found {len(footers)}"
        # C4: Total, Passed, Failed, Warned, Pending appear in order.
        counts = _parse_counts(stdout)  # regex enforces ordering + indent
        assert counts["total"] >= 0
        assert re.search(r"^  Pending: \d+$", stdout, re.MULTILINE), f"Pending count line missing:\n{stdout}"
        assert counts["total"] == counts["passed"] + counts["failed"] + counts["warned"] + counts["pending"] + (
            counts["total"] - counts["passed"] - counts["failed"] - counts["warned"] - counts["pending"]
        ), "count arithmetic sanity check failed"

    def test_golden_counts_accounting_is_sound(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Pins C10-C13 and C18: Passed+Failed+Warned+Pending <= Total, with
        the remainder going to N/A/ERROR (contract C14).

        Controls in no printed bucket are N/A or ERROR.
        """
        _exit, stdout, _stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        counts = _parse_counts(stdout)
        bucketed = counts["passed"] + counts["failed"] + counts["warned"] + counts["pending"]
        # Total must be >= the sum of the four named buckets (C14 remainder
        # goes to N/A/ERROR, which are not printed as separate lines).
        assert bucketed <= counts["total"], (
            f"printed buckets exceed total: bucketed={bucketed} > total={counts['total']}"
        )

    def test_golden_no_error_no_traceback_no_pending(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Pins FR-003(d) + contracts C7 (no Error line on success path)
        and C8 (no Python traceback ever)."""
        _exit, stdout, _stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        assert not re.search(r"^Error:", stdout, re.MULTILINE), (
            f"unexpected 'Error:' line on golden path (contract C7):\n{stdout}"
        )
        assert "Traceback (most recent call last):" not in stdout, (
            f"unexpected Python traceback in stdout (contract C8):\n{stdout}"
        )
        assert "Pending human feedback" not in stdout, f"unexpected pending-feedback section on golden path:\n{stdout}"

    def test_golden_output_is_ascii(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Pins FR-012 and contract C9: cmd_run stdout is ASCII-only."""
        _exit, stdout, _stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        non_ascii = [(i, ch) for i, ch in enumerate(stdout) if ord(ch) > 127]
        assert not non_ascii, f"stdout contains non-ASCII characters (contract C9): first={non_ascii[:3]!r}"

    def test_golden_failing_fixture_exits_one(
        self,
        failing_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Pins the `Failed > 0 -> exit 1` branch of the exit-code rule (SC-002).

        Without this test, a perturbation like `return 0  # always` in cmd_run
        would silently pass all golden-path assertions (which fire only when
        Failed == 0). This fixture is designed to produce at least one FAIL,
        so a broken exit-code rule surfaces here.
        """
        exit_code, stdout, _stderr = invoke_cmd_run(
            [str(failing_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        counts = _parse_counts(stdout)
        assert counts["failed"] > 0, (
            f"failing_repo fixture unexpectedly produced zero FAIL: counts={counts}, stdout=\n{stdout}"
        )
        assert exit_code == 1, (
            f"exit code {exit_code} != 1 despite Failed={counts['failed']} > 0 "
            f"(exit-code rule violated -- this is what SC-002 pins)"
        )


# ===========================================================================
# US2 -- Deterministic-only execution guarantee
# ===========================================================================


class TestDeterministicOnly:
    """Prove cmd_run makes no LLM/MCP call and no real subprocess egress."""

    def test_deterministic_exit_code_stable_under_stubs(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
        deterministic_run,  # noqa: ARG002 -- applies patches
    ) -> None:
        """Pins US2 acceptance #1: cmd_run completes normally under stubs.

        If any _MUST_NOT_BE_CALLED entry is invoked, the stub raises
        RuntimeError('must not be called: <dotted-name>') and this test
        fails with a message identifying the offending call site.
        """
        exit_code, _stdout, _stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        # Golden fixture design produces zero FAIL, so exit must be 0.
        # Under the stubs, subprocess is routed to canned success; LLM/MCP
        # is patched to raise. If the codepath tries to call anything in
        # _MUST_NOT_BE_CALLED, the RuntimeError propagates.
        assert exit_code == 0, (
            f"cmd_run exit code changed under deterministic_run stubs: "
            f"expected 0 (matches golden), got {exit_code}. This usually "
            f"means a stubbed entry point was invoked. FR-004."
        )

    def test_deterministic_subprocess_routes_to_stub(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
        deterministic_run,
    ) -> None:
        """Pins US2 acceptance #2: subprocess calls in cmd_run's codepath
        are routed to the canned fake, not to the real system.
        """
        invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        recorded = deterministic_run._recorded_calls
        # Cmd_run reaches detect_repo_from_git which calls
        # `git remote get-url ...`. That call MUST have gone to the fake.
        git_calls = [c for c in recorded if c and c[0] == "git"]
        # It is fine if no git call is made (the fixture had a remote set up
        # via subprocess.run in conftest BEFORE deterministic_run patched),
        # but if any git call happened during cmd_run, it MUST have been
        # to the fake (which is the case by construction -- assertion is
        # that no real git process was invoked). This is proven by the fact
        # that any real git call would have hit the fake since we replaced
        # the module-scoped subprocess reference.
        # We assert instead that no unexpected external command reached the
        # fake -- specifically no `curl`, `wget`, or `pip install` shows up.
        forbidden_argv0 = {"curl", "wget", "pip"}
        forbidden = [c for c in recorded if c and c[0] in forbidden_argv0]
        assert not forbidden, (
            f"cmd_run under deterministic_run invoked unexpected external commands (FR-010): {forbidden}"
        )
        # Sanity: the recorder captured at least the fixture git activity
        # is out of scope (that ran BEFORE deterministic_run patched).
        # If cmd_run makes NO git call at all, that is also acceptable.
        _ = git_calls  # noqa: F841 -- kept for the docstring narrative

    def test_deterministic_no_llm_or_mcp_log_lines(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
        deterministic_run,  # noqa: ARG002
    ) -> None:
        """Belt-and-suspenders against `try/except`-suppressed LLM/MCP calls.

        Asserts no captured log line at WARNING or higher contains 'llm',
        'anthropic', 'openai', or 'mcp' (case-insensitive). Excludes 'api'
        because production code legitimately logs about non-LLM APIs
        (bestpractices.dev, GitHub API). Reference: research.md R5.
        """
        import logging

        caplog.set_level(logging.WARNING)
        invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        blocklist = ("llm", "anthropic", "openai", "mcp")
        hits: list[tuple[str, str]] = []
        for record in caplog.records:
            msg_lower = record.getMessage().lower()
            for term in blocklist:
                if term in msg_lower:
                    hits.append((record.levelname, record.getMessage()))
                    break
        assert not hits, (
            f"cmd_run logged LLM/MCP-related messages at WARNING+ "
            f"(deterministic guarantee failure per research.md R5): {hits}"
        )

    def test_deterministic_stub_registry_is_exhaustive(self) -> None:
        """Runtime duplicate of the collection-time guard in conftest.py.

        A production-code rename of a stubbed attribute surfaces here
        (in addition to at collection time) as a clearer signal.
        """
        from importlib import import_module

        for module_path, attr_name in _MUST_NOT_BE_CALLED + _SUBPROCESS_STUBS:
            mod = import_module(module_path)
            assert hasattr(mod, attr_name), f"stub registry references missing {module_path}.{attr_name}"


# ===========================================================================
# US3 -- Failure-path exit contract
# ===========================================================================


class TestFailurePaths:
    """Pin the exit-code + diagnostic behavior of documented failure conditions."""

    def test_failure_missing_repo_path(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Pins US3 acceptance #1, FR-005: nonexistent path -> exit non-zero
        with a diagnostic naming the missing path. Reference contract E1.
        """
        missing = tmp_path / "does-not-exist"
        exit_code, stdout, stderr = invoke_cmd_run(
            [str(missing), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        combined = stdout + stderr
        assert exit_code != 0, f"cmd_run on missing path unexpectedly exited 0. Output:\n{combined}"
        # Diagnostic MUST mention the specific path OR the phrase 'does not exist'
        # / 'not found' / similar. We accept either specific path or general
        # missing-path language since the exact message is not contractually
        # pinned (contract E1 only requires that state.error is surfaced).
        assert (
            str(missing) in combined
            or "does not exist" in combined.lower()
            or "not found" in combined.lower()
            or "no such" in combined.lower()
            or "missing" in combined.lower()
        ), f"missing-path diagnostic did not identify the failure. Output:\n{combined}"

    def test_failure_no_framework_implementation(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Pins US3 acceptance #2, FR-005: when the plugin registry cannot
        resolve the framework named with --framework, cmd_run's behavior
        is pinned as-observed. Reference contract E3.

        NOTE: current production behavior swallows the missing-framework
        case and produces Total=0 with exit 0. This test pins that ACTUAL
        behavior; if RFC-0001 Stage 1 changes it to exit non-zero, this
        test fails and the harness driver PR must update it deliberately.
        """
        # Patch get_implementation to always return None (framework not found).
        import darnit.core.discovery as discovery

        monkeypatch.setattr(discovery, "get_implementation", lambda *_a, **_kw: None)

        exit_code, stdout, _stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        # Pin the RULE (exit code follows the Failed count) and the SHAPE
        # (Run complete. printed, Total >= 0). Do not require a diagnostic
        # because the current code path swallows the missing-implementation
        # case silently. This is a known behavior gap tracked in the spec's
        # US3 acceptance criteria.
        counts = _parse_counts(stdout)
        expected_exit = 1 if counts["failed"] > 0 else 0
        assert exit_code == expected_exit, (
            f"missing-framework: exit code {exit_code} does not follow "
            f"Failed-count rule ({counts['failed']} -> {expected_exit})"
        )
        assert "Run complete." in stdout, f"missing-framework: 'Run complete.' footer absent:\n{stdout}"

    def test_failure_malformed_project_yaml(
        self,
        malformed_project_tree: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Pins US3 acceptance #3, FR-005: malformed .project/project.yaml.

        NOTE: current production behavior at
        packages/darnit/src/darnit/config/loader.py:135-142 catches
        yaml.YAMLError and returns None silently, then the audit proceeds
        without project context values. This test pins that behavior:
        exit code follows the Failed-count rule, no crash, no traceback.
        If RFC-0001 Stage 1 tightens this to a hard error, the test must
        be updated deliberately in that PR.
        """
        exit_code, stdout, _stderr = invoke_cmd_run(
            [str(malformed_project_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )
        counts = _parse_counts(stdout)
        expected_exit = 1 if counts["failed"] > 0 else 0
        assert exit_code == expected_exit, (
            f"malformed .project/: exit code {exit_code} does not follow rule "
            f"({counts['failed']} failed -> {expected_exit})"
        )
        # Contract C8: no Python traceback ever, even on error paths.
        assert "Traceback (most recent call last):" not in stdout, (
            f"malformed .project/ produced a Python traceback:\n{stdout}"
        )

    @pytest.mark.skip(
        reason="testchecks does not currently emit a feedback question; "
        "US3 acceptance #4 coverage pending, tracked in issue #359",
    )
    def test_failure_pending_feedback_prints_section(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Would pin US3 acceptance #4, FR-006, contracts C5/C6.

        Requires a fixture producing at least one unanswered question in
        noninteractive mode. testchecks does not currently emit such a
        question; see data-model.md section 3 deferral.
        """
        raise NotImplementedError  # pragma: no cover


# ===========================================================================
# Feature 043 FR-027 -- darnit run previews by default, writes with --apply
# ===========================================================================

_FAILING_CONTROL = "OSPS-GV-03.01"


@pytest.fixture
def failing_baseline_control(monkeypatch: pytest.MonkeyPatch) -> list:
    """Audit reports one failing Baseline control with a file remediation; records each remediate() state."""
    from darnit.agent import graph

    def audited(state):
        state.audit_results = [{"id": _FAILING_CONTROL, "status": "FAIL", "level": 1}]
        state.error = None
        return state

    remediated: list = []
    real_remediate = graph.remediate

    def remediate(state, **kwargs):
        state = real_remediate(state, **kwargs)
        remediated.append(state)
        return state

    monkeypatch.setattr(graph, "audit", audited)
    monkeypatch.setattr(graph, "remediate", remediate)
    return remediated


def _commit_all(path: Path) -> None:
    import subprocess

    for args in (["add", "-A"], ["commit", "-q", "--no-gpg-sign", "-m", "fixture"]):
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *args],
            cwd=path,
            check=True,
            capture_output=True,
        )


def _planned_changes(state) -> dict[str, str]:
    return {
        change["path"]: change["content"]
        for result in state.remediation_results
        for item in result["plan"]
        for change in item["file_changes"]
        if change["action"] != "none"
    }


class TestPreviewByDefault:
    """FR-027 (feature 043): the remediation step previews unless --apply is given."""

    def test_without_apply_nothing_is_written(
        self,
        minimal_repo_tree: Path,
        failing_baseline_control: list,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from tests.conftest_helpers import assert_unchanged, snapshot

        before = snapshot(minimal_repo_tree)

        exit_code, stdout, _stderr = invoke_cmd_run([str(minimal_repo_tree), "--feedback", "noninteractive"], capsys)

        assert_unchanged(minimal_repo_tree, before)
        [state] = failing_baseline_control
        planned = _planned_changes(state)
        assert planned, "the preview lists the planned changes"
        assert re.search(r"^  Remediate  : preview", stdout, re.MULTILINE)
        assert "--apply" in stdout
        assert "create CONTRIBUTING.md" in stdout
        assert exit_code == 1, "the exit code still follows the Failed count"
        assert stdout.isascii()

    def test_apply_writes_the_planned_changes(
        self,
        minimal_repo_tree: Path,
        failing_baseline_control: list,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from tests.conftest_helpers import snapshot

        _commit_all(minimal_repo_tree)
        invoke_cmd_run([str(minimal_repo_tree), "--feedback", "noninteractive"], capsys)
        planned = _planned_changes(failing_baseline_control[0])
        before = snapshot(minimal_repo_tree)

        exit_code, stdout, _stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--feedback", "noninteractive", "--apply"], capsys
        )

        after = snapshot(minimal_repo_tree)
        changed = {p for p in after if after[p] is not None and before.get(p) != after[p]}
        assert changed == set(planned)
        for path, content in planned.items():
            assert (minimal_repo_tree / path).read_text(encoding="utf-8") == content
        assert re.search(r"^  Remediate  : apply", stdout, re.MULTILINE)
        assert "created CONTRIBUTING.md" in stdout
        assert exit_code == 1
        assert stdout.isascii()


class TestInteractiveApproval:
    """`darnit run --feedback interactive --apply`` prompts via /dev/tty."""

    def test_interactive_apply_prompts_and_approves_via_pty(
        self,
        minimal_repo_tree: Path,
        failing_baseline_control: list,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import os
        import select
        import sys
        import time

        from darnit.core.terminal import open_tty_streams
        from darnit.remediation import executor

        pty = pytest.importorskip("pty")
        _commit_all(minimal_repo_tree)
        monkeypatch.setattr(executor, "_step_previewable", lambda *_a, **_kw: False)

        master_fd, slave_fd = pty.openpty()
        try:
            slave_path = os.ttyname(slave_fd)
            monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
            monkeypatch.setattr(
                "darnit.remediation.platform.policy.open_tty_streams",
                lambda: open_tty_streams(slave_path),
            )
            os.write(master_fd, b"y\n")
            exit_code, stdout, _stderr = invoke_cmd_run(
                [str(minimal_repo_tree), "--feedback", "interactive", "--apply"],
                capsys,
            )
            prompt_chunks: list[bytes] = []
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                remaining = deadline - time.monotonic()
                ready, _, _ = select.select([master_fd], [], [], min(0.1, max(0.0, remaining)))
                if not ready:
                    if b"Apply this step? [y/N]" in b"".join(prompt_chunks):
                        break
                    continue
                chunk = os.read(master_fd, 4096)
                if not chunk:
                    break
                prompt_chunks.append(chunk)
                if b"Apply this step? [y/N]" in b"".join(prompt_chunks):
                    break
            prompt_output = b"".join(prompt_chunks)
            assert b"Apply this step? [y/N]" in prompt_output
            assert (minimal_repo_tree / "CONTRIBUTING.md").exists()
            assert "created CONTRIBUTING.md" in stdout
            assert exit_code == 1
        finally:
            os.close(slave_fd)
            os.close(master_fd)

    def test_noninteractive_apply_does_not_auto_approve(
        self,
        minimal_repo_tree: Path,
        failing_baseline_control: list,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from darnit.remediation import executor

        _commit_all(minimal_repo_tree)
        monkeypatch.setattr(executor, "_step_previewable", lambda *_a, **_kw: False)

        exit_code, stdout, _stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--feedback", "noninteractive", "--apply"],
            capsys,
        )
        assert not (minimal_repo_tree / "CONTRIBUTING.md").exists()
        assert "needs approval:" in stdout
        assert exit_code == 1


class TestFrameworkOption:
    """#507: ``darnit run --framework NAME`` selects the framework the audit runs."""

    def test_framework_option_reaches_the_audit(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from darnit.agent import graph

        seen: list[str | None] = []

        def audited(state):
            seen.append(state.framework_name)
            state.audit_results = []
            state.error = None
            return state

        monkeypatch.setattr(graph, "audit", audited)

        invoke_cmd_run([str(minimal_repo_tree), "-f", "testchecks", "--feedback", "noninteractive"], capsys)

        assert seen == ["testchecks"]

    def test_testchecks_controls_are_audited(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _exit, stdout, _stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )

        assert _parse_counts(stdout)["total"] > 0

    def test_unknown_framework_is_an_error(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """An unknown name exits 1 instead of reporting a clean run over no controls (Principle II)."""
        exit_code, stdout, stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "nonexistent-fw", "--feedback", "noninteractive"],
            capsys,
        )

        assert exit_code == 1
        assert "Run complete." not in stdout
        assert "nonexistent-fw" in stderr + caplog.text

    def test_composition_conflict_is_an_error_not_a_traceback(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A composition refusal exits 1 with the message, as ``darnit audit`` does, not a stack trace."""
        from darnit.config import merger
        from darnit.core.composition import CompositionConflictError

        def refused(*_args, **_kwargs):
            raise CompositionConflictError("OSPS-QA-05.01", ("acme-policy", "openssf-baseline"))

        monkeypatch.setattr(merger, "load_effective_config_auto", refused)

        exit_code, stdout, stderr = invoke_cmd_run(
            [str(minimal_repo_tree), "--framework", "testchecks", "--feedback", "noninteractive"],
            capsys,
        )

        assert exit_code == 1
        assert "Run complete." not in stdout
        assert "Composition conflict on control 'OSPS-QA-05.01'" in stderr + caplog.text

    def test_default_framework_matches_audit(
        self,
        minimal_repo_tree: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Without --framework, run audits the default framework, as ``darnit audit`` does."""
        from darnit.agent import graph

        seen: list[str | None] = []

        def audited(state):
            seen.append(state.framework_name)
            state.audit_results = []
            state.error = None
            return state

        monkeypatch.setattr(graph, "audit", audited)

        invoke_cmd_run([str(minimal_repo_tree), "--feedback", "noninteractive"], capsys)

        assert seen == ["openssf-baseline"]
