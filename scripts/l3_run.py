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

`tokens RUN_DIR` reports what the run's Claude Code sessions used: model calls, input and
output tokens, context size, and which tools filled the context.

Reference projects come from scripts/comply_replay.toml.

    uv run python scripts/l3_run.py create --org ORG --project wtf-frontend \\
        --maintainer @LOGIN --security-contact EMAIL [--dry-run]
    uv run python scripts/l3_run.py tokens RUN_DIR

The copy is public: branch protection and rulesets are not available on private
repositories of a free organization, and the platform controls need them. The
script refuses to create a copy in the reference's own organization.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

REFERENCES_TOML = Path(__file__).with_name("comply_replay.toml")
REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = REPO_ROOT / "packages" / "darnit" / "src" / "darnit" / "skills"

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
        "export GIT_TERMINAL_PROMPT=0\n"
        f'exec "{darnit_bin}" "$@"\n'
    )


def gitconfig_text(name: str, email: str, gh_path: str) -> str:
    """darnit-home/.gitconfig: git pushes authenticate through gh (which reads GH_TOKEN), as you."""
    return (
        '[credential "https://github.com"]\n'
        "\thelper =\n"
        f"\thelper = !{gh_path} auth git-credential\n"
        "[user]\n"
        f"\tname = {name}\n"
        f"\temail = {email}\n"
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


def _answer_text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value) if value else "(none)"
    return str(value)


def start_script(run_dir: Path, target: str, answers: dict | None = None) -> str:
    """Bash script that starts the Claude Code session in the copy with only darnit's MCP server.

    TARGET is the copy (org/name). darnit sends platform changes to the repository the person
    names, so the script says which one to name. ANSWERS (answers.json) are printed before
    launch: darnit asks for each value, and the person types them.
    """
    printed = ""
    if answers:
        lines = "".join(f"  {key}: {_answer_text(value)}\n" for key, value in answers.items())
        printed = (
            f"cat <<'ANSWERS'\nWhen darnit asks for project data, answer with these (answers.json):\n{lines}ANSWERS\n"
        )
    return (
        "#!/bin/bash\n"
        "# Start the run session (spends tokens on your Claude login). Add e.g. --model claude-opus-5-5.\n"
        f'echo "When darnit asks which repository, answer: {target} (never the original project)"\n'
        f"{printed}"
        f'cd "{run_dir}/repo"\n'
        "exec env -u GH_TOKEN -u GITHUB_TOKEN claude \\\n"
        "  --setting-sources project \\\n"
        f'  --strict-mcp-config --mcp-config "{run_dir}/mcp.json" \\\n'
        f'  --plugin-dir "{run_dir}/plugin" \\\n'
        f"  --disallowedTools {' '.join(DISALLOWED_TOOLS)} \\\n"
        '  "$@"\n'
    )


def copy_url(org: str, name: str) -> str:
    return f"https://github.com/{org}/{name}.git"


def plan_actions(org: str, name: str, ref: Reference, workdir: Path) -> list[list[str]]:
    """The commands that create the copy and clone it into WORKDIR/repo, in order."""
    if org.lower() == ref.owner.lower():
        raise ValueError(f"refusing to create a run copy in the source organization {ref.owner!r}")
    url = copy_url(org, name)
    source = str(workdir / "source")
    return [
        [
            "gh",
            "repo",
            "create",
            f"{org}/{name}",
            "--public",
            "--description",
            f"darnit zero-to-L3 run copy of {ref.name} at {ref.commit}",
        ],
        ["git", "clone", "--quiet", ref.url, source],
        ["git", "-C", source, "push", "--quiet", url, f"{ref.commit}:refs/heads/main"],
        ["gh", "api", "-X", "PATCH", f"repos/{org}/{name}", "-f", "default_branch=main", "--silent"],
        ["git", "clone", "--quiet", url, str(workdir / "repo")],
    ]


def _git_identity() -> tuple[str, str]:
    """The person's global git user.name and user.email, for darnit's commits in the copy."""
    values = []
    for key in ("user.name", "user.email"):
        out = subprocess.run(["git", "config", "--global", key], capture_output=True, text=True).stdout.strip()
        if not out:
            raise SystemExit(f"git {key} is not set globally; set it before creating a run")
        values.append(out)
    return values[0], values[1]


