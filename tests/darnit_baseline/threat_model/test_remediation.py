"""Tests for the threat model remediation handler.

The handler never writes (feature 043, framework-design 4.2): it returns its
files as ``FileChange`` entries. ``_run`` checks that, then writes the planned
files as the remediation executor would, so the content tests read them back.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

from darnit.remediation.plan import FileChange, content_digest
from darnit.sieve.handler_registry import (
    HandlerContext,
    HandlerResult,
    HandlerResultStatus,
)
from darnit_baseline.threat_model.remediation import generate_threat_model_handler
from tests.conftest_helpers import snapshot


def _make_context(tmp_path: str) -> HandlerContext:
    return HandlerContext(
        local_path=tmp_path,
        owner="test-org",
        repo="test-repo",
        control_id="OSPS-SA-03.02",
    )


def _planned(result: HandlerResult) -> dict[str, FileChange]:
    return {c["path"]: FileChange.model_validate(c) for c in result.evidence.get("file_changes", [])}


def _run(config: dict, context: HandlerContext) -> HandlerResult:
    root = Path(context.local_path)
    before = snapshot(root)
    result = generate_threat_model_handler(config, context)
    assert snapshot(root) == before, "the handler must not write"
    for change in _planned(result).values():
        if change.changes:
            target = root / change.path
            if change.action == "delete":
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(change.content or "", encoding="utf-8")
    return result


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
    )


def _commit_all(repo: Path) -> None:
    if not (repo / ".git").exists():
        _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--no-gpg-sign", "-m", "commit")


class TestDynamicGeneration:
    """Verify handler produces dynamic content."""

    def test_generates_dynamic_report(self, tmp_path):
        config = {"path": "THREAT_MODEL.md", "overwrite": False}
        context = _make_context(str(tmp_path))

        # Create a minimal repo structure so discovery has something to scan
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "app.py").write_text("# empty app\n")

        result = _run(config, context)
        assert result.status == HandlerResultStatus.PASS
        assert "THREAT_MODEL.md" in result.message

        report_path = tmp_path / "THREAT_MODEL.md"
        assert report_path.exists()
        content = report_path.read_text()
        assert "Threat Model Report" in content
        assert "Top Risks" in content

    def test_writes_report_even_with_no_assets(self, tmp_path):
        config = {"path": "THREAT_MODEL.md", "overwrite": False}
        context = _make_context(str(tmp_path))

        # Empty repo — no discoverable assets
        result = _run(config, context)
        assert result.status == HandlerResultStatus.PASS

        report_path = tmp_path / "THREAT_MODEL.md"
        assert report_path.exists()
        content = report_path.read_text()
        # Report should still be valid Markdown with STRIDE sections
        assert "Threat Model Report" in content


class TestOverwriteBehavior:
    """Verify overwrite flag is respected."""

    def test_skips_when_file_exists_and_overwrite_false(self, tmp_path):
        report_path = tmp_path / "THREAT_MODEL.md"
        report_path.write_text("existing content")

        config = {"path": "THREAT_MODEL.md", "overwrite": False}
        context = _make_context(str(tmp_path))

        result = _run(config, context)
        assert result.status == HandlerResultStatus.PASS
        assert "already exists" in result.message
        assert result.evidence.get("action") == "skipped"
        # Content should be unchanged
        assert report_path.read_text() == "existing content"

    def test_regenerates_when_overwrite_true(self, tmp_path):
        report_path = tmp_path / "THREAT_MODEL.md"
        report_path.write_text("old content")
        _commit_all(tmp_path)

        config = {"path": "THREAT_MODEL.md", "overwrite": True}
        context = _make_context(str(tmp_path))

        result = _run(config, context)
        assert result.status == HandlerResultStatus.PASS
        assert _planned(result)["THREAT_MODEL.md"].action == "modify"
        assert report_path.read_text() != "old content"
        assert "Threat Model Report" in report_path.read_text()

    def test_overwrite_leaves_a_file_git_does_not_track(self, tmp_path):
        (tmp_path / ".gitignore").write_text("THREAT_MODEL.md\n")
        _commit_all(tmp_path)
        report_path = tmp_path / "THREAT_MODEL.md"
        report_path.write_text("ignored, hand-written")

        result = _run({"path": "THREAT_MODEL.md", "overwrite": True}, _make_context(str(tmp_path)))

        assert result.status == HandlerResultStatus.PASS
        change = _planned(result)["THREAT_MODEL.md"]
        assert (change.action, change.reason) == ("none", "already_exists")
        assert report_path.read_text() == "ignored, hand-written"

    def test_overwrite_outside_git_leaves_existing_files(self, tmp_path):
        report_path = tmp_path / "THREAT_MODEL.md"
        report_path.write_text("old content")

        result = _run({"path": "THREAT_MODEL.md", "overwrite": True}, _make_context(str(tmp_path)))

        assert _planned(result)["THREAT_MODEL.md"].action == "none"
        assert report_path.read_text() == "old content"


class TestContainment:
    """Every planned path stays inside the repository (framework-design 4.2)."""

    def test_path_leaving_the_repository_is_refused(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()

        result = _run({"path": "../escaped.md"}, _make_context(str(repo)))

        assert result.status == HandlerResultStatus.ERROR
        assert not (tmp_path / "escaped.md").exists()

    def test_symlinked_directory_leading_outside_is_refused(self, tmp_path):
        repo = tmp_path / "repo"
        outside = tmp_path / "outside"
        repo.mkdir()
        outside.mkdir()
        (repo / "docs").symlink_to(outside)

        result = _run({"path": "docs/threatmodel/SUMMARY.md"}, _make_context(str(repo)))

        assert result.status == HandlerResultStatus.ERROR
        assert "outside the repository" in result.message
        assert _planned(result) == {}
        assert list(outside.iterdir()) == []


class TestFilesNextToTheSummary:
    """A file next to SUMMARY.md is replaced only when that SUMMARY.md is darnit's (#1367)."""

    SUMMARY = "docs/threatmodel/SUMMARY.md"
    DATA_FLOW = "docs/threatmodel/data-flow.md"

    def _repo(self, tmp_path: Path, summary: str | None = None) -> Path:
        repo = tmp_path / "repo"
        (repo / "src").mkdir(parents=True)
        (repo / "src" / "app.py").write_text(
            "import subprocess\n\n\ndef run(cmd):\n    return subprocess.run(cmd, shell=True)\n"
        )
        if summary is None:
            _run({"path": self.SUMMARY}, _make_context(str(repo)))
        else:
            (repo / "docs" / "threatmodel").mkdir(parents=True)
            (repo / self.SUMMARY).write_text(summary)
            (repo / self.DATA_FLOW).write_text("# Data flow (hand written)\n")
        _commit_all(repo)
        return repo

    def _scratch(self, tmp_path: Path, repo: Path) -> Path:
        scratch = tmp_path / "scratch"
        shutil.copytree(repo, scratch, ignore=shutil.ignore_patterns(".git"))
        return scratch

    def _plan(self, repo: Path, scratch: Path | None = None) -> dict[str, FileChange]:
        context = _make_context(str(repo))
        context.scratch_path = str(scratch) if scratch else None
        before = snapshot(repo)
        result = generate_threat_model_handler({"path": self.SUMMARY, "overwrite": True}, context)
        assert snapshot(repo) == before, "the handler must not write"
        assert result.status == HandlerResultStatus.PASS, result.message
        return _planned(result)

    def _seed_stale_page(self, repo: Path, query_id: str = "python.obsolete.old") -> str:
        slug = query_id.replace(".", "-")
        raw_path = repo / "docs" / "threatmodel" / "raw-findings.json"
        data = json.loads(raw_path.read_text(encoding="utf-8"))
        data["findings"].append({"query_id": query_id})
        raw_path.write_text(json.dumps(data), encoding="utf-8")
        stale = repo / "docs" / "threatmodel" / "findings" / f"{slug}.md"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text("# Old finding\n", encoding="utf-8")
        _commit_all(repo)
        return f"docs/threatmodel/findings/{slug}.md"

    def test_removed_previous_finding_is_planned_for_deletion(self, tmp_path: Path) -> None:
        repo = self._repo(tmp_path)
        relative = self._seed_stale_page(repo)

        change = self._plan(repo)[relative]

        assert change.action == "delete"
        assert change.before_digest == content_digest("# Old finding\n")
        assert (repo / relative).read_text(encoding="utf-8") == "# Old finding\n"

    def test_stale_page_with_uncommitted_edits_is_kept_and_reported(self, tmp_path: Path) -> None:
        repo = self._repo(tmp_path)
        relative = self._seed_stale_page(repo)
        edited = "# Old finding\n\nReview notes.\n"
        (repo / relative).write_text(edited, encoding="utf-8")

        change = self._plan(repo)[relative]

        assert (change.action, change.reason) == ("none", "user_changes_present")
        assert (repo / relative).read_text(encoding="utf-8") == edited

    def test_unlisted_hand_written_findings_page_is_not_deleted(self, tmp_path: Path) -> None:
        repo = self._repo(tmp_path)
        notes = repo / "docs" / "threatmodel" / "findings" / "notes.md"
        notes.write_text("# Hand-written notes\n", encoding="utf-8")
        _commit_all(repo)

        changes = self._plan(repo)

        assert "docs/threatmodel/findings/notes.md" not in changes
        assert notes.read_text(encoding="utf-8") == "# Hand-written notes\n"

    def test_no_previous_raw_findings_does_not_plan_deletions(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        summary = repo / "docs" / "threatmodel" / "SUMMARY.md"
        summary.parent.mkdir(parents=True)
        summary.write_text("<!-- darnit:verification-prompt-block -->\n", encoding="utf-8")
        old_page = summary.parent / "findings" / "old.md"
        old_page.parent.mkdir()
        old_page.write_text("# Old\n", encoding="utf-8")
        _commit_all(repo)

        changes = self._plan(repo)

        assert changes.get("docs/threatmodel/findings/old.md") is None
        assert old_page.read_text(encoding="utf-8") == "# Old\n"

    def test_stale_symbolic_link_is_kept_and_reported(self, tmp_path: Path) -> None:
        repo = self._repo(tmp_path)
        relative = self._seed_stale_page(repo)
        page = repo / relative
        page.unlink()
        target = repo / "target.md"
        target.write_text("# Target\n", encoding="utf-8")
        page.symlink_to(target)
        _commit_all(repo)

        change = self._plan(repo)[relative]

        assert (change.action, change.reason) == ("none", "symbolic_link")
        assert page.is_symlink()
        assert target.read_text(encoding="utf-8") == "# Target\n"

    def test_stale_page_reads_and_checks_the_scratch_overlay(self, tmp_path: Path) -> None:
        repo = self._repo(tmp_path)
        relative = self._seed_stale_page(repo)
        scratch = self._scratch(tmp_path, repo)
        scratch_page = scratch / relative
        scratch_page.write_text("# Scratch version\n", encoding="utf-8")
        (scratch / "docs" / "threatmodel" / "raw-findings.json").write_text('{"findings": []}\n', encoding="utf-8")

        change = self._plan(repo, scratch)[relative]

        assert change.action == "delete"
        assert change.before_digest == content_digest("# Scratch version\n")
        assert scratch_page.read_text(encoding="utf-8") == "# Scratch version\n"

    def test_hand_written_file_next_to_a_hand_written_summary_is_kept(self, tmp_path):
        repo = self._repo(tmp_path, summary="# Our threat model\n")

        change = self._plan(repo)[self.DATA_FLOW]

        assert (change.action, change.reason) == ("none", "already_exists")

    def test_files_next_to_a_darnit_summary_are_replaced(self, tmp_path):
        repo = self._repo(tmp_path)
        (repo / self.DATA_FLOW).write_text("# Data flow\n\nOld.\n")
        _commit_all(repo)

        assert self._plan(repo)[self.DATA_FLOW].action == "modify"

    def test_the_scratch_tree_summary_decides_when_it_is_not_darnits(self, tmp_path):
        repo = self._repo(tmp_path)
        scratch = self._scratch(tmp_path, repo)
        (scratch / self.SUMMARY).write_text("# Our threat model\n")
        (scratch / self.DATA_FLOW).write_text("# Data flow (hand written)\n")

        change = self._plan(repo, scratch)[self.DATA_FLOW]

        assert (change.action, change.reason) == ("none", "already_exists")

    def test_the_scratch_tree_summary_decides_when_it_is_darnits(self, tmp_path):
        repo = self._repo(tmp_path, summary="# Our threat model\n")
        scratch = self._scratch(tmp_path, repo)
        (scratch / self.SUMMARY).write_text("# Threat Model Report\n\n<!-- darnit:verification-prompt-block -->\n")

        assert self._plan(repo, scratch)[self.DATA_FLOW].action == "modify"


class TestEdgeCases:
    """Verify edge case handling."""

    def test_error_when_no_path_specified(self, tmp_path):
        config = {}
        context = _make_context(str(tmp_path))

        result = _run(config, context)
        assert result.status == HandlerResultStatus.ERROR
        assert "No path" in result.message

    def test_creates_parent_directories(self, tmp_path):
        config = {"path": "docs/security/THREAT_MODEL.md", "overwrite": False}
        context = _make_context(str(tmp_path))

        result = _run(config, context)
        assert result.status == HandlerResultStatus.PASS
        assert (tmp_path / "docs" / "security" / "THREAT_MODEL.md").exists()


class TestFallbackBehavior:
    """Verify the template fallback when the new pipeline fails.

    The handler has two tiers:
    1. Primary: ``_run_ts_pipeline`` (tree-sitter discovery + new generator)
    2. Fallback: the static template passed as ``config["content"]``
    """

    def _force_pipeline_failure(self):
        """Patch the new pipeline to return result=None (pipeline failure)."""
        from darnit_baseline.threat_model.remediation import _TsRunOutput

        return patch(
            "darnit_baseline.threat_model.remediation._run_ts_pipeline",
            return_value=_TsRunOutput(
                result=None,
                ranked=[],
                groups=[],
                evidence={
                    "file_scan_stats": {},
                    "entry_point_count": 0,
                    "data_store_count": 0,
                    "candidate_finding_count": 0,
                    "opengrep_available": False,
                    "opengrep_degraded_reason": "test fixture",
                },
                failure_reason="forced for test",
            ),
        )

    def test_falls_back_to_template_on_pipeline_failure(self, tmp_path):
        template_content = "# Static Template\nGeneric threat model content"
        config = {
            "path": "THREAT_MODEL.md",
            "overwrite": False,
            "content": template_content,
        }
        context = _make_context(str(tmp_path))

        with self._force_pipeline_failure():
            result = _run(config, context)

        assert result.status == HandlerResultStatus.PASS
        assert "template" in result.message.lower()
        assert result.evidence.get("action") == "created_from_template"

        report_path = tmp_path / "THREAT_MODEL.md"
        assert report_path.read_text() == template_content

    def test_fallback_message_mentions_reason(self, tmp_path):
        config = {
            "path": "THREAT_MODEL.md",
            "content": "fallback content",
        }
        context = _make_context(str(tmp_path))

        with self._force_pipeline_failure():
            result = _run(config, context)

        assert "template" in result.message.lower()
        assert result.evidence.get("fallback_reason") is not None

    def test_error_when_pipeline_fails_and_no_template(self, tmp_path):
        config = {"path": "THREAT_MODEL.md"}
        context = _make_context(str(tmp_path))

        with self._force_pipeline_failure():
            result = _run(config, context)

        assert result.status == HandlerResultStatus.ERROR
        assert "no template content" in result.message.lower() or "pipeline failed" in result.message.lower()

    def test_new_pipeline_is_primary_source(self, tmp_path):
        """When the tree-sitter pipeline succeeds, the draft comes from
        the new generator."""
        config = {"path": "THREAT_MODEL.md", "overwrite": False}
        context = _make_context(str(tmp_path))
        result = _run(config, context)

        assert result.status == HandlerResultStatus.PASS
        assert result.evidence.get("generator") == "multi_file_renderers"
        assert result.evidence.get("action") == "created"
        draft = (tmp_path / "THREAT_MODEL.md").read_text()
        assert "# Threat Model Report" in draft
        assert "## Verification Prompts" in draft
        assert "<!-- darnit:verification-prompt-block -->" in draft


class TestLlmVerificationFlag:
    """Explicit negative assertions per the handler contract:
    ``evidence["llm_verification_required"]`` must be True ONLY on
    ``action="created"`` and absent on every other path.
    """

    def test_flag_set_on_created_action(self, tmp_path):
        config = {"path": "THREAT_MODEL.md", "overwrite": False}
        context = _make_context(str(tmp_path))
        result = _run(config, context)
        assert result.evidence.get("action") == "created"
        assert result.evidence.get("llm_verification_required") is True

    def test_flag_absent_on_skip_action(self, tmp_path):
        # Pre-create a file so the handler skips.
        existing = tmp_path / "THREAT_MODEL.md"
        existing.write_text("pre-existing content")

        config = {"path": "THREAT_MODEL.md", "overwrite": False}
        context = _make_context(str(tmp_path))
        result = _run(config, context)
        assert result.evidence.get("action") == "skipped"
        assert "llm_verification_required" not in result.evidence
        # Also confirm the original content was preserved
        assert existing.read_text() == "pre-existing content"

    def test_flag_absent_on_template_fallback_action(self, tmp_path):
        from darnit_baseline.threat_model.remediation import _TsRunOutput

        template_content = "# Static Template"
        config = {
            "path": "THREAT_MODEL.md",
            "overwrite": False,
            "content": template_content,
        }
        context = _make_context(str(tmp_path))

        with patch(
            "darnit_baseline.threat_model.remediation._run_ts_pipeline",
            return_value=_TsRunOutput(
                result=None,
                ranked=[],
                groups=[],
                evidence={
                    "file_scan_stats": {},
                    "entry_point_count": 0,
                    "data_store_count": 0,
                    "candidate_finding_count": 0,
                    "opengrep_available": False,
                    "opengrep_degraded_reason": "forced",
                },
                failure_reason="forced for test",
            ),
        ):
            result = _run(config, context)

        assert result.evidence.get("action") == "created_from_template"
        assert "llm_verification_required" not in result.evidence

    def test_flag_absent_on_error(self, tmp_path):
        config = {"path": ""}  # empty path → ERROR
        context = _make_context(str(tmp_path))
        result = _run(config, context)
        assert result.status == HandlerResultStatus.ERROR
        assert "llm_verification_required" not in result.evidence


class TestComplianceCycleSC004:
    """SC-004 regression: a full audit → remediate → audit cycle must
    transition the SA-03.02 control from FAIL to PASS without manual
    intervention.

    Implemented at the handler level (not the full orchestrator) by
    invoking ``file_exists_handler`` with the exact paths from the
    SA-03.02 TOML locator. This is the logical equivalent of running
    the sieve's first pass: the control PASSES iff a file exists at one
    of the accepted paths.
    """

    ACCEPTED_PATHS = [
        "THREAT_MODEL.md",
        "docs/threat-model.md",
        "docs/security/threat-model.md",
    ]

    def _check_sa0302(self, local_path: str) -> HandlerResultStatus:
        """Run the SA-03.02 file_exists pass and return its status."""
        from darnit.sieve.builtin_handlers import file_exists_handler

        context = _make_context(local_path)
        result = file_exists_handler({"files": self.ACCEPTED_PATHS}, context)
        return result.status

    def test_full_audit_remediate_audit_cycle(self, tmp_path):
        from darnit.sieve.handler_registry import HandlerResultStatus as Status

        # Step 1 — initial audit: control FAILs because no file exists.
        status_before = self._check_sa0302(str(tmp_path))
        assert status_before == Status.FAIL, f"Expected SA-03.02 to FAIL on empty repo, got {status_before}"

        # Step 2 — remediate: handler writes THREAT_MODEL.md.
        config = {"path": "THREAT_MODEL.md", "overwrite": False}
        context = _make_context(str(tmp_path))
        result = _run(config, context)
        assert result.status == Status.PASS
        assert (tmp_path / "THREAT_MODEL.md").exists()

        # Step 3 — re-audit: control PASSes because the file now exists.
        status_after = self._check_sa0302(str(tmp_path))
        assert status_after == Status.PASS, f"Expected SA-03.02 to PASS after remediation, got {status_after}"

    def test_remediation_file_lands_at_locator_path(self, tmp_path):
        """The file must be written to one of the SA-03.02 locator paths
        so the `file_exists` pass can find it on re-audit."""
        config = {"path": "THREAT_MODEL.md", "overwrite": False}
        context = _make_context(str(tmp_path))
        result = _run(config, context)
        assert result.status == HandlerResultStatus.PASS

        # The written file must be at one of the accepted locator paths.
        written = [p for p in self.ACCEPTED_PATHS if (tmp_path / p).exists()]
        assert len(written) >= 1, f"Expected file at one of {self.ACCEPTED_PATHS}, found none"

    def test_second_remediation_run_is_idempotent(self, tmp_path):
        """Running remediation twice without overwrite=True should leave
        the original file untouched and still report PASS (action=skipped
        the second time)."""
        from darnit.sieve.handler_registry import HandlerResultStatus as Status

        config = {"path": "THREAT_MODEL.md", "overwrite": False}
        context = _make_context(str(tmp_path))

        first = _run(config, context)
        assert first.status == Status.PASS
        assert first.evidence.get("action") == "created"
        draft_first = (tmp_path / "THREAT_MODEL.md").read_text()

        second = _run(config, context)
        assert second.status == Status.PASS
        assert second.evidence.get("action") == "skipped"
        draft_second = (tmp_path / "THREAT_MODEL.md").read_text()

        assert draft_first == draft_second, "Skip path must leave the file byte-identical"

    def test_remediation_strips_opengrep_install_paths_from_files_and_contents(self, tmp_path):
        """Issue #776: Threat model generator must not write operator install paths
        into generated file paths, file contents, or raw JSON findings."""
        import json

        from darnit_baseline.threat_model.opengrep_runner import OpengrepResult

        (tmp_path / "app.py").write_text("@app.route('/test')\ndef test(): pass\n")
        fake_check_id = "Users.testoperator..local.share.darnit.packages.opengrep_rules.darnit.entry.flask-route"
        fake_og_result = OpengrepResult(
            available=True,
            findings=[
                {
                    "check_id": fake_check_id,
                    "path": str(tmp_path / "app.py"),
                    "start": {"line": 1, "col": 1},
                    "end": {"line": 2, "col": 10},
                    "extra": {
                        "message": "Flask route: /test -> test",
                        "severity": "INFO",
                        "metadata": {"stride": "tampering"},
                        "lines": "@app.route('/test')",
                    },
                }
            ],
            binary_used="opengrep",
            version="1.22.0",
        )

        config = {"path": "docs/threatmodel/THREAT_MODEL.md", "overwrite": False}
        context = _make_context(str(tmp_path))

        with patch("darnit_baseline.threat_model.ts_discovery._run_opengrep_enrichment", return_value=fake_og_result):
            result = _run(config, context)

        assert result.status == HandlerResultStatus.PASS
        file_changes = result.evidence.get("file_changes", [])

        # 1. No file change path contains the operator path or username
        for fc in file_changes:
            path = fc["path"]
            assert "testoperator" not in path, f"Operator name found in generated path: {path}"
            assert "opengrep_rules" not in path, f"Rules directory found in generated path: {path}"

        # 2. Detail file is generated with clean slug
        expected_finding_file = tmp_path / "docs" / "threatmodel" / "findings" / "darnit-entry-flask-route.md"
        assert expected_finding_file.exists(), "Expected clean finding detail file does not exist"

        # 3. SUMMARY.md links to clean slug
        summary_text = (tmp_path / "docs" / "threatmodel" / "THREAT_MODEL.md").read_text(encoding="utf-8")
        assert "darnit-entry-flask-route.md" in summary_text
        assert "testoperator" not in summary_text

        # 4. raw-findings.json has clean query_id
        raw_json_file = tmp_path / "docs" / "threatmodel" / "raw-findings.json"
        assert raw_json_file.exists()
        raw_data = json.loads(raw_json_file.read_text(encoding="utf-8"))
        query_ids = [f["query_id"] for f in raw_data.get("findings", [])]
        assert "darnit.entry.flask-route" in query_ids
        for qid in query_ids:
            assert "testoperator" not in qid


class TestExtraExcludes:
    """Verify extra_excludes TOML handler parameter is validated and forwarded."""

    def test_extra_excludes_excludes_configured_directories(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "app.py").write_text("import subprocess\nsubprocess.run(cmd, shell=True)\n")
        (tmp_path / "custom_generated").mkdir()
        (tmp_path / "custom_generated" / "gen.py").write_text("import subprocess\nsubprocess.run(cmd, shell=True)\n")

        config = {
            "path": "THREAT_MODEL.md",
            "overwrite": False,
            "extra_excludes": ["  custom_generated  ", ""],
        }
        result = _run(config, _make_context(str(tmp_path)))

        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["file_scan_stats"]["in_scope_files"] == 1
        assert result.evidence["file_scan_stats"]["excluded_dir_count"] == 1
        raw_json = (tmp_path / "raw-findings.json").read_text(encoding="utf-8")
        assert "src/app.py" in raw_json
        assert "custom_generated" not in raw_json

    def test_extra_excludes_invalid_type_returns_error(self, tmp_path):
        config = {
            "path": "THREAT_MODEL.md",
            "extra_excludes": [123],
        }
        result = generate_threat_model_handler(config, _make_context(str(tmp_path)))
        assert result.status == HandlerResultStatus.ERROR
        assert "extra_excludes" in result.message

    def test_extra_excludes_non_sequence_returns_error(self, tmp_path):
        config = {
            "path": "THREAT_MODEL.md",
            "extra_excludes": 42,
        }
        result = generate_threat_model_handler(config, _make_context(str(tmp_path)))
        assert result.status == HandlerResultStatus.ERROR
        assert "extra_excludes" in result.message


class TestRepoIdentityInRemediation:
    """Verifies that the threat model names the repository from the caller identity (fixes #754)."""

    def test_repo_identity_honored_in_remediation_summary_and_raw_json(self, tmp_path):
        repo_dir = tmp_path / "repo"
        repo_dir.mkdir()
        (repo_dir / "src").mkdir()
        (repo_dir / "src" / "app.py").write_text("# empty app\n")

        config = {"path": "docs/threatmodel/SUMMARY.md", "overwrite": True}
        context = HandlerContext(
            local_path=str(repo_dir),
            owner="whiskeytastingfoundation",
            repo="wtf-frontend",
            control_id="OSPS-SA-03.02",
        )
        result = _run(config, context)
        assert result.status == HandlerResultStatus.PASS

        summary_file = repo_dir / "docs" / "threatmodel" / "SUMMARY.md"
        assert summary_file.exists()
        summary_content = summary_file.read_text(encoding="utf-8")
        assert "| Repository | `whiskeytastingfoundation/wtf-frontend` |" in summary_content
        assert "| Repository | `repo` |" not in summary_content

        raw_json_file = repo_dir / "docs" / "threatmodel" / "raw-findings.json"
        assert raw_json_file.exists()
        raw_data = json.loads(raw_json_file.read_text(encoding="utf-8"))
        assert raw_data["metadata"]["repository"] == "whiskeytastingfoundation/wtf-frontend"

    def test_repo_identity_overrides_fork_origin_remote(self, tmp_path):
        repo_dir = tmp_path / "repo"
        repo_dir.mkdir()
        (repo_dir / "src").mkdir()
        (repo_dir / "src" / "app.py").write_text("# empty app\n")
        _git(repo_dir, "init")
        _git(repo_dir, "remote", "add", "origin", "git@github.com:myfork/wtf-frontend.git")

        config = {"path": "docs/threatmodel/SUMMARY.md", "overwrite": True}
        context = HandlerContext(
            local_path=str(repo_dir),
            owner="whiskeytastingfoundation",
            repo="wtf-frontend",
            control_id="OSPS-SA-03.02",
        )
        result = _run(config, context)
        assert result.status == HandlerResultStatus.PASS

        summary_file = repo_dir / "docs" / "threatmodel" / "SUMMARY.md"
        summary_content = summary_file.read_text(encoding="utf-8")
        assert "| Repository | `whiskeytastingfoundation/wtf-frontend` |" in summary_content
        assert "myfork/wtf-frontend" not in summary_content

        raw_json_file = repo_dir / "docs" / "threatmodel" / "raw-findings.json"
        raw_data = json.loads(raw_json_file.read_text(encoding="utf-8"))
        assert raw_data["metadata"]["repository"] == "whiskeytastingfoundation/wtf-frontend"
