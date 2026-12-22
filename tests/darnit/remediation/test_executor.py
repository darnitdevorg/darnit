"""Tests for the declarative remediation executor."""

import tempfile

import pytest

from darnit.config.framework_schema import (
    HandlerInvocation,
    RemediationConfig,
)
from darnit.remediation.executor import RemediationExecutor, RemediationResult


class TestRemediationResult:
    """Test RemediationResult dataclass."""

    def test_success_result(self):
        """Test creating a success result."""
        result = RemediationResult(
            success=True,
            message="File created: SECURITY.md",
            control_id="OSPS-VM-02.01",
            remediation_type="file_create",
            dry_run=False,
            details={"path": "SECURITY.md"},
        )
        assert result.success
        assert "File created" in result.message
        assert result.control_id == "OSPS-VM-02.01"

    def test_dry_run_result(self):
        """Test dry run result."""
        result = RemediationResult(
            success=True,
            message="Would create file: SECURITY.md",
            control_id="OSPS-VM-02.01",
            remediation_type="file_create",
            dry_run=True,
            details={"path": "SECURITY.md"},
        )
        assert result.dry_run
        assert "Would" in result.message


class TestRemediationExecutor:
    """Test RemediationExecutor class."""

    def test_init_with_detection(self):
        """Test executor initialization."""
        executor = RemediationExecutor(
            local_path=".",
            owner="test-owner",
            repo="test-repo",
        )
        assert executor.owner == "test-owner"
        assert executor.repo == "test-repo"

    def test_variable_substitution(self):
        """Test variable substitution in templates."""
        executor = RemediationExecutor(
            local_path="/tmp/test",
            owner="myorg",
            repo="myrepo",
            default_branch="main",
        )

        text = "Contact security@<< OWNER >>.github.io for << REPO >> issues"
        result = executor._substitute(text, "TEST-01")

        assert "security@myorg.github.io" in result
        assert "myrepo issues" in result

    def test_github_actions_expressions_preserved(self):
        """Test that GitHub Actions ${{ }} expressions pass through untouched."""
        executor = RemediationExecutor(
            local_path="/tmp/test",
            owner="myorg",
            repo="myrepo",
        )

        text = "artifact-name: sbom-${{ github.event.release.tag_name || 'snapshot' }}.spdx.json"
        result = executor._substitute(text, "TEST-01")

        assert "${{ github.event.release.tag_name || 'snapshot' }}" in result

    def test_shell_vars_preserved(self):
        """Test that shell $VAR expressions pass through untouched."""
        executor = RemediationExecutor(
            local_path="/tmp/test",
            owner="myorg",
            repo="myrepo",
        )

        text = "echo $HOME and $PATH should not be substituted"
        result = executor._substitute(text, "TEST-01")

        assert "$HOME" in result
        assert "$PATH" in result

    def test_context_list_substitution_uses_spaces(self):
        """Test that list context values are joined with spaces (not commas).

        This is important for CODEOWNERS format which requires space-separated owners.
        """
        executor = RemediationExecutor(
            local_path="/tmp/test",
            owner="myorg",
            repo="myrepo",
        )
        executor._context_values = {
            "maintainers": ["@alice", "@bob", "@charlie"],
        }

        text = "* << context.maintainers >>"
        result = executor._substitute(text, "TEST-01")

        assert result == "* @alice @bob @charlie"

    def test_command_substitution(self):
        """Test variable substitution in commands."""
        executor = RemediationExecutor(
            local_path="/tmp/test-repo",
            owner="testorg",
            repo="testrepo",
            default_branch="main",
        )

        command = ["gh", "api", "/repos/<< OWNER >>/<< REPO >>/branches/<< BRANCH >>"]
        result = executor._substitute_command(command, "TEST-01")

        assert result == ["gh", "api", "/repos/testorg/testrepo/branches/main"]


