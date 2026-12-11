"""Unit tests for ``yaml_inject_handler`` and YAML block-boundary insertion."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from darnit.sieve.builtin_handlers import yaml_inject_handler
from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus


def _ctx(repo: Path) -> HandlerContext:
    return HandlerContext(
        local_path=str(repo),
        owner="octo",
        repo="hello",
        default_branch="main",
        control_id="OSPS-AC-04.01",
    )


def _run_inject(repo: Path, workflow_text: str, **config_overrides) -> tuple[object, str | None]:
    wf_dir = repo / ".github" / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    wf_path = wf_dir / "ci.yml"
    wf_path.write_text(workflow_text, encoding="utf-8")

    config = {
        "files": ".github/workflows/*.yml",
        "key": "permissions",
        "value": "{}",
        "insert_after": "on",
        **config_overrides,
    }
    result = yaml_inject_handler(config, _ctx(repo))
    changes = (result.evidence or {}).get("file_changes") or []
    modified_content = next(
        (c["content"] for c in changes if isinstance(c, dict) and c.get("action") == "modify"),
        None,
    )
    return result, modified_content


class TestYamlInjectBlockBoundaries:
    """Verify injected top-level keys never split an ``insert_after`` YAML block."""

    def test_blank_line_inside_on_block_produces_valid_yaml(self, tmp_path: Path) -> None:
        workflow = (
            "name: CI\n"
            "on:\n"
            "  push:\n"
            "    branches: [main]\n"
            "\n"
            "  pull_request:\n"
            "    branches: [main]\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - run: echo hi\n"
        )
        result, output = _run_inject(tmp_path, workflow)
        assert result.status == HandlerResultStatus.PASS
        assert output is not None

        parsed = yaml.safe_load(output)
        assert parsed["permissions"] == {}
        # PyYAML 1.1 loads bare `on` as boolean True
        triggers = parsed.get("on", parsed.get(True))
        assert set(triggers.keys()) == {"push", "pull_request"}
        assert "test" in parsed["jobs"]
        # permissions must appear after pull_request and before jobs
        assert output.index("pull_request:") < output.index("permissions: {}") < output.index("jobs:")

    def test_multiple_blank_lines_and_comments_inside_on_block(self, tmp_path: Path) -> None:
        workflow = (
            "name: CI\n"
            "on:\n"
            "  push:\n"
            "    branches: [main]\n"
            "\n"
            "  # Trigger on PRs too\n"
            "  pull_request:\n"
            "    branches: [main]\n"
            "\n"
            "  workflow_dispatch:\n"
            "\n"
            "# Build and test jobs\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
        )
        result, output = _run_inject(tmp_path, workflow)
        assert result.status == HandlerResultStatus.PASS
        assert output is not None

        parsed = yaml.safe_load(output)
        assert parsed["permissions"] == {}
        triggers = parsed.get("on", parsed.get(True))
        assert set(triggers.keys()) == {"push", "pull_request", "workflow_dispatch"}
        # Comment preceding jobs: stays attached to jobs:
        assert output.index("workflow_dispatch:") < output.index("permissions: {}")
        assert output.index("permissions: {}") < output.index("# Build and test jobs")
        assert output.index("# Build and test jobs") < output.index("jobs:")

    def test_column_zero_sequence_under_on_block(self, tmp_path: Path) -> None:
        workflow = (
            "name: CI\n"
            "on:\n"
            "- push\n"
            "- pull_request\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
        )
        result, output = _run_inject(tmp_path, workflow)
        assert result.status == HandlerResultStatus.PASS
        assert output is not None

        parsed = yaml.safe_load(output)
        assert parsed["permissions"] == {}
        triggers = parsed.get("on", parsed.get(True))
        assert triggers == ["push", "pull_request"]
        assert output.index("- pull_request") < output.index("permissions: {}") < output.index("jobs:")

    @pytest.mark.parametrize(
        "on_line",
        [
            "on: push",
            "on: [push, pull_request]",
            '"on":\n  push:\n    branches: [main]',
            "'on':\n  push:\n    branches: [main]",
        ],
    )
    def test_inline_flow_and_quoted_on_keys(self, tmp_path: Path, on_line: str) -> None:
        workflow = f"name: CI\n{on_line}\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        result, output = _run_inject(tmp_path, workflow)
        assert result.status == HandlerResultStatus.PASS
        assert output is not None

        parsed = yaml.safe_load(output)
        assert parsed["permissions"] == {}
        assert "test" in parsed["jobs"]
        assert output.index("permissions: {}") < output.index("jobs:")

    def test_insert_after_block_at_eof(self, tmp_path: Path) -> None:
        workflow = (
            "name: Minimal\n"
            "on:\n"
            "  push:\n"
            "\n"
            "  workflow_dispatch:\n"
        )
        result, output = _run_inject(tmp_path, workflow)
        assert result.status == HandlerResultStatus.PASS
        assert output is not None

        parsed = yaml.safe_load(output)
        assert parsed["permissions"] == {}
        triggers = parsed.get("on", parsed.get(True))
        assert set(triggers.keys()) == {"push", "workflow_dispatch"}

    def test_missing_insert_after_inserts_after_leading_comments_and_doc_marker(
        self, tmp_path: Path
    ) -> None:
        workflow = (
            "# Header comment\n"
            "---\n"
            "name: Custom\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
        )
        result, output = _run_inject(tmp_path, workflow)
        assert result.status == HandlerResultStatus.PASS
        assert output is not None

        parsed = yaml.safe_load(output)
        assert parsed["permissions"] == {}
        assert parsed["name"] == "Custom"
        assert output.index("# Header comment") < output.index("---") < output.index("permissions: {}")
        assert output.index("permissions: {}") < output.index("name: Custom")


class TestYamlInjectIdempotencyAndErrors:
    """Verify existing top-level keys are skipped and missing config/files handled cleanly."""

    def test_existing_top_level_key_is_skipped(self, tmp_path: Path) -> None:
        workflow = (
            "name: CI\n"
            "on: push\n"
            "permissions:\n"
            "  contents: read\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
        )
        result, output = _run_inject(tmp_path, workflow)
        assert result.status == HandlerResultStatus.PASS
        assert output is None
        changes = result.evidence["file_changes"]
        assert len(changes) == 1
        assert changes[0]["action"] == "none"
        assert changes[0]["reason"] == "already_exists"

    def test_job_level_permissions_does_not_prevent_top_level_injection(self, tmp_path: Path) -> None:
        workflow = (
            "name: CI\n"
            "on:\n"
            "  push:\n"
            "\n"
            "  pull_request:\n"
            "jobs:\n"
            "  test:\n"
            "    permissions:\n"
            "      contents: read\n"
            "    runs-on: ubuntu-latest\n"
        )
        result, output = _run_inject(tmp_path, workflow)
        assert result.status == HandlerResultStatus.PASS
        assert output is not None

        parsed = yaml.safe_load(output)
        assert parsed["permissions"] == {}
        assert parsed["jobs"]["test"]["permissions"] == {"contents": "read"}

    def test_no_matching_files_returns_inconclusive(self, tmp_path: Path) -> None:
        result = yaml_inject_handler(
            {"files": ".github/workflows/*.yml", "key": "permissions", "value": "{}"},
            _ctx(tmp_path),
        )
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_missing_required_config_returns_error(self, tmp_path: Path) -> None:
        result = yaml_inject_handler({"files": ".github/workflows/*.yml"}, _ctx(tmp_path))
        assert result.status == HandlerResultStatus.ERROR

