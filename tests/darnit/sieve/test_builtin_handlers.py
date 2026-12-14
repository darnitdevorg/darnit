"""Unit tests for built-in sieve handlers.

Tests each handler function in builtin_handlers.py directly with real
HandlerContext objects and tmp_path fixtures. These are the handlers
that implementation authors study as examples — they should have solid
unit test coverage.
"""

import os
import subprocess
from pathlib import Path

import pytest

from darnit.core.llm_step import truncation_marker
from darnit.core.utils import clear_dir_entries_cache
from darnit.remediation.plan import FileChange
from darnit.sieve.builtin_handlers import (
    _resolve_regex_files,
    exec_handler,
    file_create_handler,
    file_exists_handler,
    llm_eval_handler,
    manual_steps_handler,
    project_update_handler,
    regex_handler,
)
from darnit.sieve.handler_registry import (
    HandlerContext,
    HandlerResult,
    HandlerResultStatus,
)
from darnit.sieve.orchestrator import _apply_cel_expr
from darnit.trust.judgments import missing_excerpts

# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture()
def ctx(tmp_path):
    """Create a HandlerContext rooted at tmp_path."""
    return HandlerContext(
        local_path=str(tmp_path),
        owner="testorg",
        repo="testrepo",
        default_branch="main",
        control_id="TEST-01",
    )


# =============================================================================
# file_exists_handler
# =============================================================================


class TestFileExistsHandler:
    """Tests for the file_exists built-in handler."""

    def test_pass_when_file_exists(self, tmp_path, ctx):
        (tmp_path / "README.md").write_text("# Hello")
        result = file_exists_handler({"files": ["README.md"]}, ctx)
        assert result.status == HandlerResultStatus.PASS
        assert result.confidence == 1.0
        assert result.evidence["relative_path"] == "README.md"

    def test_pass_with_glob_pattern(self, tmp_path, ctx):
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "SECURITY.md").write_text("policy")
        result = file_exists_handler({"files": ["docs/*.md"]}, ctx)
        assert result.status == HandlerResultStatus.PASS
        assert "SECURITY.md" in result.evidence["relative_path"]

    def test_fail_when_no_files_found(self, ctx):
        result = file_exists_handler({"files": ["MISSING.md", "ALSO_MISSING.txt"]}, ctx)
        assert result.status == HandlerResultStatus.FAIL
        assert result.evidence["files_checked"] == ["MISSING.md", "ALSO_MISSING.txt"]

    def test_inconclusive_when_no_files_specified(self, ctx):
        result = file_exists_handler({"files": []}, ctx)
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_inconclusive_when_files_key_missing(self, ctx):
        result = file_exists_handler({}, ctx)
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_pass_returns_first_match(self, tmp_path, ctx):
        (tmp_path / "README.md").write_text("# A")
        (tmp_path / "README.rst").write_text("B")
        result = file_exists_handler({"files": ["README.md", "README.rst"]}, ctx)
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["relative_path"] == "README.md"

    def test_pass_when_directory_exists(self, tmp_path, ctx):
        """file_exists_handler returns PASS for directories (e.g. .github/workflows)."""
        (tmp_path / ".github" / "workflows").mkdir(parents=True)
        result = file_exists_handler({"files": [".github/workflows"]}, ctx)
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["relative_path"] == ".github/workflows"

    def test_fail_when_directory_missing(self, tmp_path, ctx):
        """file_exists_handler returns FAIL for nonexistent directory."""
        result = file_exists_handler({"files": [".github/workflows"]}, ctx)
        assert result.status == HandlerResultStatus.FAIL

    def test_case_exact_rejection_on_case_insensitive_fs(self, tmp_path, ctx):
        """Case mismatch must fail even on case-insensitive filesystems (issue #645)."""
        clear_dir_entries_cache()
        (tmp_path / "README.md").write_text("# Readme")
        result_lower = file_exists_handler({"files": ["readme.md"]}, ctx)
        assert result_lower.status == HandlerResultStatus.FAIL

        result_upper = file_exists_handler({"files": ["README.md"]}, ctx)
        assert result_upper.status == HandlerResultStatus.PASS
        assert result_upper.evidence["relative_path"] == "README.md"

    def test_nested_case_exact_rejection(self, tmp_path, ctx):
        """Nested paths must match exact case component-by-component (issue #645)."""
        clear_dir_entries_cache()
        docs = tmp_path / "docs"
        docs.mkdir()
        (docs / "ARCHITECTURE.md").write_text("# Architecture")

        assert file_exists_handler({"files": ["docs/architecture.md"]}, ctx).status == HandlerResultStatus.FAIL
        assert file_exists_handler({"files": ["DOCS/ARCHITECTURE.md"]}, ctx).status == HandlerResultStatus.FAIL
        pass_res = file_exists_handler({"files": ["docs/ARCHITECTURE.md"]}, ctx)
        assert pass_res.status == HandlerResultStatus.PASS
        assert Path(pass_res.evidence["relative_path"]) == Path("docs/ARCHITECTURE.md")

    def test_glob_case_exact_match(self, tmp_path, ctx):
        """Glob patterns verify case against real directory entries (issue #645)."""
        clear_dir_entries_cache()
        docs = tmp_path / "docs"
        docs.mkdir()
        (docs / "ARCHITECTURE.md").write_text("# Architecture")

        res = file_exists_handler({"files": ["docs/*.md"]}, ctx)
        assert res.status == HandlerResultStatus.PASS
        assert Path(res.evidence["relative_path"]) == Path("docs/ARCHITECTURE.md")