class TestHandlerPipelineRemediation:
    """Test handler pipeline based remediations."""

    def test_handler_dry_run_fails_as_the_apply_would_fr021(self):
        """Test handler pipeline in dry run mode: a missing template fails the preview (FR-021)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
            )

            config = RemediationConfig(
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="TEST.md",
                        template="test_template",
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=True)

            assert not result.success, "FR-021: the preview runs the apply's logic, which has no content to write"
            assert result.dry_run
            assert result.remediation_type == "handler_pipeline"
            assert "Would execute" in result.message

    def test_multiple_handlers_dry_run_fail_as_the_apply_would_fr021(self):
        """Test multiple handlers in dry run mode: missing templates fail the preview (FR-021)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
            )

            config = RemediationConfig(
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="README.md",
                        template="readme_template",
                    ),
                    HandlerInvocation(
                        handler="file_create",
                        path="LICENSE",
                        template="license_template",
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=True)

            assert not result.success, "FR-021: the preview runs the apply's logic, which has no content to write"
            assert result.dry_run
            assert "2 remediation handler(s)" in result.message

    def test_unknown_handler_fails(self):
        """Test that referencing an unknown handler returns failure."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
            )

            config = RemediationConfig(
                handlers=[
                    HandlerInvocation(
                        handler="nonexistent_handler",
                    ),
                ],
            )

            # FR-021: the preview looks the handler up as the apply does; it
            # no longer only lists handler names.
            for dry_run in (True, False):
                result = executor.execute("TEST-01", config, dry_run=dry_run)

                assert not result.success
                details = result.details.get("handlers", [])
                assert any("not found" in h.get("message", "") for h in details)
                assert [item.previewable for item in result.plan] == [False]


class TestNoRemediationConfig:
    """Test handling of missing remediation configs."""

    def test_no_handlers_configured(self):
        """Test handling when no remediation handlers are configured."""
        executor = RemediationExecutor(local_path=".")

        config = RemediationConfig()

        result = executor.execute("TEST-01", config, dry_run=True)

        assert not result.success
        assert result.remediation_type == "none"
        assert "No remediation handlers configured" in result.message

    def test_empty_handlers_list(self):
        """Test handling when handlers list is explicitly empty."""
        executor = RemediationExecutor(local_path=".")

        config = RemediationConfig(handlers=[])

        result = executor.execute("TEST-01", config, dry_run=True)

        assert not result.success
        assert result.remediation_type == "none"


class TestHandlerInconclusiveHandling:
    """Test that INCONCLUSIVE from manual handlers does not cause failure."""

    def test_file_create_pass_plus_manual_inconclusive_succeeds(self):
        """Remediation with file_create (PASS) + manual (INCONCLUSIVE) returns success=True."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
            )

            config = RemediationConfig(
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="TEST.md",
                        content="# Test file",
                    ),
                    HandlerInvocation(
                        handler="manual",
                        steps=["Review the created file"],
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=False)

            assert result.success
            assert result.remediation_type == "handler_pipeline"
            handlers = result.details.get("handlers", [])
            assert len(handlers) == 2
            assert handlers[0]["status"] == "pass"
            assert handlers[1]["status"] == "inconclusive"

    def test_handler_returning_fail_causes_failure(self):
        """Remediation with a handler returning FAIL returns success=False."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
            )

            # file_create with no content and no template → ERROR
            config = RemediationConfig(
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="TEST.md",
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=False)

            assert not result.success

    def test_only_manual_handlers_succeeds(self):
        """Remediation with only manual handlers (INCONCLUSIVE) returns success=True."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
            )

            config = RemediationConfig(
                handlers=[
                    HandlerInvocation(
                        handler="manual",
                        steps=["Step 1: Do something", "Step 2: Verify"],
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=False)

            assert result.success
            handlers = result.details.get("handlers", [])
            assert len(handlers) == 1
            assert handlers[0]["status"] == "inconclusive"


class TestExecutorWhenClause:
    """Test when clause filtering in remediation executor."""

    def test_strategy_all_runs_all_matching(self):
        """strategy='all' runs all handlers whose when clause matches."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
                context_values={"primary_language": "python"},
            )

            config = RemediationConfig(
                strategy="all",
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="A.md",
                        content="# A",
                        when={"primary_language": "python"},
                    ),
                    HandlerInvocation(
                        handler="file_create",
                        path="B.md",
                        content="# B",
                        when={"primary_language": "python"},
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=True)
            assert result.success
            assert len(result.details["handlers"]) == 2

    def test_strategy_all_skips_unmatched(self):
        """strategy='all' skips handlers whose when clause does not match."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
                context_values={"primary_language": "python"},
            )

            config = RemediationConfig(
                strategy="all",
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="A.md",
                        content="# A",
                        when={"primary_language": "python"},
                    ),
                    HandlerInvocation(
                        handler="file_create",
                        path="B.md",
                        content="# B",
                        when={"primary_language": "go"},
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=True)
            assert result.success
            # Only the python handler matches
            assert len(result.details["handlers"]) == 1

    def test_strategy_first_match_stops_after_first(self):
        """strategy='first_match' stops after the first matching handler."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
                context_values={"primary_language": "go"},
            )

            config = RemediationConfig(
                strategy="first_match",
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="A.md",
                        content="# A",
                        when={"primary_language": "go"},
                    ),
                    HandlerInvocation(
                        handler="file_create",
                        path="B.md",
                        content="# B",
                        when={"primary_language": "go"},
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=True)
            assert result.success
            # Only first matching handler executes
            assert len(result.details["handlers"]) == 1
            assert result.details["handlers"][0]["handler"] == "file_create"

    def test_strategy_first_match_skips_to_matching(self):
        """strategy='first_match' skips non-matching handlers, runs first match."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
                context_values={"primary_language": "python"},
            )

            config = RemediationConfig(
                strategy="first_match",
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="go.md",
                        content="# Go",
                        when={"primary_language": "go"},
                    ),
                    HandlerInvocation(
                        handler="file_create",
                        path="python.md",
                        content="# Python",
                        when={"primary_language": "python"},
                    ),
                    HandlerInvocation(
                        handler="file_create",
                        path="fallback.md",
                        content="# Fallback",
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=True)
            assert result.success
            assert len(result.details["handlers"]) == 1

    def test_strategy_first_match_no_match_returns_error(self):
        """strategy='first_match' with no matching handler returns failure."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
                context_values={"primary_language": "rust"},
            )

            config = RemediationConfig(
                strategy="first_match",
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="go.md",
                        content="# Go",
                        when={"primary_language": "go"},
                    ),
                    HandlerInvocation(
                        handler="file_create",
                        path="python.md",
                        content="# Python",
                        when={"primary_language": "python"},
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=True)
            assert not result.success
            assert "No applicable remediation" in result.message

    def test_when_with_languages_list_context(self):
        """when clause matches list-valued context (e.g., languages)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
                context_values={"languages": ["go", "typescript"]},
            )

            config = RemediationConfig(
                strategy="first_match",
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="go.md",
                        content="# Go",
                        when={"languages": "go"},
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=True)
            assert result.success


