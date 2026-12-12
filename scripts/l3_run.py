#!/usr/bin/env python3
"""Create a zero-to-L3 run: a fresh copy of a reference project, and a darnit session for it.

The run takes a reference project from its pre-compliance commit to OpenSSF
Baseline Level 3 through the product flow (/darnit-comply and the MCP tools),
on a real repository (docs/design/zero-to-l3.md). This script does the setup:

- creates a new public repository in a test organization, named
  <project>-l3-<timestamp>, and pushes the reference's pinned commit to it as main;
- clones the copy into the run directory, so darnit's pull requests land on the copy;
- writes an isolated darnit session: its own HOME, an operator configuration that
  trusts only the copy, the skills as a plugin, the MCP configuration, a launcher
  that passes the GitHub token to darnit only, and the answers for the copy.

Reference projects come from scripts/comply_replay.toml.

    uv run python scripts/l3_run.py create --org ORG --project wtf-frontend \\
        --maintainer @LOGIN --security-contact EMAIL [--dry-run]

The copy is public: branch protection and rulesets are not available on private
repositories of a free organization, and the platform controls need them. The
script refuses to create a copy in the reference's own organization.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

REFERENCES_TOML = Path(__file__).with_name("comply_replay.toml")

DISALLOWED_TOOLS: tuple[str, ...] = ("mcp__darnit__create_test_repository",)


@dataclass(frozen=True)
class Reference:
    name: str
    url: str
    commit: str
    owner: str
    framework: str
    answers: dict


def load_reference(name: str, path: Path = REFERENCES_TOML) -> Reference:
    """The reference project NAME from scripts/comply_replay.toml."""
    refs = tomllib.loads(path.read_text(encoding="utf-8"))["references"]
    if name not in refs:
        raise KeyError(f"no reference named {name!r} in {path}")
    r = refs[name]
    return Reference(
        name=name,
        url=r["url"],
        commit=r["commit"],
        owner=r["owner"],
        framework=r["framework"],
        answers=dict(r.get("answers", {})),
    )


def run_repo_name(project: str, now: datetime) -> str:
    return f"{project}-l3-{now:%Y%m%d-%H%M%S}"


def copy_answers(
    base: dict, *, maintainers: list[str], security_contact: str, required_status_checks: list[str]
) -> dict:
    """The reference's answers, with the values that describe the copy replaced."""
    return {
        **base,
        "maintainers": list(maintainers),
        "security_contact": security_contact,
        "required_status_checks": list(required_status_checks),
    }


def operator_config_toml(identity: str) -> str:
    return (
        "schema_version = 1\n"
        "\n"
        "[trust]\n"
        f'repos = ["{identity}"]\n'
        "\n"
        "[remediation]\n"
        'platform = "prompt"\n'
        'high_impact = "prompt"\n'
    )


def launcher_script(darnit_bin: Path, real_home: Path) -> str:
    """Bash launcher: fetch the token from the person's gh login at launch, give it to darnit only."""
    return (
        "#!/bin/bash\n"
        "# Fetch the GitHub token at launch (real HOME); pass it to darnit only, in its environment.\n"
        f't=$(env -u GH_CONFIG_DIR -u XDG_CONFIG_HOME HOME="{real_home}" gh auth token 2>/dev/null)'
        ' || { echo "darnit-gh: gh auth token failed" >&2; exit 1; }\n'
        "export GH_TOKEN=$t\n"
        f'exec "{darnit_bin}" "$@"\n'
    )


def mcp_config(run_dir: Path) -> dict:
    home = str(run_dir / "darnit-home")
    return {
        "mcpServers": {
            "darnit": {
                "command": str(run_dir / "darnit-gh.sh"),
                "args": ["serve", "--framework", "openssf-baseline"],
                "env": {
                    "HOME": home,
                    "XDG_CONFIG_HOME": f"{home}/.config",
                    "XDG_DATA_HOME": f"{home}/.local/share",
                    "XDG_CACHE_HOME": f"{home}/.cache",
                    "GH_CONFIG_DIR": f"{home}/gh",
                },
            }
        }
    }


def start_script(run_dir: Path) -> str:
    """Bash script that starts the Claude Code session in the copy with only darnit's MCP server."""
    return (
        "#!/bin/bash\n"
        "# Start the run session (spends tokens on your Claude login). Add e.g. --model claude-opus-5-5.\n"
        f'cd "{run_dir}/repo"\n'
        "exec env -u GH_TOKEN -u GITHUB_TOKEN claude \\\n"
        "  --setting-sources project \\\n"
        f'  --strict-mcp-config --mcp-config "{run_dir}/mcp.json" \\\n'
        f'  --plugin-dir "{run_dir}/plugin" \\\n'
        f"  --disallowedTools {' '.join(DISALLOWED_TOOLS)} \\\n"
        '  "$@"\n'
    )
