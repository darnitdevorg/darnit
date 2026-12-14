"""Regression tests for yaml_inject_handler."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from darnit.sieve.builtin_handlers import yaml_inject_handler
from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus


def _run_inject(repo: Path, content: str, *, key: str = "permissions", value: str = "{}", insert_after: str = "on"):
    workflows = repo / ".github" / "workflows"
    workflows.mkdir(parents=True, exist_ok=True)
    wf = workflows / "ci.yml"
    wf.write_text(content, encoding="utf-8")
    ctx = HandlerContext(local_path=str(repo))
    return yaml_inject_handler(
        {"files": ".github/workflows/*.yml", "key": key, "value": value, "insert_after": insert_after},
        ctx,
    )


@pytest.mark.unit
class TestYamlInjectHandler:
    def test_multiline_target_block_with_blank_lines_and_comments_produces_valid_yaml(self, tmp_path: Path) -> None:
        workflow = (
            "name: CI\n"
            "\n"
            "on:\n"
            "  push:\n"
            "    branches: [main]\n"
            "\n"
            "  # Also run on PRs\n"
            "  pull_request:\n"
            "    branches: [main]\n"
            "\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
        )
        res = _run_inject(tmp_path, workflow)
        assert res.status == HandlerResultStatus.PASS
        change = res.evidence["file_changes"][0]
        assert change["action"] == "modify"
        rendered = change["content"]

        parsed = yaml.safe_load(rendered)
        assert parsed["permissions"] == {}
        on_block = parsed.get("on", parsed.get(True))
        assert "push" in on_block
        assert "pull_request" in on_block
        assert "test" in parsed["jobs"]
        assert rendered.index("pull_request:") < rendered.index("permissions: {}") < rendered.index("jobs:")

    def test_unindented_sequence_in_target_block_produces_valid_yaml(self, tmp_path: Path) -> None:
        workflow = "name: CI\non:\n- push\n\n- pull_request\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        res = _run_inject(tmp_path, workflow)
        rendered = res.evidence["file_changes"][0]["content"]
        parsed = yaml.safe_load(rendered)
        assert parsed["permissions"] == {}
        assert parsed.get("on", parsed.get(True)) == ["push", "pull_request"]
        assert rendered.index("- pull_request") < rendered.index("permissions: {}") < rendered.index("jobs:")

    def test_target_block_at_eof_preserves_trailing_newline(self, tmp_path: Path) -> None:
        workflow = "name: Triggers Only\non:\n  push:\n    branches: [main]\n\n  pull_request:\n    branches: [main]\n"
        res = _run_inject(tmp_path, workflow)
        rendered = res.evidence["file_changes"][0]["content"]
        parsed = yaml.safe_load(rendered)
        assert parsed["permissions"] == {}
        assert "pull_request" in parsed.get("on", parsed.get(True))
        assert rendered.endswith("\n")

    def test_missing_insert_after_inserts_after_leading_comments_and_doc_start(self, tmp_path: Path) -> None:
        workflow = (
            "# SPDX-License-Identifier: Apache-2.0\n"
            "# CI workflow\n"
            "---\n"
            "name: CI\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
        )
        res = _run_inject(tmp_path, workflow)
        rendered = res.evidence["file_changes"][0]["content"]
        parsed = yaml.safe_load(rendered)
        assert parsed["permissions"] == {}
        assert rendered.startswith("# SPDX-License-Identifier: Apache-2.0\n# CI workflow\n---\n")
        assert rendered.index("---") < rendered.index("permissions: {}") < rendered.index("name: CI")

    def test_missing_insert_after_without_comments_has_no_leading_blank_line(self, tmp_path: Path) -> None:
        workflow = "jobs:\n  test:\n    runs-on: ubuntu-latest\n"
        res = _run_inject(tmp_path, workflow)
        rendered = res.evidence["file_changes"][0]["content"]
        parsed = yaml.safe_load(rendered)
        assert parsed["permissions"] == {}
        assert rendered.startswith("permissions: {}\njobs:")

    def test_skips_when_top_level_key_already_exists(self, tmp_path: Path) -> None:
        workflow = "on: push\npermissions: read-all\njobs: {}\n"
        res = _run_inject(tmp_path, workflow)
        assert res.status == HandlerResultStatus.PASS
        change = res.evidence["file_changes"][0]
        assert change["action"] == "none"
        assert change["reason"] == "already_exists"

    def test_does_not_skip_when_key_only_appears_inside_block_scalar(self, tmp_path: Path) -> None:
        workflow = (
            "name: CI\n"
            "on: push\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - run: |\n"
            "          echo ok\n"
            "permissions: fake\n"
        )
        # Note: unindented 'permissions: fake' would be top-level, whereas indented is inside run:
        workflow_indented = workflow.replace("permissions: fake", "          permissions: fake")
        res = _run_inject(tmp_path, workflow_indented)
        change = res.evidence["file_changes"][0]
        assert change["action"] == "modify"
        parsed = yaml.safe_load(change["content"])
        assert parsed["permissions"] == {}