class TestScanValuesInWhenContext:
    """Test that scan_values are available for when-clause matching."""

    def test_scan_values_match_when_clause(self):
        """Scan values (e.g., scan.app_kusari_inspector) should be usable in when clauses."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
                scan_values={"scan.app_kusari_inspector": "true"},
            )

            config = RemediationConfig(
                strategy="first_match",
                handlers=[
                    HandlerInvocation(
                        handler="manual",
                        steps=["Kusari Inspector handles this"],
                        when={"scan.app_kusari_inspector": "true"},
                    ),
                    HandlerInvocation(
                        handler="file_create",
                        path="sast.yml",
                        content="# CodeQL fallback",
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=True)
            assert result.success
            handlers = result.details["handlers"]
            assert len(handlers) == 1
            assert handlers[0]["handler"] == "manual"

    def test_scan_values_fallback_when_not_present(self):
        """Without scan values, when clause doesn't match and falls through to default."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
                scan_values={},
            )

            config = RemediationConfig(
                strategy="first_match",
                handlers=[
                    HandlerInvocation(
                        handler="manual",
                        steps=["Kusari Inspector handles this"],
                        when={"scan.app_kusari_inspector": "true"},
                    ),
                    HandlerInvocation(
                        handler="file_create",
                        path="sast.yml",
                        content="# CodeQL fallback",
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=True)
            assert result.success
            handlers = result.details["handlers"]
            assert len(handlers) == 1
            assert handlers[0]["handler"] == "file_create"


class TestWhenFieldNotInHandlerConfig:
    """Test that 'when' is a Pydantic explicit field, not model_extra."""

    def test_when_not_in_model_extra(self):
        """when field should not leak into handler config dict (model_extra)."""
        inv = HandlerInvocation(
            handler="file_create",
            when={"primary_language": "go"},
            path="test.md",
            content="# Test",
        )
        config = dict(inv.model_extra or {})
        assert "when" not in config
        # when should be accessible as a field
        assert inv.when == {"primary_language": "go"}
        # model_extra should contain the handler-specific config
        assert config.get("path") == "test.md"
        assert config.get("content") == "# Test"

    def test_strategy_not_in_model_extra(self):
        """strategy field should not leak into model_extra."""
        config = RemediationConfig(
            strategy="first_match",
            handlers=[
                HandlerInvocation(handler="manual", steps=["Check"]),
            ],
        )
        assert config.strategy == "first_match"


class TestLlmEnhancePropagation:
    """Test that llm_enhance metadata is propagated from handler config to results."""

    def test_llm_enhance_propagated_on_success(self):
        """llm_enhance should appear in result details when file_create succeeds."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
            )

            config = RemediationConfig(
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="README.md",
                        content="# My Project\n\nA real description.",
                        llm_enhance="Customize this README for the project.",
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=False)

            assert result.success
            handlers = result.details["handlers"]
            assert len(handlers) == 1
            assert "llm_enhance" in handlers[0]
            assert handlers[0]["llm_enhance"]["prompt"] == "Customize this README for the project."
            assert handlers[0]["llm_enhance"]["file_path"] == "README.md"

    def test_llm_enhance_not_propagated_on_failure(self):
        """llm_enhance should NOT appear when the handler fails."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
            )

            # file_create with no content → ERROR, so llm_enhance should not propagate
            config = RemediationConfig(
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="README.md",
                        llm_enhance="Customize this.",
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=False)

            assert not result.success
            handlers = result.details["handlers"]
            assert "llm_enhance" not in handlers[0]

    def test_llm_enhance_absent_when_not_configured(self):
        """When no llm_enhance in config, result should not have it."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
            )

            config = RemediationConfig(
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="README.md",
                        content="# My Project",
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=False)

            assert result.success
            handlers = result.details["handlers"]
            assert "llm_enhance" not in handlers[0]

    def test_llm_enhance_not_propagated_in_dry_run(self):
        """In dry run mode, llm_enhance should not appear (handler not executed)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            executor = RemediationExecutor(
                local_path=tmpdir,
                owner="testorg",
                repo="testrepo",
            )

            config = RemediationConfig(
                handlers=[
                    HandlerInvocation(
                        handler="file_create",
                        path="README.md",
                        content="# My Project",
                        llm_enhance="Customize this.",
                    ),
                ],
            )

            result = executor.execute("TEST-01", config, dry_run=True)

            assert result.success
            handlers = result.details["handlers"]
            assert "llm_enhance" not in handlers[0]


class TestInRepoSymlinkWrites:
    """Regression tests for in-repository symlink targets (#1286)."""

    def _init_git_repo(self, path):
        import subprocess

        subprocess.run(["git", "init", "-q"], cwd=path, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=path, check=True)

    def test_modify_through_in_repo_symlink_keeps_link_and_updates_target(self, tmp_path):
        import subprocess

        from darnit.remediation.executor import FileChange, content_digest

        self._init_git_repo(tmp_path)
        target = tmp_path / "docs" / "THREAT_MODEL.md"
        target.parent.mkdir()
        target.write_text("old content\n", encoding="utf-8")
        link = tmp_path / "THREAT_MODEL.md"
        link.symlink_to("docs/THREAT_MODEL.md")
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)

        executor = RemediationExecutor(local_path=str(tmp_path), owner="testorg", repo="testrepo")
        change = FileChange(
            path="THREAT_MODEL.md",
            action="modify",
            content="new content\n",
            before_digest=content_digest(b"old content\n"),
        )
        applied = executor._write(change)

        assert applied.path == "docs/THREAT_MODEL.md"
        assert link.is_symlink()
        assert target.read_text(encoding="utf-8") == "new content\n"

    def test_planned_write_reports_symlink_target_path(self, tmp_path):
        import subprocess

        from darnit.remediation.executor import FileChange, content_digest

        self._init_git_repo(tmp_path)
        target = tmp_path / "docs" / "THREAT_MODEL.md"
        target.parent.mkdir()
        target.write_text("old content\n", encoding="utf-8")
        link = tmp_path / "THREAT_MODEL.md"
        link.symlink_to("docs/THREAT_MODEL.md")
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)

        executor = RemediationExecutor(local_path=str(tmp_path), owner="testorg", repo="testrepo")
        planned = executor._planned_write(
            FileChange(
                path="THREAT_MODEL.md",
                action="modify",
                content="new content\n",
                before_digest=content_digest(b"old content\n"),
            )
        )
        assert planned.path == "docs/THREAT_MODEL.md"
        assert planned.action == "modify"

    def test_uncommitted_target_change_detected_through_symlink(self, tmp_path):
        import subprocess

        from darnit.remediation.executor import FileChange, content_digest

        self._init_git_repo(tmp_path)
        target = tmp_path / "docs" / "THREAT_MODEL.md"
        target.parent.mkdir()
        target.write_text("old content\n", encoding="utf-8")
        link = tmp_path / "THREAT_MODEL.md"
        link.symlink_to("docs/THREAT_MODEL.md")
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)

        target.write_text("user edit\n", encoding="utf-8")
        executor = RemediationExecutor(local_path=str(tmp_path), owner="testorg", repo="testrepo")
        planned = executor._planned_write(
            FileChange(
                path="THREAT_MODEL.md",
                action="modify",
                content="new content\n",
                before_digest=content_digest(b"old content\n"),
            )
        )
        assert planned.action == "none"
        assert planned.reason == "user_changes_present"
        assert planned.path == "docs/THREAT_MODEL.md"

    def test_symlink_outside_repo_is_refused(self, tmp_path):
        from darnit.remediation.executor import FileChange, WriteRefused

        repo = tmp_path / "repo"
        repo.mkdir()
        self._init_git_repo(repo)
        outside = tmp_path / "outside.md"
        outside.write_text("secret\n", encoding="utf-8")
        (repo / "link.md").symlink_to(outside)

        executor = RemediationExecutor(local_path=str(repo), owner="testorg", repo="testrepo")
        with pytest.raises(WriteRefused, match="outside the repository"):
            executor._write(FileChange(path="link.md", action="create", content="bad\n"))

    def test_dangling_symlink_is_refused_for_create(self, tmp_path):
        import subprocess

        from darnit.remediation.executor import FileChange, WriteRefused

        self._init_git_repo(tmp_path)
        (tmp_path / "dangling.md").symlink_to("missing.md")
        subprocess.run(["git", "add", "dangling.md"], cwd=tmp_path, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "add dangling symlink"], cwd=tmp_path, check=True)

        executor = RemediationExecutor(local_path=str(tmp_path), owner="testorg", repo="testrepo")
        with pytest.raises(WriteRefused, match="exists"):
            executor._write(FileChange(path="dangling.md", action="create", content="new\n"))
        assert not (tmp_path / "missing.md").exists()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