def _write(path: Path, text: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)


def create_run(
    org: str,
    project: str,
    maintainers: list[str],
    security_contact: str,
    root: Path,
    *,
    dry_run: bool,
    now: datetime,
) -> Path:
    """Create the copy on GitHub and the run directory; return the run directory."""
    ref = load_reference(project)
    name = run_repo_name(project, now)
    run_dir = root / name
    actions = plan_actions(org, name, ref, run_dir)
    if run_dir.exists():
        raise SystemExit(f"run directory already exists: {run_dir}")
    files = ["darnit-home/.config/darnit/config.toml", "plugin/", "mcp.json", "darnit-gh.sh", "start.sh"]
    files += ["answers.json", "run.json"]
    if dry_run:
        for a in actions:
            print(" ".join(a))
        for f in files:
            print(f"would write {run_dir / f}")
        return run_dir
    if subprocess.run(["gh", "repo", "view", f"{org}/{name}"], capture_output=True).returncode == 0:
        raise SystemExit(f"repository already exists: {org}/{name}")

    run_dir.mkdir(parents=True)
    for a in actions:
        subprocess.run(a, check=True)
    origin = subprocess.run(
        ["git", "-C", str(run_dir / "repo"), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if origin != copy_url(org, name):
        raise SystemExit(f"clone origin is {origin!r}, expected {copy_url(org, name)!r}; stopping")
    shutil.rmtree(run_dir / "source")

    home = run_dir / "darnit-home"
    (home / "gh").mkdir(parents=True)
    home.chmod(0o700)
    _write(home / ".config" / "darnit" / "config.toml", operator_config_toml(f"github.com/{org}/{name}"), 0o600)
    _write(home / ".gitconfig", gitconfig_text(*_git_identity(), shutil.which("gh") or "gh"), 0o600)
    darnit_sha = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    shutil.copytree(SKILLS_DIR, run_dir / "plugin" / "skills")
    plugin = {"name": "darnit", "version": "0.0.0-l3run", "description": f"darnit skills at {darnit_sha[:8]}"}
    _write(run_dir / "plugin" / ".claude-plugin" / "plugin.json", json.dumps(plugin) + "\n", 0o644)
    _write(run_dir / "mcp.json", json.dumps(mcp_config(run_dir), indent=1) + "\n", 0o644)
    _write(run_dir / "darnit-gh.sh", launcher_script(Path(sys.executable).parent / "darnit", Path.home()), 0o700)
    answers = copy_answers(
        ref.answers, maintainers=maintainers, security_contact=security_contact, required_status_checks=[]
    )
    _write(run_dir / "start.sh", start_script(run_dir, f"{org}/{name}", answers), 0o755)
    _write(run_dir / "answers.json", json.dumps(answers, indent=1) + "\n", 0o644)
    run = {
        "org": org,
        "repo": name,
        "source_url": ref.url,
        "commit": ref.commit,
        "darnit_commit": darnit_sha,
        "created_at": now.astimezone(UTC).isoformat(),
    }
    _write(run_dir / "run.json", json.dumps(run, indent=1) + "\n", 0o644)
    print(f"run directory: {run_dir}")
    print(f"start: {run_dir / 'start.sh'}")
    return run_dir


def transcript_dir(run_dir: Path, projects: Path) -> Path:
    """Claude Code's transcript directory for a session started in RUN_DIR/repo (start.sh)."""
    return projects / re.sub(r"[^A-Za-z0-9]", "-", str(run_dir / "repo"))


@dataclass
class SessionUsage:
    """Token use of one Claude Code transcript; each model call is counted once."""

    name: str
    model_calls: int = 0
    input_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0
    first_context: int = 0
    peak_context: int = 0
    started: str = ""
    ended: str = ""
    models: Counter = field(default_factory=Counter)
    tool_calls: Counter = field(default_factory=Counter)
    tool_result_chars: Counter = field(default_factory=Counter)


def _result_chars(content: object) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(c.get("text", "")) if isinstance(c, dict) else 0 for c in content)
    return 0


def session_usage(path: Path) -> SessionUsage:
    """Read a transcript. A model call can span several records with the same message id."""
    u = SessionUsage(path.stem)
    seen: set[str] = set()
    tool_names: dict[str, str] = {}
    for line in path.read_text().splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = record.get("message") or {}
        content = message.get("content") if isinstance(message.get("content"), list) else []
        if record.get("type") == "assistant":
            u.started = u.started or record.get("timestamp", "")
            u.ended = record.get("timestamp", u.ended)
            for c in content:
                if isinstance(c, dict) and c.get("type") == "tool_use":
                    tool_names[c["id"]] = c["name"]
                    u.tool_calls[c["name"]] += 1
            if message.get("id") in seen:
                continue
            seen.add(message.get("id"))
            usage = message.get("usage") or {}
            u.model_calls += 1
            u.models[message.get("model")] += 1
            u.input_tokens += usage.get("input_tokens") or 0
            u.cache_write_tokens += usage.get("cache_creation_input_tokens") or 0
            u.cache_read_tokens += usage.get("cache_read_input_tokens") or 0
            u.output_tokens += usage.get("output_tokens") or 0
            context = sum(
                usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
            )
            u.first_context = u.first_context or context
            u.peak_context = max(u.peak_context, context)
        elif record.get("type") == "user":
            for c in content:
                if isinstance(c, dict) and c.get("type") == "tool_result":
                    name = tool_names.get(c.get("tool_use_id"), "?")
                    u.tool_result_chars[name] += _result_chars(c.get("content"))
    return u


def format_usage(u: SessionUsage, kind: str = "session", tools: int = 8) -> str:
    models = ", ".join(f"{m} x{n}" for m, n in u.models.most_common())
    lines = [
        f"{kind} {u.name} ({u.started[:16]} to {u.ended[:16]}): {u.model_calls} model calls ({models})",
        f"  input: uncached {u.input_tokens:,}, cache write {u.cache_write_tokens:,},"
        f" cache read {u.cache_read_tokens:,}; output {u.output_tokens:,}",
        f"  context per call: first {u.first_context:,}, peak {u.peak_context:,}",
    ]
    if u.tool_result_chars:
        lines.append("  largest tool output (characters):")
        for name, chars in u.tool_result_chars.most_common(tools):
            lines.append(f"    {name:48s} {u.tool_calls[name]:3d} calls {chars:>9,}")
    return "\n".join(lines)


def report_tokens(run_dir: Path, projects: Path) -> int:
    d = transcript_dir(run_dir, projects)
    sessions = sorted(d.glob("*.jsonl")) if d.is_dir() else []
    if not sessions:
        print(f"no Claude Code transcripts in {d}", file=sys.stderr)
        return 1
    for s in sessions:
        print(format_usage(session_usage(s)))
        for a in sorted((d / s.stem / "subagents").glob("*.jsonl")):
            print(format_usage(session_usage(a), kind="  subagent", tools=4))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("create", help="create a run copy and its darnit session")
    c.add_argument("--org", required=True, help="test organization for the copy")
    c.add_argument("--project", default="wtf-frontend", help="reference in scripts/comply_replay.toml")
    c.add_argument("--maintainer", action="append", required=True, help="@login; repeat for more")
    c.add_argument("--security-contact", required=True, help="a contact that reaches you")
    c.add_argument("--root", type=Path, default=Path.home() / ".local" / "share" / "darnit-l3")
    c.add_argument("--dry-run", action="store_true", help="print the actions; touch nothing")
    t = sub.add_parser("tokens", help="report the token use of a run's Claude Code sessions")
    t.add_argument("run_dir", type=Path, help="the run directory create printed")
    t.add_argument(
        "--projects",
        type=Path,
        default=Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "projects",
        help="Claude Code's projects directory",
    )
    args = parser.parse_args(argv)
    if args.command == "tokens":
        return report_tokens(args.run_dir.resolve(), args.projects)
    create_run(
        args.org,
        args.project,
        args.maintainer,
        args.security_contact,
        args.root,
        dry_run=args.dry_run,
        now=datetime.now(),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