class TestFileExistsHandlerDepthLimited:
    """Regression tests for issue #221 — depth-limited file discovery.

    The ``max_depth`` config field lets a pass walk subdirectories looking
    for non-glob patterns, so projects with nested manifests (e.g.,
    ``app-code/keys-v2/go.mod`` or ``backend/pyproject.toml``) are
    detected by controls like OSPS-BR-05.01 rather than failing. Default
    behavior (``max_depth=0``) is unchanged for backward compatibility.
    """

    def test_default_max_depth_root_only(self, tmp_path, ctx):
        """Without max_depth, only the repo root is checked (regression: bug)."""
        nested = tmp_path / "app-code" / "keys-v2"
        nested.mkdir(parents=True)
        (nested / "go.mod").write_text("module example")

        result = file_exists_handler({"files": ["go.mod"]}, ctx)

        # This is the bug from issue #221: file is present but not at root,
        # so the default-depth check misses it.
        assert result.status == HandlerResultStatus.FAIL

    def test_max_depth_2_finds_nested_manifest(self, tmp_path, ctx):
        """With max_depth=2, a manifest 2 levels deep is found."""
        nested = tmp_path / "app-code" / "keys-v2"
        nested.mkdir(parents=True)
        (nested / "go.mod").write_text("module example")

        result = file_exists_handler(
            {"files": ["go.mod"], "max_depth": 2}, ctx
        )

        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["relative_path"] == "app-code/keys-v2/go.mod"
        assert result.evidence["max_depth"] == 2

    def test_max_depth_finds_root_first(self, tmp_path, ctx):
        """Root match is preferred over nested when max_depth is set."""
        (tmp_path / "go.mod").write_text("root")
        nested = tmp_path / "app-code" / "keys-v2"
        nested.mkdir(parents=True)
        (nested / "go.mod").write_text("nested")

        result = file_exists_handler(
            {"files": ["go.mod"], "max_depth": 3}, ctx
        )

        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["relative_path"] == "go.mod"

    def test_max_depth_root_match_beats_earlier_pattern_nested(self, tmp_path, ctx):
        """A root match for a later pattern wins over a nested match for an earlier one (#1056)."""
        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
        nested = tmp_path / "tools" / "demo"
        nested.mkdir(parents=True)
        (nested / "package.json").write_text("{}")

        result = file_exists_handler(
            {"files": ["package.json", "pyproject.toml"], "max_depth": 2}, ctx
        )

        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["relative_path"] == "pyproject.toml"

    def test_max_depth_shallowest_nested_match_wins(self, tmp_path, ctx):
        """Below the root, a shallower match wins regardless of directory order (#1056)."""
        deep = tmp_path / "a" / "b" / "c"
        deep.mkdir(parents=True)
        (deep / "go.mod").write_text("depth 3")
        shallow = tmp_path / "z" / "y"
        shallow.mkdir(parents=True)
        (shallow / "go.mod").write_text("depth 2")

        result = file_exists_handler({"files": ["go.mod"], "max_depth": 3}, ctx)

        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["relative_path"] == "z/y/go.mod"

    def test_max_depth_skips_noise_directories(self, tmp_path, ctx):
        """node_modules / __pycache__ / .git etc. are pruned during the walk.

        Without pruning, a deeply nested package.json inside node_modules
        would yield false positives.
        """
        # Set up: package.json buried inside node_modules at depth 1+
        nm = tmp_path / "node_modules" / "some-pkg"
        nm.mkdir(parents=True)
        (nm / "package.json").write_text('{"name": "noise"}')

        # Real app package.json one level deep but NOT inside node_modules
        app = tmp_path / "app"
        app.mkdir()
        (app / "package.json").write_text('{"name": "real"}')

        result = file_exists_handler(
            {"files": ["package.json"], "max_depth": 5}, ctx
        )

        assert result.status == HandlerResultStatus.PASS
        # The "real" app/ match wins; node_modules/some-pkg/ was pruned
        assert result.evidence["relative_path"] == "app/package.json"

    def test_max_depth_respects_limit(self, tmp_path, ctx):
        """A file 3 levels deep is NOT found when max_depth=2."""
        # depth 3: tmp_path / a / b / c / go.mod
        deep = tmp_path / "a" / "b" / "c"
        deep.mkdir(parents=True)
        (deep / "go.mod").write_text("too deep")

        result = file_exists_handler(
            {"files": ["go.mod"], "max_depth": 2}, ctx
        )

        # max_depth=2 means root + 2 subdirs (a, a/b). a/b/c is beyond.
        assert result.status == HandlerResultStatus.FAIL

    def test_max_depth_zero_explicit_is_root_only(self, tmp_path, ctx):
        """max_depth=0 explicitly is equivalent to omitting the field."""
        nested = tmp_path / "sub"
        nested.mkdir()
        (nested / "pyproject.toml").write_text("")

        result = file_exists_handler(
            {"files": ["pyproject.toml"], "max_depth": 0}, ctx
        )

        assert result.status == HandlerResultStatus.FAIL

    def test_max_depth_with_glob_pattern_unchanged(self, tmp_path, ctx):
        """Glob patterns are NOT depth-walked; their behavior is unchanged.

        max_depth only affects non-glob patterns. Authors who want
        recursive glob behavior should use ``**`` in the pattern itself.
        """
        nested = tmp_path / "docs" / "subdir"
        nested.mkdir(parents=True)
        (nested / "SECURITY.md").write_text("policy")

        # max_depth=5 set but pattern is a glob — depth-walk is skipped
        result = file_exists_handler(
            {"files": ["*.md"], "max_depth": 5}, ctx
        )

        # No top-level *.md files → FAIL (glob doesn't recurse without **)
        assert result.status == HandlerResultStatus.FAIL

    def test_max_depth_case_exact_rejection(self, tmp_path, ctx):
        """Depth-limited walk checks case-exact entry in directory (issue #645)."""
        clear_dir_entries_cache()
        nested = tmp_path / "deep" / "dir"
        nested.mkdir(parents=True)
        (nested / "MANIFEST.toml").write_text("pkg")

        fail_res = file_exists_handler({"files": ["manifest.toml"], "max_depth": 2}, ctx)
        assert fail_res.status == HandlerResultStatus.FAIL

        pass_res = file_exists_handler({"files": ["MANIFEST.toml"], "max_depth": 2}, ctx)
        assert pass_res.status == HandlerResultStatus.PASS
        assert pass_res.evidence["relative_path"] == os.path.join("deep", "dir", "MANIFEST.toml")

    def test_max_depth_broken_symlink_not_found(self, tmp_path, ctx):
        """Broken symlinks matching pattern are not counted as found (issue #645)."""
        clear_dir_entries_cache()
        nested = tmp_path / "deep" / "dir"
        nested.mkdir(parents=True)
        broken = nested / "go.mod"
        try:
            broken.symlink_to(tmp_path / "nonexistent")
        except OSError:
            pytest.skip("Symlinks not supported on this filesystem")

        result = file_exists_handler(
            {"files": ["go.mod"], "max_depth": 2}, ctx
        )
        assert result.status == HandlerResultStatus.FAIL

    def test_max_depth_slash_containing_entry(self, tmp_path, ctx):
        """Slash-containing entries in max_depth walks are matched case-exactly (fixes #645)."""
        clear_dir_entries_cache()
        dist = tmp_path / "dist"
        dist.mkdir()
        (dist / "app.exe").write_text("binary")

        pass_res = file_exists_handler(
            {"files": ["dist/app.exe"], "max_depth": 1, "existence": True}, ctx
        )
        assert pass_res.status == HandlerResultStatus.PASS
        assert pass_res.evidence["relative_path"] == "dist/app.exe"

        fail_case = file_exists_handler(
            {"files": ["dist/APP.EXE"], "max_depth": 1, "existence": True}, ctx
        )
        assert fail_case.status == HandlerResultStatus.FAIL

    def test_file_exists_double_dot_prefixed_filename(self, tmp_path, ctx):
        """Files starting with two dots (..b.md) are recognized in the repository."""
        clear_dir_entries_cache()
        (tmp_path / "..b.md").write_text("content")

        res = file_exists_handler({"files": ["..b.md"], "existence": True}, ctx)
        assert res.status == HandlerResultStatus.PASS

    def test_file_exists_records_outside_path(self, tmp_path, ctx):
        """Paths escaping the repository are recorded in skipped_outside_repository."""
        clear_dir_entries_cache()
        outside_file = tmp_path.parent / "outside_probe.md"
        outside_file.write_text("outside")
        try:
            res = file_exists_handler({"files": ["../outside_probe.md"]}, ctx)
            assert res.status == HandlerResultStatus.FAIL
            assert "skipped_outside_repository" in res.evidence
            assert any("outside_probe.md" in p for p in res.evidence["skipped_outside_repository"])
        finally:
            if outside_file.exists():
                outside_file.unlink()


# =============================================================================
# exec_handler
# =============================================================================


