"""Regression checks for plugin authoring documentation and examples."""

from __future__ import annotations

import re
import shlex
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGING_GUIDE = REPO_ROOT / "docs" / "packaging-plugins.md"
HELLO_README = REPO_ROOT / "packages" / "darnit-hello" / "README.md"

_TOML_BLOCK = re.compile(r"^```toml\n(.*?)^```", re.MULTILINE | re.DOTALL)
_BASH_BLOCK = re.compile(r"^```bash\n(.*?)^```", re.MULTILINE | re.DOTALL)


def _toml_blocks(path: Path) -> list[dict]:
    blocks = []
    for match in _TOML_BLOCK.finditer(path.read_text(encoding="utf-8")):
        blocks.append(tomllib.loads(match.group(1)))
    return blocks


def _darnit_cli_invocations(path: Path) -> list[list[str]]:
    invocations: list[list[str]] = []
    for match in _BASH_BLOCK.finditer(path.read_text(encoding="utf-8")):
        for raw_line in match.group(1).splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line.startswith("darnit "):
                continue
            tokens = shlex.split(line)
            invocations.append(tokens[1:])
    return invocations


@pytest.mark.unit
def test_packaging_guide_pyproject_uses_darnit_core_dependency() -> None:
    project_blocks = [b["project"] for b in _toml_blocks(PACKAGING_GUIDE) if "project" in b]
    assert project_blocks, "expected a [project] TOML example in docs/packaging-plugins.md"
    for project in project_blocks:
        deps = [Requirement(dep).name for dep in project.get("dependencies", [])]
        assert "darnit-core" in deps
        assert "darnit" not in deps


@pytest.mark.unit
def test_packaging_guide_framework_toml_validates() -> None:
    from darnit.config import load_controls_from_framework, validate_framework_config
    from darnit.config.framework_schema import FrameworkConfig
    from darnit.server.tools import BUILTIN_TOOLS

    framework_blocks = [
        b for b in _toml_blocks(PACKAGING_GUIDE) if "mcp" in b or "framework" in b or "metadata" in b
    ]
    assert framework_blocks, "expected a framework TOML example in docs/packaging-plugins.md"

    for block in framework_blocks:
        config = FrameworkConfig.model_validate(block)
        assert validate_framework_config(config) == []
        controls = load_controls_from_framework(config)
        assert len(controls) > 0

        tools = (block.get("mcp") or {}).get("tools") or {}
        for tool_name, spec in tools.items():
            builtin = spec.get("builtin")
            if builtin is not None:
                assert builtin in BUILTIN_TOOLS, f"{tool_name} uses unknown builtin {builtin!r}"


@pytest.mark.unit
@pytest.mark.parametrize("doc_path", [PACKAGING_GUIDE, HELLO_README], ids=["packaging-guide", "darnit-hello-readme"])
def test_documented_cli_commands_parse(doc_path: Path) -> None:
    from darnit.cli import create_parser

    parser = create_parser()
    invocations = _darnit_cli_invocations(doc_path)
    assert invocations, f"expected darnit CLI examples in {doc_path}"
    for argv in invocations:
        args = parser.parse_args(argv)
        assert hasattr(args, "func")