class TestExecHandler:
    """Tests for the exec built-in handler."""

    def test_uses_utf8_with_replacement_for_subprocess_output(self, ctx, monkeypatch: pytest.MonkeyPatch):
        captured = {}

        def run(command, **kwargs):
            captured.update(kwargs)
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        monkeypatch.setattr("darnit.sieve.builtin_handlers.subprocess.run", run)

        result = exec_handler({"command": ["true"]}, ctx)

        assert result.status == HandlerResultStatus.PASS
        assert captured["encoding"] == "utf-8"
        assert captured["errors"] == "replace"

    def test_pass_on_zero_exit(self, ctx):
        result = exec_handler({"command": ["true"]}, ctx)
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["exit_code"] == 0

    def test_fail_on_explicit_fail_exit_code(self, ctx):
        result = exec_handler(
            {"command": ["false"], "fail_exit_codes": [1]},
            ctx,
        )
        assert result.status == HandlerResultStatus.FAIL
        assert result.evidence["exit_code"] == 1

    def test_inconclusive_on_unexpected_exit_code(self, ctx):
        result = exec_handler(
            {"command": ["sh", "-c", "exit 42"], "pass_exit_codes": [0], "fail_exit_codes": [1]},
            ctx,
        )
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.evidence["exit_code"] == 42

    def test_error_on_command_not_found(self, ctx):
        result = exec_handler({"command": ["__nonexistent_cmd_xyz__"]}, ctx)
        assert result.status == HandlerResultStatus.ERROR
        assert "not found" in result.message.lower()

    def test_error_on_timeout(self, ctx):
        result = exec_handler({"command": ["sleep", "10"], "timeout": 1}, ctx)
        assert result.status == HandlerResultStatus.ERROR
        assert "timed out" in result.message.lower()

    def test_error_when_no_command(self, ctx):
        result = exec_handler({}, ctx)
        assert result.status == HandlerResultStatus.ERROR

    def test_variable_substitution(self, ctx):
        result = exec_handler(
            {"command": ["echo", "$OWNER/$REPO/$BRANCH"]},
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS
        assert "testorg/testrepo/main" in result.evidence["stdout"]

    def test_path_substitution(self, ctx):
        result = exec_handler(
            {"command": ["echo", "$PATH"]},
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS
        assert ctx.local_path in result.evidence["stdout"]

    def test_json_output_parsing(self, ctx):
        result = exec_handler(
            {"command": ["echo", '{"key": "value"}'], "output_format": "json"},
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["json"] == {"key": "value"}

    def test_cel_expression_pass(self, ctx):
        config = {
            "command": ["echo", '{"enabled": true}'],
            "output_format": "json",
            "expr": "output.json.enabled == true",
        }
        handler_result = exec_handler(config, ctx)
        result = _apply_cel_expr(config, handler_result)
        assert result.status == HandlerResultStatus.PASS
        assert "CEL" in result.message

    def test_cel_expression_false_returns_inconclusive(self, ctx):
        config = {
            "command": ["echo", '{"enabled": false}'],
            "output_format": "json",
            "expr": "output.json.enabled == true",
        }
        handler_result = exec_handler(config, ctx)
        result = _apply_cel_expr(config, handler_result)
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "disagree" in result.message.lower() or "inconclusive" in result.message.lower()

    def test_stdout_truncated_in_evidence(self, ctx):
        """Long stdout is truncated to 2000 chars in evidence."""
        result = exec_handler(
            {"command": ["python3", "-c", "print('x' * 5000)"]},
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS
        assert len(result.evidence["stdout"]) <= 2000


def _exec_child_env(ctx, monkeypatch: pytest.MonkeyPatch, config: dict | None = None) -> dict[str, str]:
    """Run ``exec_handler`` against a stub command and return the child environment."""
    captured: dict[str, dict[str, str]] = {}

    def run(cmd, **kwargs):
        captured["env"] = kwargs["env"]
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("darnit.sieve.builtin_handlers.subprocess.run", run)
    result = exec_handler({"command": ["zizmor"], **(config or {})}, ctx)
    assert result.status == HandlerResultStatus.PASS
    assert captured["env"] is not os.environ
    return captured["env"]


class TestExecEmptyGitHubToken:
    """#752: an empty GitHub token is removed from the exec child environment."""

    def test_empty_gh_token_from_parent_is_removed(self, ctx, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GH_TOKEN", "")
        monkeypatch.setenv("DARNIT_EXEC_ENV_SENTINEL", "present")
        env = _exec_child_env(ctx, monkeypatch)
        assert "GH_TOKEN" not in env
        assert env["DARNIT_EXEC_ENV_SENTINEL"] == "present"
        assert os.environ["GH_TOKEN"] == ""

    def test_empty_github_token_from_parent_is_removed(self, ctx, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GITHUB_TOKEN", "")
        env = _exec_child_env(ctx, monkeypatch)
        assert "GITHUB_TOKEN" not in env
        assert os.environ["GITHUB_TOKEN"] == ""

    def test_empty_tokens_from_config_env_are_removed(self, ctx, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        env = _exec_child_env(ctx, monkeypatch, {"env": {"GH_TOKEN": "", "GITHUB_TOKEN": ""}})
        assert "GH_TOKEN" not in env
        assert "GITHUB_TOKEN" not in env
        assert "GH_TOKEN" not in os.environ
        assert "GITHUB_TOKEN" not in os.environ

    def test_nonempty_tokens_are_preserved(self, ctx, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GH_TOKEN", "gh-token")
        monkeypatch.setenv("GITHUB_TOKEN", "github-token")
        env = _exec_child_env(ctx, monkeypatch)
        assert env["GH_TOKEN"] == "gh-token"
        assert env["GITHUB_TOKEN"] == "github-token"

    @pytest.mark.parametrize(
        ("empty_name", "kept_name"),
        [("GH_TOKEN", "GITHUB_TOKEN"), ("GITHUB_TOKEN", "GH_TOKEN")],
    )
    def test_nonempty_alternate_token_is_preserved(
        self, ctx, monkeypatch: pytest.MonkeyPatch, empty_name: str, kept_name: str
    ) -> None:
        monkeypatch.setenv(empty_name, "")
        monkeypatch.setenv(kept_name, "kept-token")
        env = _exec_child_env(ctx, monkeypatch)
        assert empty_name not in env
        assert env[kept_name] == "kept-token"

    def test_config_env_is_applied_before_empty_tokens_are_removed(self, ctx, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GH_TOKEN", "from-parent")
        monkeypatch.setenv("GITHUB_TOKEN", "from-parent")
        replaced = _exec_child_env(ctx, monkeypatch, {"env": {"GH_TOKEN": "", "DARNIT_TOOL_FLAG": "1"}})
        assert "GH_TOKEN" not in replaced
        assert replaced["GITHUB_TOKEN"] == "from-parent"
        assert replaced["DARNIT_TOOL_FLAG"] == "1"

        monkeypatch.setenv("GH_TOKEN", "")
        kept = _exec_child_env(ctx, monkeypatch, {"env": {"GH_TOKEN": "from-config"}})
        assert kept["GH_TOKEN"] == "from-config"

    def test_parent_environment_is_unchanged(self, ctx, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GH_TOKEN", "")
        monkeypatch.setenv("GITHUB_TOKEN", "")
        before = os.environ.copy()
        _exec_child_env(ctx, monkeypatch, {"env": {"GH_TOKEN": "", "GITHUB_TOKEN": ""}})
        assert os.environ.copy() == before
        assert os.environ["GH_TOKEN"] == ""
        assert os.environ["GITHUB_TOKEN"] == ""


class TestExecShellPipelines:
    """The HANDLER_AUTHORING.md examples: a pipeline reports only its last exit code."""

    TRAP = ["sh", "-c", "cat requirements*.txt | grep -v '=='"]
    GUARDED = [
        "sh",
        "-c",
        'set -- requirements*.txt; [ -e "$1" ] || exit 2; cat "$@" | grep -v \'==\'',
    ]
    CODES = {"pass_exit_codes": [1], "fail_exit_codes": [0]}

    def test_unguarded_pipeline_passes_with_no_input(self, ctx):
        result = exec_handler({"command": self.TRAP, **self.CODES}, ctx)
        assert result.status == HandlerResultStatus.PASS

    def test_guarded_pipeline_is_inconclusive_with_no_input(self, ctx):
        result = exec_handler({"command": self.GUARDED, **self.CODES}, ctx)
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.evidence["exit_code"] == 2

    def test_guarded_pipeline_passes_when_all_pinned(self, tmp_path, ctx):
        (tmp_path / "requirements.txt").write_text("requests==2.32.3\n")
        result = exec_handler({"command": self.GUARDED, **self.CODES}, ctx)
        assert result.status == HandlerResultStatus.PASS

    def test_guarded_pipeline_fails_when_one_is_unpinned(self, tmp_path, ctx):
        (tmp_path / "requirements.txt").write_text("requests==2.32.3\nflask\n")
        result = exec_handler({"command": self.GUARDED, **self.CODES}, ctx)
        assert result.status == HandlerResultStatus.FAIL


# =============================================================================
# regex_handler
# =============================================================================


class TestRegexHandler:
    """Tests for the regex (pattern) built-in handler."""

    # --- Legacy singular file + pattern (backward compat) ---

    def test_pass_when_pattern_matches(self, tmp_path, ctx):
        (tmp_path / "SECURITY.md").write_text("security@example.com")
        result = regex_handler(
            {"file": "SECURITY.md", "pattern": r"[\w.]+@[\w.]+"},
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["any_match"] is True

    def test_inconclusive_when_pattern_not_found(self, tmp_path, ctx):
        """Feature 041 (FR-004): a miss is inconclusive unless fail_on_miss."""
        (tmp_path / "SECURITY.md").write_text("No contact info here")
        config = {"file": "SECURITY.md", "pattern": r"[\w.]+@[\w.]+"}
        assert regex_handler(config, ctx).status == HandlerResultStatus.INCONCLUSIVE
        assert regex_handler({**config, "fail_on_miss": True}, ctx).status == HandlerResultStatus.FAIL

    def test_inconclusive_when_below_min_matches(self, tmp_path, ctx):
        (tmp_path / "CODE.py").write_text("# Copyright 2024\n# Some code\n")
        config = {"file": "CODE.py", "pattern": r"Copyright \d{4}", "min_matches": 3}
        assert regex_handler(config, ctx).status == HandlerResultStatus.INCONCLUSIVE
        assert regex_handler({**config, "fail_on_miss": True}, ctx).status == HandlerResultStatus.FAIL

    def test_cel_not_any_match_inconclusive_when_absent(self, tmp_path, ctx):
        """expr = '!(output.any_match)' on a miss -> INCONCLUSIVE.

        Feature 041: the miss itself is INCONCLUSIVE, which CEL does not
        refine. Before that, the handler returned FAIL and CEL disagreed.

        Feature 020 (issue #343) narrowed CEL semantics: handler and CEL
        must agree for a conclusive verdict. Handler FAIL + CEL truthy is
        now INCONCLUSIVE (was PASS). Controls that used this idiom to
        express "PASS when the bad thing is absent" should be rewritten
        to have the handler produce PASS directly (see BR-01.01's
        inverted-grep exec pattern in openssf-baseline.toml). See
        specs/020-definitive-fail-verdict/contracts/cel-post-step.md.
        """
        (tmp_path / "clean.py").write_text("print('hello')\n")
        config = {"file": "clean.py", "pattern": r"TODO|FIXME|HACK", "expr": "!(output.any_match)"}
        handler_result = regex_handler(config, ctx)
        result = _apply_cel_expr(config, handler_result)
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_cel_not_any_match_inconclusive_when_present(self, tmp_path, ctx):
        """expr = '!(output.any_match)' → INCONCLUSIVE when pattern found (handler PASS overridden)."""
        (tmp_path / "messy.py").write_text("# TODO: fix this\nprint('hello')\n")
        config = {"file": "messy.py", "pattern": r"TODO|FIXME|HACK", "expr": "!(output.any_match)"}
        handler_result = regex_handler(config, ctx)
        result = _apply_cel_expr(config, handler_result)
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_cel_any_match_pass_when_found(self, tmp_path, ctx):
        """expr = 'output.any_match' → PASS when pattern matches."""
        (tmp_path / "code.py").write_text("# TODO: fix this\n")
        config = {"file": "code.py", "pattern": r"TODO", "expr": "output.any_match"}
        handler_result = regex_handler(config, ctx)
        result = _apply_cel_expr(config, handler_result)
        assert result.status == HandlerResultStatus.PASS

    def test_inconclusive_when_file_not_found(self, ctx):
        result = regex_handler(
            {"file": "NONEXISTENT.md", "pattern": r".*"},
            ctx,
        )
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_inconclusive_when_missing_file_or_pattern(self, ctx):
        result = regex_handler({}, ctx)
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_found_file_evidence_resolution(self, tmp_path, ctx):
        """$FOUND_FILE resolves from gathered_evidence."""
        (tmp_path / "SECURITY.md").write_text("Report to security@example.com")
        ctx.gathered_evidence["found_file"] = str(tmp_path / "SECURITY.md")
        result = regex_handler(
            {"file": "$FOUND_FILE", "pattern": r"security@"},
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS

    def test_found_file_missing_evidence(self, ctx):
        """$FOUND_FILE with no evidence returns INCONCLUSIVE."""
        result = regex_handler(
            {"file": "$FOUND_FILE", "pattern": r".*"},
            ctx,
        )
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "$FOUND_FILE" in result.message

    # --- Multi-file with globs ---

    def test_multi_file_glob_expansion(self, tmp_path, ctx):
        """files = ["*.yml"] expands globs and searches content."""
        wf = tmp_path / ".github" / "workflows"
        wf.mkdir(parents=True)
        (wf / "ci.yml").write_text("runs-on: ubuntu-latest")
        result = regex_handler(
            {
                "files": [".github/workflows/*.yml"],
                "pattern": {"patterns": {"runner": "runs-on"}},
            },
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS

    def test_multi_file_no_matches(self, tmp_path, ctx):
        """FAIL when no files match any glob."""
        result = regex_handler(
            {
                "files": ["nonexistent/*.yml"],
                "pattern": {"patterns": {"x": "y"}},
            },
            ctx,
        )
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_multi_file_multiple_globs(self, tmp_path, ctx):
        """Multiple globs in files list are all expanded."""
        (tmp_path / "a.md").write_text("hello world")
        (tmp_path / "b.txt").write_text("hello again")
        result = regex_handler(
            {
                "files": ["*.md", "*.txt"],
                "pattern": {"patterns": {"greeting": "hello"}},
            },
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["files_checked"] == 2

    # --- Multi-pattern (named patterns) ---

    def test_named_patterns_pass(self, tmp_path, ctx):
        """pattern.patterns dict with named regexes."""
        (tmp_path / "ci.yml").write_text("runs-on: ubuntu\nsteps:\n  - uses: actions/checkout")
        result = regex_handler(
            {
                "files": ["ci.yml"],
                "pattern": {"patterns": {
                    "runner": "runs-on",
                    "checkout": "actions/checkout",
                }},
            },
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS

    def test_named_patterns_inconclusive_when_none_match(self, tmp_path, ctx):
        """INCONCLUSIVE when no named patterns match; FAIL with fail_on_miss."""
        (tmp_path / "empty.yml").write_text("key: value")
        config = {
            "files": ["empty.yml"],
            "pattern": {"patterns": {"missing": "nonexistent_pattern"}},
        }
        assert regex_handler(config, ctx).status == HandlerResultStatus.INCONCLUSIVE
        assert regex_handler({**config, "fail_on_miss": True}, ctx).status == HandlerResultStatus.FAIL

    def test_no_listed_file_exists(self, tmp_path, ctx):
        """#665: none of the listed files exists is a miss; FAIL with fail_on_miss."""
        config = {
            "files": ["ARCHITECTURE.md", "docs/architecture.md"],
            "pattern": {"patterns": {"components": "component"}},
        }
        assert regex_handler(config, ctx).status == HandlerResultStatus.INCONCLUSIVE
        assert regex_handler({**config, "fail_on_miss": True}, ctx).status == HandlerResultStatus.FAIL

    # --- pass_if_any ---

    def test_pass_if_any_true_default(self, tmp_path, ctx):
        """pass_if_any defaults to True: one match is enough."""
        (tmp_path / "a.md").write_text("match_here")
        (tmp_path / "b.md").write_text("no luck")
        result = regex_handler(
            {
                "files": ["a.md", "b.md"],
                "pattern": {"patterns": {"target": "match_here"}},
            },
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS

    def test_pass_if_any_false_requires_all(self, tmp_path, ctx):
        """pass_if_any=False requires ALL file x pattern combos to match; a partial miss is a miss."""
        (tmp_path / "a.md").write_text("match_here")
        (tmp_path / "b.md").write_text("no luck")
        config = {
            "files": ["a.md", "b.md"],
            "pattern": {"patterns": {"target": "match_here"}},
            "pass_if_any": False,
        }
        assert regex_handler(config, ctx).status == HandlerResultStatus.INCONCLUSIVE
        assert regex_handler({**config, "fail_on_miss": True}, ctx).status == HandlerResultStatus.FAIL

    def test_pass_if_any_false_all_match(self, tmp_path, ctx):
        """pass_if_any=False passes when all match."""
        (tmp_path / "a.md").write_text("keyword present")
        (tmp_path / "b.md").write_text("keyword also present")
        result = regex_handler(
            {
                "files": ["a.md", "b.md"],
                "pattern": {"patterns": {"kw": "keyword"}},
                "pass_if_any": False,
            },
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS

    # --- exclude_files with CEL expr ---

    def test_exclude_pass_when_no_files(self, ctx):
        """exclude_files + expr: PASS when no excluded files found."""
        config = {
            "exclude_files": ["**/*.exe", "**/*.dll"],
            "expr": "output.files_found == 0",
        }
        handler_result = regex_handler(config, ctx)
        result = _apply_cel_expr(config, handler_result)
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["files_found"] == 0

    def test_exclude_fail_when_files_found(self, tmp_path, ctx):
        """exclude_files + expr: FAIL when excluded files exist.

        Feature 020 (issue #343): when the handler returns FAIL and the
        CEL expression also evaluates falsy, the pair agrees on non-
        compliance and the verdict is preserved as FAIL (was INCONCLUSIVE
        pre-020, which fell through to manual and reported WARN). See
        specs/020-definitive-fail-verdict/contracts/cel-post-step.md.
        """
        (tmp_path / "binary.exe").write_bytes(b"\x00\x01")
        config = {
            "exclude_files": ["**/*.exe"],
            "expr": "output.files_found == 0",
        }
        handler_result = regex_handler(config, ctx)
        result = _apply_cel_expr(config, handler_result)
        assert result.status == HandlerResultStatus.FAIL
        assert handler_result.evidence["files_found"] >= 1

    # --- exclude_files with tracked, hidden and untracked files ---

    def test_exclude_finds_committed_binary_in_hidden_directory(self, temp_git_repo):
        """exclude_files: FAIL when a binary is committed under a hidden directory."""
        (temp_git_repo / ".tools").mkdir()
        (temp_git_repo / ".tools" / "helper.exe").write_bytes(b"MZ")
        (temp_git_repo / ".github" / "bin").mkdir(parents=True)
        (temp_git_repo / ".github" / "bin" / "x.dll").write_bytes(b"MZ")
        subprocess.run(["git", "add", "."], cwd=temp_git_repo, check=True)
        result = regex_handler(
            {"exclude_files": ["**/*.exe", "**/*.dll"]}, HandlerContext(local_path=str(temp_git_repo))
        )
        assert result.status == HandlerResultStatus.FAIL
        assert sorted(result.evidence["found_files"]) == [".github/bin/x.dll", ".tools/helper.exe"]
        assert result.evidence["file_source"] == "git ls-files"

    def test_exclude_ignores_untracked_build_output(self, temp_git_repo):
        """exclude_files: PASS when the only matches are ignored, untracked files."""
        (temp_git_repo / ".gitignore").write_text("build/\n__pycache__/\n")
        (temp_git_repo / "build").mkdir()
        (temp_git_repo / "build" / "out.so").write_bytes(b"x")
        (temp_git_repo / "pkg" / "__pycache__").mkdir(parents=True)
        (temp_git_repo / "pkg" / "__pycache__" / "m.pyc").write_bytes(b"x")
        subprocess.run(["git", "add", "."], cwd=temp_git_repo, check=True)
        result = regex_handler(
            {"exclude_files": ["**/*.so", "**/*.pyc"]}, HandlerContext(local_path=str(temp_git_repo))
        )
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["files_found"] == 0

    def test_exclude_outside_git_walks_hidden_files(self, tmp_path, ctx):
        """exclude_files: outside git, every file is checked, hidden ones included."""
        (tmp_path / ".bin").mkdir()
        (tmp_path / ".bin" / "x.dll").write_bytes(b"MZ")
        result = regex_handler({"exclude_files": ["**/*.dll"]}, ctx)
        assert result.status == HandlerResultStatus.FAIL
        assert result.evidence["found_files"] == [".bin/x.dll"]
        assert result.evidence["file_source"] == "filesystem walk"

    def test_exclude_subdirectory_of_a_repository_walks_files(self, temp_git_repo):
        """exclude_files: an untracked subdirectory of a repository is walked, not skipped."""
        (temp_git_repo / "sub").mkdir()
        (temp_git_repo / "sub" / "tool.exe").write_bytes(b"MZ")
        result = regex_handler({"exclude_files": ["**/*.exe"]}, HandlerContext(local_path=str(temp_git_repo / "sub")))
        assert result.status == HandlerResultStatus.FAIL
        assert result.evidence["file_source"] == "filesystem walk"

    # --- exclude_ignore_case and exclude_executables (#1131) ---

    def test_exclude_globs_are_case_exact_by_default(self, temp_git_repo):
        """exclude_files: without exclude_ignore_case, SETUP.EXE does not match **/*.exe."""
        (temp_git_repo / "SETUP.EXE").write_bytes(b"x")
        subprocess.run(["git", "add", "."], cwd=temp_git_repo, check=True)
        result = regex_handler({"exclude_files": ["**/*.exe"]}, HandlerContext(local_path=str(temp_git_repo)))
        assert result.evidence["files_found"] == 0

    def test_exclude_ignore_case_matches_upper_and_mixed_case(self, temp_git_repo):
        """exclude_ignore_case: **/*.exe and **/*.dll match SETUP.EXE and lib/x.Dll."""
        (temp_git_repo / "SETUP.EXE").write_bytes(b"x")
        (temp_git_repo / "lib").mkdir()
        (temp_git_repo / "lib" / "x.Dll").write_bytes(b"x")
        subprocess.run(["git", "add", "."], cwd=temp_git_repo, check=True)
        result = regex_handler(
            {"exclude_files": ["**/*.exe", "**/*.dll"], "exclude_ignore_case": True},
            HandlerContext(local_path=str(temp_git_repo)),
        )
        assert result.status == HandlerResultStatus.FAIL
        assert sorted(result.evidence["found_files"]) == ["SETUP.EXE", "lib/x.Dll"]

    @pytest.mark.parametrize(
        ("name", "header"),
        [
            ("tool", b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 8),  # ELF
            ("bin/server", b"\xcf\xfa\xed\xfe\x07\x00\x00\x01"),  # Mach-O 64-bit, little-endian
            ("bin/server32", b"\xfe\xed\xfa\xce\x00\x00\x00\x07"),  # Mach-O 32-bit, big-endian
            ("dist/universal", b"\xca\xfe\xba\xbe\x00\x00\x00\x02"),  # Mach-O universal, 2 architectures
            ("setup", b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 56),  # PE / DOS
        ],
    )
    def test_exclude_executables_finds_binary_without_extension(self, temp_git_repo, name, header):
        """exclude_executables: a tracked file is found by its executable header, whatever its name."""
        path = temp_git_repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(header + b"payload")
        subprocess.run(["git", "add", "."], cwd=temp_git_repo, check=True)
        result = regex_handler(
            {"exclude_files": ["**/*.exe"], "exclude_executables": True},
            HandlerContext(local_path=str(temp_git_repo)),
        )
        assert result.status == HandlerResultStatus.FAIL
        assert result.evidence["found_files"] == [name]
        assert result.evidence["executable_files"] == [name]

    def test_exclude_executables_ignores_scripts_text_and_class_files(self, temp_git_repo):
        """exclude_executables: executable scripts, text starting with MZ and Java classes are not executables."""
        script = temp_git_repo / "build.sh"
        script.write_text("#!/bin/sh\necho hi\n")
        script.chmod(0o755)
        (temp_git_repo / "MZ.txt").write_text("MZ is a header, explained here.\n")
        # Java class file: CAFEBABE, minor 0, major 52; shares its magic with Mach-O universal.
        (temp_git_repo / "Main.class").write_bytes(b"\xca\xfe\xba\xbe\x00\x00\x00\x34rest")
        (temp_git_repo / "empty").write_bytes(b"")
        subprocess.run(["git", "add", "."], cwd=temp_git_repo, check=True)
        result = regex_handler(
            {"exclude_files": ["**/*.exe"], "exclude_executables": True},
            HandlerContext(local_path=str(temp_git_repo)),
        )
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["executable_files"] == []

    def test_exclude_executables_skips_untracked_build_output(self, temp_git_repo):
        """exclude_executables: an ignored, untracked binary is not reported."""
        (temp_git_repo / ".gitignore").write_text("target/\n")
        (temp_git_repo / "target").mkdir()
        (temp_git_repo / "target" / "app").write_bytes(b"\x7fELF\x02\x01\x01\x00")
        subprocess.run(["git", "add", "."], cwd=temp_git_repo, check=True)
        result = regex_handler(
            {"exclude_files": ["**/*.exe"], "exclude_executables": True},
            HandlerContext(local_path=str(temp_git_repo)),
        )
        assert result.status == HandlerResultStatus.PASS

    def test_exclude_executables_without_globs(self, tmp_path, ctx):
        """exclude_executables alone selects exclude mode, outside git too."""
        (tmp_path / "tool").write_bytes(b"\x7fELF\x02\x01\x01\x00")
        result = regex_handler({"exclude_executables": True}, ctx)
        assert result.status == HandlerResultStatus.FAIL
        assert result.evidence["found_files"] == ["tool"]

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
    def test_exclude_executables_does_not_open_a_named_pipe(self, tmp_path, ctx):
        """exclude_executables: outside git, a named pipe is not read (opening one can block forever)."""
        os.mkfifo(tmp_path / "pipe")
        # Keep an ELF header waiting in the pipe, so reading it fails the test instead of hanging it.
        fd = os.open(tmp_path / "pipe", os.O_RDWR | os.O_NONBLOCK)
        try:
            os.write(fd, b"\x7fELF" + b"\x00" * 60)
            result = regex_handler({"exclude_executables": True}, ctx)
        finally:
            os.close(fd)
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["executable_files"] == []

    def test_exclude_executables_found_once_when_glob_also_matches(self, temp_git_repo):
        """exclude_executables: a binary that also matches a glob is counted once."""
        (temp_git_repo / "app.exe").write_bytes(b"MZ\x90\x00\x03\x00\x00\x00")
        subprocess.run(["git", "add", "."], cwd=temp_git_repo, check=True)
        result = regex_handler(
            {"exclude_files": ["**/*.exe"], "exclude_executables": True},
            HandlerContext(local_path=str(temp_git_repo)),
        )
        assert result.evidence["files_found"] == 1

    # --- Recursive glob support ---

    def test_recursive_glob(self, tmp_path, ctx):
        """** recursive globs find files in subdirectories."""
        deep = tmp_path / "src" / "pkg"
        deep.mkdir(parents=True)
        (deep / "mod.py").write_text("def main(): pass")
        result = regex_handler(
            {
                "files": ["**/*.py"],
                "pattern": {"patterns": {"func": "def main"}},
            },
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS

    # -------------------------------------------------------------------------
    # Issue #402 Option 2: resolved_files evidence for llm_eval fallback
    # -------------------------------------------------------------------------

    def test_evidence_includes_resolved_files_on_match_path(self, tmp_path, ctx):
        """`resolved_files` MUST list every path that existed on disk and was scanned."""
        readme = tmp_path / "README.md"
        readme.write_text("hello world")
        security = tmp_path / "SECURITY.md"
        security.write_text("no matches here for the sentinel")

        result = regex_handler(
            {
                "files": ["README.md", "SECURITY.md", "MISSING.md"],
                "pattern": r"hello",
            },
            ctx,
        )
        # MISSING.md must NOT appear -- the field is "existed on disk and was scanned".
        assert "resolved_files" in result.evidence
        resolved = set(result.evidence["resolved_files"])
        assert str(readme) in resolved
        assert str(security) in resolved
        assert not any("MISSING.md" in p for p in resolved)

    def test_regex_handler_case_exact_rejection(self, tmp_path, ctx):
        """Regex handler ignores files with mismatched case (issue #645)."""
        clear_dir_entries_cache()
        (tmp_path / "README.md").write_text("target_token")

        res_wrong_case = regex_handler(
            {"files": ["readme.md"], "pattern": "target_token"},
            ctx,
        )
        assert res_wrong_case.status == HandlerResultStatus.INCONCLUSIVE

        res_correct = regex_handler(
            {"files": ["README.md"], "pattern": "target_token"},
            ctx,
        )
        assert res_correct.status == HandlerResultStatus.PASS

    def test_resolve_regex_files_deduplicates_same_file(self, tmp_path):
        """Duplicate paths or aliases resolving to same physical file are deduplicated."""
        clear_dir_entries_cache()
        f = tmp_path / "SECURITY.md"
        f.write_text("security content")

        resolved = _resolve_regex_files(
            {"files": ["SECURITY.md", "SECURITY.md"]},
            HandlerContext(local_path=str(tmp_path)),
        )
        assert resolved == [str(f)]

    def test_regex_exclude_max_depth_slash_containing_entry(self, tmp_path, ctx):
        """Exclude mode with slash-containing entry and max_depth finds candidate (fixes #645)."""
        clear_dir_entries_cache()
        dist = tmp_path / "dist"
        dist.mkdir()
        (dist / "app.exe").write_text("binary")

        res = regex_handler(
            {"exclude_files": ["dist/app.exe"], "max_depth": 1, "expr": "output.files_found == 0", "existence": True},
            ctx,
        )
        assert res.status == HandlerResultStatus.FAIL
        assert res.evidence["files_found"] == 1
        assert "dist/app.exe" in res.evidence["found_files"]

    def test_regex_outside_path_recorded(self, tmp_path, ctx):
        """Regex handler records files resolving outside the repository."""
        clear_dir_entries_cache()
        outside_file = tmp_path.parent / "outside_regex.md"
        outside_file.write_text("secret")
        try:
            res = regex_handler({"files": ["../outside_regex.md"], "pattern": "secret"}, ctx)
            assert res.status == HandlerResultStatus.INCONCLUSIVE
            assert "skipped_outside_repository" in res.evidence
            assert any("outside_regex.md" in p for p in res.evidence["skipped_outside_repository"])
        finally:
            if outside_file.exists():
                outside_file.unlink()

    def test_regex_results_use_posix_separators(self, tmp_path, ctx):
        """results[].file uses POSIX '/' separators even for nested globs."""
        template_dir = tmp_path / ".github" / "ISSUE_TEMPLATE"
        template_dir.mkdir(parents=True)
        (template_dir / "bug_report.md").write_text("name: Bug Report\n")

        res = regex_handler(
            {"files": [".github/ISSUE_TEMPLATE/*.md"], "pattern": "Bug Report"},
            ctx,
        )
        assert res.status == HandlerResultStatus.PASS
        results = res.evidence["results"]
        assert results
        assert all("\\" not in r["file"] for r in results)
        assert any(r["file"].endswith(".github/ISSUE_TEMPLATE/bug_report.md") for r in results)


# =============================================================================
# regex_handler — depth-limited file discovery
# =============================================================================


class TestRegexHandlerDepthLimited:
    """Regression tests for opt-in depth-limited file discovery in regex_handler.

    The ``max_depth`` config field lets a regex pass walk subdirectories
    looking for non-glob ``files`` entries, so patterns inside nested manifests
    (e.g., ``backend/pyproject.toml``) are matched even without a ``**`` glob.
    Default behavior (no ``max_depth``) is root-only, unchanged for backward
    compatibility.
    """

    def test_default_no_max_depth_root_only(self, tmp_path, ctx):
        """Without max_depth, only the repo root is searched for plain filenames."""
        nested = tmp_path / "backend" / "app"
        nested.mkdir(parents=True)
        (nested / "pyproject.toml").write_text("[project]\nname = \"example\"\n")

        # No max_depth → root only → file not found → INCONCLUSIVE (no files resolved)
        result = regex_handler(
            {
                "files": ["pyproject.toml"],
                "pattern": {"patterns": {"name_field": r"\[project\]"}},
            },
            ctx,
        )
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_max_depth_finds_nested_files(self, tmp_path, ctx):
        """With max_depth set, plain filenames are found in nested directories."""
        nested = tmp_path / "backend" / "app"
        nested.mkdir(parents=True)
        (nested / "pyproject.toml").write_text("[project]\nname = \"example\"\n")

        result = regex_handler(
            {
                "files": ["pyproject.toml"],
                "pattern": {"patterns": {"name_field": r"\[project\]"}},
                "max_depth": 3,
            },
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["any_match"] is True

    def test_max_depth_respects_limit(self, tmp_path, ctx):
        """A file too deep is NOT found when max_depth is insufficient."""
        deep = tmp_path / "a" / "b" / "c"
        deep.mkdir(parents=True)
        (deep / "go.mod").write_text("module example\n")

        # max_depth=2 → root + a + a/b; a/b/c is one level beyond the limit
        result = regex_handler(
            {
                "files": ["go.mod"],
                "pattern": {"patterns": {"module": r"^module\s+"}},
                "max_depth": 2,
            },
            ctx,
        )
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_max_depth_skips_noise_directories(self, tmp_path, ctx):
        """node_modules / __pycache__ / .git etc. are pruned during the walk."""
        nm = tmp_path / "node_modules" / "some-pkg"
        nm.mkdir(parents=True)
        (nm / "package.json").write_text('{"name": "noise"}\n')

        app = tmp_path / "app"
        app.mkdir()
        (app / "package.json").write_text('{"name": "real", "version": "1.0.0"}\n')

        result = regex_handler(
            {
                "files": ["package.json"],
                "pattern": {"patterns": {"version": r'"version"'}},
                "max_depth": 5,
            },
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS
        # Only the real app/package.json should be scanned; node_modules was pruned
        assert result.evidence["any_match"] is True

    def test_max_depth_glob_patterns_unaffected(self, tmp_path, ctx):
        """Glob patterns (containing * or ?) are NOT depth-walked; behavior unchanged."""
        nested = tmp_path / "docs" / "subdir"
        nested.mkdir(parents=True)
        (nested / "SECURITY.md").write_text("security@example.com\n")

        # max_depth=5 but the pattern is a glob → depth-walk is skipped
        result = regex_handler(
            {
                "files": ["*.md"],
                "pattern": {"patterns": {"email": r"@example\.com"}},
                "max_depth": 5,
            },
            ctx,
        )
        # No top-level *.md files → INCONCLUSIVE (glob without ** doesn't recurse)
        assert result.status == HandlerResultStatus.INCONCLUSIVE


# =============================================================================
# _apply_cel_expr (universal post-handler CEL evaluation)
# =============================================================================


class TestApplyCelExpr:
    """Tests for the orchestrator-level CEL expression evaluation."""

    def test_no_expr_returns_original(self):
        """No expr in config → handler result unchanged."""
        original = HandlerResult(
            status=HandlerResultStatus.PASS,
            message="Handler passed",
            evidence={"any_match": True},
        )
        result = _apply_cel_expr({"handler": "pattern"}, original)
        assert result is original

    def test_cel_error_is_error(self):
        """CEL syntax error → ERROR (evaluation), not the handler's verdict (feature 044, FR-001)."""
        original = HandlerResult(
            status=HandlerResultStatus.PASS,
            message="Handler passed",
            evidence={"any_match": True},
        )
        result = _apply_cel_expr({"expr": "invalid!!syntax"}, original)
        assert result.status == HandlerResultStatus.ERROR
        assert result.error_class == "evaluation"

    def test_skipped_on_error_status(self):
        """Handler ERROR → expr is not evaluated."""
        original = HandlerResult(
            status=HandlerResultStatus.ERROR,
            message="Command not found",
            evidence={},
        )
        result = _apply_cel_expr({"expr": "true"}, original)
        assert result is original

    def test_skipped_on_inconclusive_status(self):
        """Handler INCONCLUSIVE → expr is not evaluated."""
        original = HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message="No files found",
            evidence={},
        )
        result = _apply_cel_expr({"expr": "true"}, original)
        assert result is original

    def test_cel_true_with_handler_fail_becomes_inconclusive(self):
        """CEL true + handler FAIL -> INCONCLUSIVE (feature 020, issue #343).

        Was PASS in the pre-feature-020 orchestrator. The new semantics
        require handler and CEL to agree for a conclusive verdict;
        disagreement defers to the next pass. See
        specs/020-definitive-fail-verdict/contracts/cel-post-step.md.
        """
        original = HandlerResult(
            status=HandlerResultStatus.FAIL,
            message="Pattern not found",
            evidence={"any_match": False, "files_checked": 1},
        )
        result = _apply_cel_expr({"expr": "!(output.any_match)"}, original)
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_cel_false_overrides_pass_to_inconclusive(self):
        """CEL false + handler PASS → result is INCONCLUSIVE."""
        original = HandlerResult(
            status=HandlerResultStatus.PASS,
            message="Pattern matched",
            evidence={"any_match": True, "files_checked": 1},
        )
        result = _apply_cel_expr({"expr": "!(output.any_match)"}, original)
        assert result.status == HandlerResultStatus.INCONCLUSIVE


# =============================================================================
# llm_eval_handler
# =============================================================================


class TestLlmEvalHandler:
    """Tests for the llm_eval built-in handler."""

    def test_returns_inconclusive_with_consultation(self, ctx):
        result = llm_eval_handler(
            {"prompt": "Does this project follow best practices?", "confidence_threshold": 0.9},
            ctx,
        )
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "consultation_request" in result.details
        assert result.details["consultation_request"]["prompt"] == "Does this project follow best practices?"
        assert result.details["consultation_request"]["confidence_threshold"] == 0.9

    def test_inconclusive_when_no_prompt(self, ctx):
        result = llm_eval_handler({}, ctx)
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_files_to_include_reads_file_contents(self, ctx, tmp_path):
        """files_to_include should read file contents into consultation_request."""
        readme = tmp_path / "README.md"
        readme.write_text("# My Project\n\nThis is a test project.")

        result = llm_eval_handler(
            {"prompt": "Evaluate this", "files_to_include": ["README.md"]},
            ctx,
        )
        consultation = result.details["consultation_request"]
        assert "file_contents" in consultation
        assert "README.md" in consultation["file_contents"]
        assert "My Project" in consultation["file_contents"]["README.md"]

    def test_files_to_include_resolves_found_file(self, ctx, tmp_path):
        """$FOUND_FILE should resolve from gathered_evidence."""
        security = tmp_path / "SECURITY.md"
        security.write_text("# Security Policy\n\nReport vulnerabilities to security@example.com")
        ctx.gathered_evidence["found_file"] = str(security)

        result = llm_eval_handler(
            {"prompt": "Evaluate security policy", "files_to_include": ["$FOUND_FILE"]},
            ctx,
        )
        consultation = result.details["consultation_request"]
        assert "file_contents" in consultation
        assert len(consultation["file_contents"]) == 1
        content = list(consultation["file_contents"].values())[0]
        assert "security@example.com" in content

    def test_files_to_include_skips_missing_files(self, ctx, tmp_path):
        """Missing files are skipped; the files that exist are given."""
        (tmp_path / "README.md").write_text("# Readme")
        result = llm_eval_handler(
            {"prompt": "Evaluate", "files_to_include": ["DOES_NOT_EXIST.md", "README.md"]},
            ctx,
        )
        consultation = result.details["consultation_request"]
        assert consultation["file_contents"] == {"README.md": "# Readme"}

    def test_no_existing_file_is_not_a_consultation(self, ctx):
        """With none of its files present there is no document to evaluate (#485)."""
        result = llm_eval_handler(
            {"prompt": "Evaluate", "files_to_include": ["DOES_NOT_EXIST.md"]},
            ctx,
        )
        assert "consultation_request" not in result.details
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.evidence["no_document"] is True
        assert result.evidence["files_to_include"] == ["DOES_NOT_EXIST.md"]
        assert "not asked" in result.message

    def test_files_to_include_truncates_large_files(self, ctx, tmp_path):
        """Files over 10,000 characters are cut, and the cut is recorded (#485)."""
        big_file = tmp_path / "big.txt"
        big_file.write_text("x" * 20000)

        result = llm_eval_handler(
            {"prompt": "Evaluate", "files_to_include": ["big.txt"]},
            ctx,
        )
        consultation = result.details["consultation_request"]
        assert consultation["file_contents"]["big.txt"] == "x" * 10000
        assert consultation["truncated_files"] == {"big.txt": 20000}
        assert result.evidence["truncated_files"] == {"big.txt": 20000}

    @pytest.mark.parametrize(
        "excerpt",
        [
            truncation_marker(20000),
            f"end of the shown text {truncation_marker(20000)}",
        ],
        ids=["marker-only", "spanning-the-cut"],
    )
    def test_truncation_marker_cannot_be_cited(self, ctx, tmp_path, excerpt):
        """The marker is darnit's text, not the project's, so citing it fails (#485)."""
        tail = "end of the shown text"
        (tmp_path / "big.txt").write_text("x" * (10000 - len(tail)) + tail + "y" * 10000)
        result = llm_eval_handler({"prompt": "Evaluate", "files_to_include": ["big.txt"]}, ctx)
        consultation = result.details["consultation_request"]

        assert missing_excerpts([tail], consultation) == []
        assert missing_excerpts([excerpt], consultation) == [excerpt]

    def test_files_within_the_limit_are_not_marked(self, ctx, tmp_path):
        (tmp_path / "small.txt").write_text("x" * 10000)
        result = llm_eval_handler({"prompt": "Evaluate", "files_to_include": ["small.txt"]}, ctx)
        consultation = result.details["consultation_request"]
        assert consultation["file_contents"]["small.txt"] == "x" * 10000
        assert "truncated_files" not in consultation
        assert "truncated_files" not in result.evidence

    def test_files_to_include_max_five_files(self, ctx, tmp_path):
        """At most 5 files should be read."""
        for i in range(8):
            (tmp_path / f"file{i}.txt").write_text(f"content {i}")

        result = llm_eval_handler(
            {
                "prompt": "Evaluate",
                "files_to_include": [f"file{i}.txt" for i in range(8)],
            },
            ctx,
        )
        consultation = result.details["consultation_request"]
        assert len(consultation["file_contents"]) == 5
        assert consultation["omitted_files"] == ["file5.txt", "file6.txt", "file7.txt"]
        assert result.evidence["omitted_files"] == ["file5.txt", "file6.txt", "file7.txt"]

    def test_resolved_files_beyond_five_are_listed_as_omitted(self, ctx, tmp_path):
        """A $RESOLVED_FILES fan-out past the cap is not dropped silently (#485)."""
        for i in range(7):
            (tmp_path / f"doc{i}.md").write_text(f"doc {i}")
        ctx.gathered_evidence["resolved_files"] = [str(tmp_path / f"doc{i}.md") for i in range(7)]
        result = llm_eval_handler({"prompt": "Evaluate", "files_to_include": ["$RESOLVED_FILES"]}, ctx)
        consultation = result.details["consultation_request"]
        assert sorted(consultation["file_contents"]) == [f"doc{i}.md" for i in range(5)]
        assert consultation["omitted_files"] == ["doc5.md", "doc6.md"]

    def test_files_to_include_empty_by_default(self, ctx):
        """When files_to_include is absent, file_contents should be empty."""
        result = llm_eval_handler(
            {"prompt": "Evaluate this"},
            ctx,
        )
        assert result.details["consultation_request"]["file_contents"] == {}

    # -------------------------------------------------------------------------
    # Issue #402 Option 2: resolved_files sentinel + automatic fallback
    # -------------------------------------------------------------------------

    def test_resolved_files_sentinel_reads_all_evidence_paths(self, ctx, tmp_path):
        """`$RESOLVED_FILES` expands to every path in `gathered_evidence["resolved_files"]`."""
        for name in ("README.md", "SECURITY.md", "CONTRIBUTING.md"):
            (tmp_path / name).write_text(f"# {name}\ncontent for {name}\n")
        ctx.gathered_evidence["resolved_files"] = [
            str(tmp_path / "README.md"),
            str(tmp_path / "SECURITY.md"),
            str(tmp_path / "CONTRIBUTING.md"),
        ]

        result = llm_eval_handler(
            {"prompt": "Evaluate docs", "files_to_include": ["$RESOLVED_FILES"]},
            ctx,
        )
        fc = result.details["consultation_request"]["file_contents"]
        assert set(fc.keys()) == {"README.md", "SECURITY.md", "CONTRIBUTING.md"}
        assert "content for README.md" in fc["README.md"]

    def test_resolved_files_fallback_when_files_to_include_yields_empty(self, ctx, tmp_path):
        """The core #402 fix: `["$FOUND_FILE"]` with no found_file falls back to `resolved_files`."""
        readme = tmp_path / "README.rst"
        readme.write_text("Sphinx-style rst readme content", encoding="utf-8")
        # No `found_file` in gathered_evidence -- the failure mode from #402.
        ctx.gathered_evidence["resolved_files"] = [str(readme)]

        result = llm_eval_handler(
            {"prompt": "Evaluate README", "files_to_include": ["$FOUND_FILE"]},
            ctx,
        )
        fc = result.details["consultation_request"]["file_contents"]
        # Before the fix: {} (empty consultation).
        # After the fix: README.rst content shipped via automatic fallback.
        assert "README.rst" in fc
        assert "Sphinx-style" in fc["README.rst"]

    def test_no_fallback_when_files_to_include_already_produced_content(self, ctx, tmp_path):
        """Fallback fires only when file_contents is empty. Explicit paths win."""
        readme = tmp_path / "README.md"
        readme.write_text("explicit content")
        rst_readme = tmp_path / "README.rst"
        rst_readme.write_text("rst content that must NOT leak in")
        ctx.gathered_evidence["resolved_files"] = [str(rst_readme)]

        result = llm_eval_handler(
            {"prompt": "Evaluate", "files_to_include": ["README.md"]},
            ctx,
        )
        fc = result.details["consultation_request"]["file_contents"]
        assert set(fc.keys()) == {"README.md"}
        assert "rst content" not in fc["README.md"]

    def test_fallback_respects_five_file_cap(self, ctx, tmp_path):
        """`resolved_files` with >5 entries is capped at 5 in the fallback path."""
        paths = []
        for i in range(8):
            p = tmp_path / f"f{i}.md"
            p.write_text(f"content {i}")
            paths.append(str(p))
        ctx.gathered_evidence["resolved_files"] = paths

        result = llm_eval_handler(
            {"prompt": "Evaluate"},  # no files_to_include -> fallback fires
            ctx,
        )
        assert len(result.details["consultation_request"]["file_contents"]) == 5

    def test_no_fallback_when_gathered_evidence_has_no_resolved_files(self, ctx):
        """Absent `resolved_files` is not an error; with no document there is no consultation."""
        result = llm_eval_handler(
            {"prompt": "Evaluate", "files_to_include": ["$FOUND_FILE"]},
            ctx,
        )
        assert "consultation_request" not in result.details
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.evidence["no_document"] is True

    def test_files_to_include_skips_case_mismatched_paths(self, tmp_path, ctx):
        """Case mismatched paths in files_to_include are not loaded (issue #645)."""
        clear_dir_entries_cache()
        docs = tmp_path / "docs"
        docs.mkdir()
        (docs / "ARCHITECTURE.md").write_text("# Real Architecture")

        result = llm_eval_handler(
            {"prompt": "Evaluate", "files_to_include": ["docs/architecture.md"]},
            ctx,
        )
        # Neither spelling is loaded, so there is no document to evaluate.
        assert "consultation_request" not in result.details
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.evidence["no_document"] is True

    def test_files_to_include_deduplicates_duplicate_or_alias_files(self, tmp_path, ctx):
        """Duplicate references to same file are only loaded once (issue #645)."""
        clear_dir_entries_cache()
        (tmp_path / "README.md").write_text("# Readme Content")

        result = llm_eval_handler(
            {"prompt": "Evaluate", "files_to_include": ["README.md", "README.md"]},
            ctx,
        )
        fc = result.details["consultation_request"]["file_contents"]
        assert list(fc.keys()) == ["README.md"]
        assert fc["README.md"] == "# Readme Content"

    def test_llm_eval_records_outside_and_dangling_symlink(self, tmp_path, ctx):
        """llm_eval records outside paths and dangling symlinks in skipped_outside_repository."""
        clear_dir_entries_cache()
        outside_file = tmp_path.parent / "outside_eval.md"
        outside_file.write_text("outside doc")
        dangling = tmp_path / "dangling.md"
        try:
            dangling.symlink_to(tmp_path.parent / "nonexistent.md")
        except OSError:
            pass

        try:
            res = llm_eval_handler(
                {"prompt": "Evaluate", "files_to_include": ["../outside_eval.md", "dangling.md"]},
                ctx,
            )
            assert res.status == HandlerResultStatus.INCONCLUSIVE
            skipped = res.evidence.get("skipped_outside_repository", [])
            assert any("outside_eval.md" in p for p in skipped)
            if dangling.is_symlink():
                assert "dangling.md" in skipped
        finally:
            if outside_file.exists():
                outside_file.unlink()

    def test_llm_eval_chooses_handwritten_prompt_when_generated_marker_absent(self, ctx, tmp_path):
        """Issue #651: hand-written document lacking generated_marker uses handwritten_prompt and hints."""
        doc_dir = tmp_path / "docs"
        doc_dir.mkdir(parents=True, exist_ok=True)
        tm_file = doc_dir / "THREAT_MODEL.md"
        tm_file.write_text(
            "# Threat Model\n\n"
            "## Architecture & Scope\n"
            "This project is a REST API service.\n\n"
            "## STRIDE Analysis\n"
            "| Threat | Mitigation |\n"
            "| Spoofing | MFA enforced on admin endpoints |\n",
            encoding="utf-8",
        )

        config = {
            "prompt": "Snippet verification prompt (asserts >>> markers)",
            "handwritten_prompt": "Coverage and specificity evaluation prompt",
            "generated_marker": "<!-- darnit:verification-prompt-block -->",
            "analysis_hints": ["Look for >>> markers in snippets"],
            "handwritten_analysis_hints": ["Assess STRIDE coverage and component specificity"],
            "files_to_include": ["docs/THREAT_MODEL.md"],
        }
        res = llm_eval_handler(config, ctx)
        assert res.status == HandlerResultStatus.INCONCLUSIVE
        assert res.evidence.get("llm_prompt_variant") == "handwritten"
        consultation = res.details["consultation_request"]
        assert consultation["prompt"] == "Coverage and specificity evaluation prompt"
        assert consultation["analysis_hints"] == ["Assess STRIDE coverage and component specificity"]

    def test_llm_eval_chooses_default_prompt_when_generated_marker_present(self, ctx, tmp_path):
        """Issue #651: document containing generated_marker uses standard prompt."""
        tm_file = tmp_path / "THREAT_MODEL.md"
        tm_file.write_text(
            "# Threat Model Report\n\n"
            "<!-- darnit:verification-prompt-block -->\n"
            "Generated by darnit discovery pipeline.\n",
            encoding="utf-8",
        )

        config = {
            "prompt": "Snippet verification prompt (asserts >>> markers)",
            "handwritten_prompt": "Coverage and specificity evaluation prompt",
            "generated_marker": "<!-- darnit:verification-prompt-block -->",
            "analysis_hints": ["Look for >>> markers in snippets"],
            "handwritten_analysis_hints": ["Assess STRIDE coverage and component specificity"],
            "files_to_include": ["THREAT_MODEL.md"],
        }
        res = llm_eval_handler(config, ctx)
        assert res.status == HandlerResultStatus.INCONCLUSIVE
        assert res.evidence.get("llm_prompt_variant") == "default"
        consultation = res.details["consultation_request"]
        assert consultation["prompt"] == "Snippet verification prompt (asserts >>> markers)"
        assert consultation["analysis_hints"] == ["Look for >>> markers in snippets"]

    def test_llm_eval_defaults_to_standard_prompt_without_handwritten_config(self, ctx, tmp_path):
        """When handwritten_prompt is not defined, standard prompt is always used."""
        tm_file = tmp_path / "THREAT_MODEL.md"
        tm_file.write_text("# Hand-written model without generator tags\n", encoding="utf-8")

        config = {
            "prompt": "Standard prompt",
            "analysis_hints": ["Standard hint"],
            "files_to_include": ["THREAT_MODEL.md"],
        }
        res = llm_eval_handler(config, ctx)
        assert res.status == HandlerResultStatus.INCONCLUSIVE
        assert "llm_prompt_variant" not in res.evidence
        consultation = res.details["consultation_request"]
        assert consultation["prompt"] == "Standard prompt"
        assert consultation["analysis_hints"] == ["Standard hint"]

    @pytest.mark.parametrize("prefix_len", [12_000, 9_990, 80_000])
    def test_llm_eval_detects_generated_marker_past_10000_chars(self, ctx, tmp_path, prefix_len):
        """Issue #651 / PR #794 review: generated_marker past the 10KB preview cut,
        spanning the 10,000-char boundary, or across 64KB scan chunks still selects
        the default generator prompt while keeping file_contents capped at 10,000 chars.
        """
        tm_file = tmp_path / "THREAT_MODEL.md"
        marker = "<!-- darnit:verification-prompt-block -->"
        tm_file.write_text(("a" * prefix_len) + marker + "\nend\n", encoding="utf-8")

        config = {
            "prompt": "Snippet verification prompt (asserts >>> markers)",
            "handwritten_prompt": "Coverage and specificity evaluation prompt",
            "generated_marker": marker,
            "analysis_hints": ["Look for >>> markers in snippets"],
            "handwritten_analysis_hints": ["Assess STRIDE coverage and component specificity"],
            "files_to_include": ["THREAT_MODEL.md"],
        }
        res = llm_eval_handler(config, ctx)
        assert res.status == HandlerResultStatus.INCONCLUSIVE
        assert res.evidence.get("llm_prompt_variant") == "default"
        consultation = res.details["consultation_request"]
        assert consultation["prompt"] == "Snippet verification prompt (asserts >>> markers)"
        assert consultation["analysis_hints"] == ["Look for >>> markers in snippets"]
        assert len(consultation["file_contents"]["THREAT_MODEL.md"]) == 10_000

    def test_llm_eval_does_not_scan_outside_repository_marker(self, ctx, tmp_path):
        """Files outside the repository are never scanned for generated_marker."""
        clear_dir_entries_cache()
        marker = "<!-- darnit:verification-prompt-block -->"
        outside_file = tmp_path.parent / "outside_generated_tm.md"
        outside_file.write_text(f"# Generated\n{marker}\n", encoding="utf-8")
        inside_file = tmp_path / "THREAT_MODEL.md"
        inside_file.write_text("# Hand-written Threat Model\n", encoding="utf-8")

        config = {
            "prompt": "Default prompt",
            "handwritten_prompt": "Handwritten prompt",
            "generated_marker": marker,
            "files_to_include": ["../outside_generated_tm.md", "THREAT_MODEL.md"],
        }
        try:
            res = llm_eval_handler(config, ctx)
            assert res.evidence.get("llm_prompt_variant") == "handwritten"
            consultation = res.details["consultation_request"]
            assert consultation["prompt"] == "Handwritten prompt"
            skipped = res.evidence.get("skipped_outside_repository", [])
            assert any("outside_generated_tm.md" in p for p in skipped)
        finally:
            if outside_file.exists():
                outside_file.unlink()


# =============================================================================
# manual_steps_handler
# =============================================================================


class TestManualStepsHandler:
    """Tests for the manual_steps built-in handler."""

    def test_returns_inconclusive_with_steps(self, ctx):
        steps = ["Check the config", "Verify the output"]
        result = manual_steps_handler({"steps": steps}, ctx)
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.evidence["verification_steps"] == steps
        assert result.details["verification_steps"] == steps

    def test_default_steps_when_none_provided(self, ctx):
        result = manual_steps_handler({}, ctx)
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert len(result.evidence["verification_steps"]) > 0


# =============================================================================
# file_create_handler (remediation)
# =============================================================================


class TestFileCreateHandler:
    """Tests for the file_create remediation handler.

    Feature 043 (research R6, FR-022): the handler returns the planned
    FileChange and never writes; the remediation executor is the single writer.
    """

    def test_plans_file_with_content_without_writing_r6(self, tmp_path, ctx):
        result = file_create_handler(
            {"path": "NEW_FILE.md", "content": "# Created"},
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["file_changes"] == [
            FileChange(path="NEW_FILE.md", action="create", content="# Created").model_dump(mode="json")
        ]
        assert not (tmp_path / "NEW_FILE.md").exists(), "R6: the executor is the single writer"

    def test_existing_file_is_unchanged_already_exists_fr017(self, tmp_path, ctx):
        (tmp_path / "EXISTS.md").write_text("original")
        result = file_create_handler(
            {"path": "EXISTS.md", "content": "overwritten"},
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS
        [change] = result.evidence["file_changes"]
        assert (change["action"], change["reason"]) == ("none", "already_exists"), "FR-017: nothing changed"
        assert (tmp_path / "EXISTS.md").read_text() == "original"

    def test_overwrite_flag_plans_a_modify_without_writing_r6(self, tmp_path, ctx):
        (tmp_path / "EXISTS.md").write_text("original")
        result = file_create_handler(
            {"path": "EXISTS.md", "content": "new content", "overwrite": True},
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS
        [change] = result.evidence["file_changes"]
        assert (change["action"], change["content"]) == ("modify", "new content")
        assert (tmp_path / "EXISTS.md").read_text() == "original", "R6: the executor is the single writer"

    def test_plans_nested_path_without_creating_directories_r6(self, tmp_path, ctx):
        result = file_create_handler(
            {"path": "deep/nested/FILE.md", "content": "nested"},
            ctx,
        )
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["file_changes"][0]["path"] == "deep/nested/FILE.md"
        assert not (tmp_path / "deep").exists(), "R6: the executor is the single writer"

    def test_error_when_no_path(self, ctx):
        result = file_create_handler({}, ctx)
        assert result.status == HandlerResultStatus.ERROR

    def test_error_when_no_content(self, ctx):
        result = file_create_handler({"path": "FILE.md"}, ctx)
        assert result.status == HandlerResultStatus.ERROR

    def test_error_when_path_leaves_the_repository(self, ctx):
        result = file_create_handler({"path": "../outside.md", "content": "x"}, ctx)
        assert result.status == HandlerResultStatus.ERROR


# =============================================================================
# api_call removed (feature 043)
# =============================================================================


class TestApiCallRemoved:
    """api_call is replaced by platform_setting (feature 043, FR-009; framework-design Appendix C)."""

    def test_api_call_handler_replaced_by_platform_setting(self):
        from darnit.sieve import builtin_handlers

        assert not hasattr(builtin_handlers, "api_call_handler"), "FR-009: no second platform write path"
        assert hasattr(builtin_handlers, "platform_setting_handler")


# =============================================================================
# project_update_handler (remediation)
# =============================================================================


class TestProjectUpdateHandler:
    """Tests for the project_update remediation handler."""

    def test_returns_pass_with_updates(self, ctx):
        updates = {"security.policy.path": "SECURITY.md"}
        result = project_update_handler({"updates": updates}, ctx)
        assert result.status == HandlerResultStatus.PASS
        assert result.evidence["updates"] == updates
        assert result.details["project_updates"] == updates

    def test_inconclusive_when_no_updates(self, ctx):
        result = project_update_handler({"updates": {}}, ctx)
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_inconclusive_when_updates_missing(self, ctx):
        result = project_update_handler({}, ctx)
        assert result.status == HandlerResultStatus.INCONCLUSIVE
