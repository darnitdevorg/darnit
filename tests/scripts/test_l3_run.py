"""scripts/l3_run.py: the run-directory helpers and the create plan, without network."""

from __future__ import annotations

import json
import subprocess
import tomllib
from datetime import datetime
from pathlib import Path

import pytest

from scripts.l3_run import (
    DISALLOWED_TOOLS,
    Reference,
    copy_answers,
    create_run,
    format_usage,
    gitconfig_text,
    launcher_script,
    load_reference,
    main,
    mcp_config,
    operator_config_toml,
    plan_actions,
    run_repo_name,
    session_usage,
    start_script,
    transcript_dir,
)


def test_load_reference_wtf_frontend():
    ref = load_reference("wtf-frontend")
    assert ref.commit == "939e838"
    assert ref.owner == "whiskeytastingfoundation"
    assert ref.framework == "openssf-baseline"
    assert ref.answers["governance_model"] == "bdfl"


def test_load_reference_unknown():
    with pytest.raises(KeyError, match="nope"):
        load_reference("nope")


def test_run_repo_name():
    assert run_repo_name("wtf-frontend", datetime(2026, 12, 12, 15, 30, 5)) == "wtf-frontend-l3-20261212-153005"


def test_copy_answers_replaces_only_copy_specific_keys():
    base = {
        "maintainers": ["@a"],
        "security_contact": "x@example.com",
        "required_status_checks": ["DCO"],
        "governance_model": "bdfl",
    }
    out = copy_answers(base, maintainers=["@me", "@other"], security_contact="me@real.dev", required_status_checks=[])
    assert out == {
        "maintainers": ["@me", "@other"],
        "security_contact": "me@real.dev",
        "required_status_checks": [],
        "governance_model": "bdfl",
    }
    assert base["maintainers"] == ["@a"]  # input not mutated


def test_operator_config_trusts_only_the_copy():
    cfg = tomllib.loads(operator_config_toml("github.com/l3org/wtf-frontend-l3-20261212-153005"))
    assert cfg["schema_version"] == 1
    assert cfg["trust"]["repos"] == ["github.com/l3org/wtf-frontend-l3-20261212-153005"]
    assert cfg["remediation"] == {"platform": "prompt", "high_impact": "prompt"}


def test_mcp_config_isolates_home(tmp_path: Path):
    server = mcp_config(tmp_path)["mcpServers"]["darnit"]
    home = str(tmp_path / "darnit-home")
    assert server["command"] == str(tmp_path / "darnit-gh.sh")
    assert server["args"] == ["serve", "--framework", "openssf-baseline"]
    assert server["env"] == {
        "HOME": home,
        "XDG_CONFIG_HOME": f"{home}/.config",
        "XDG_DATA_HOME": f"{home}/.local/share",
        "XDG_CACHE_HOME": f"{home}/.cache",
        "GH_CONFIG_DIR": f"{home}/gh",
    }


def test_start_script_runs_in_repo_and_disallows_only_test_repo_tool(tmp_path: Path):
    s = start_script(tmp_path, "l3org/wtf-frontend-l3-20261212-153005")
    assert f'cd "{tmp_path}/repo"' in s
    assert "env -u GH_TOKEN -u GITHUB_TOKEN claude" in s
    assert "--strict-mcp-config" in s and "--setting-sources project" in s
    assert DISALLOWED_TOOLS == ("mcp__darnit__create_test_repository",)
    assert "create_remediation_pr" not in s and "enable_branch_protection" not in s


def test_rendered_files_contain_no_token(tmp_path: Path):
    text = launcher_script(Path("/x/.venv/bin/darnit"), Path("/Users/me")) + start_script(tmp_path, "o/r")
    assert "gh auth token" in text
    for prefix in ("ghp_", "gho_", "github_pat_", "GH_TOKEN=gh"):
        assert prefix not in text


REF = Reference(
    name="wtf-frontend",
    url="https://github.com/whiskeytastingfoundation/wtf-frontend.git",
    commit="939e838",
    owner="whiskeytastingfoundation",
    framework="openssf-baseline",
    answers={},
)


def test_plan_actions_push_only_to_copy(tmp_path: Path):
    acts = plan_actions("l3org", "wtf-frontend-l3-20261212-153005", REF, tmp_path)
    copy_url = "https://github.com/l3org/wtf-frontend-l3-20261212-153005.git"
    assert acts[0] == [
        "gh",
        "repo",
        "create",
        "l3org/wtf-frontend-l3-20261212-153005",
        "--public",
        "--description",
        "darnit zero-to-L3 run copy of wtf-frontend at 939e838",
    ]
    pushes = [a for a in acts if a[:2] == ["git", "push"] or (len(a) > 3 and a[3] == "push")]
    assert pushes and all(copy_url in a for a in pushes)
    assert not any("whiskeytastingfoundation/wtf-frontend.git" in " ".join(a) and "push" in a for a in acts)
    assert acts[-1] == ["git", "clone", "--quiet", copy_url, str(tmp_path / "repo")]


def test_plan_actions_refuses_source_org(tmp_path: Path):
    with pytest.raises(ValueError, match="source"):
        plan_actions("WhiskeyTastingFoundation", "x", REF, tmp_path)


def test_start_script_names_the_copy(tmp_path: Path):
    s = start_script(tmp_path, "l3org/wtf-frontend-l3-20261212-153005")
    assert "When darnit asks which repository, answer: l3org/wtf-frontend-l3-20261212-153005" in s


def test_start_script_prints_the_answers_before_launch(tmp_path: Path):
    answers = {
        "maintainers": ["@pat", "@sam"],
        "security_contact": "security@example.com",
        "is_library": False,
        "required_status_checks": [],
    }
    s = start_script(tmp_path, "o/r", answers)
    printed = s[: s.index("exec env")]
    assert "cat <<'ANSWERS'\n" in printed
    for line in (
        "  maintainers: @pat, @sam\n",
        "  security_contact: security@example.com\n",
        "  is_library: false\n",
        "  required_status_checks: (none)\n",
    ):
        assert line in printed


def test_start_script_without_answers_prints_none(tmp_path: Path):
    assert "ANSWERS" not in start_script(tmp_path, "o/r")


def test_launcher_disables_git_prompt():
    assert "export GIT_TERMINAL_PROMPT=0\n" in launcher_script(Path("/x/darnit"), Path("/Users/me"))


def test_gitconfig_uses_gh_credential_and_identity():
    text = gitconfig_text("Pat Example", "pat@example.org", "/opt/homebrew/bin/gh")
    assert (
        '[credential "https://github.com"]\n\thelper =\n\thelper = !/opt/homebrew/bin/gh auth git-credential\n' in text
    )
    assert "[user]\n\tname = Pat Example\n\temail = pat@example.org\n" in text


COPY = "https://github.com/l3org/wtf-frontend-l3-20261212-153005.git"
NOW = datetime(2026, 12, 12, 15, 30, 5)


def fake_run(origin: str = COPY, repo_exists: bool = False, calls: list | None = None):
    def run(argv, *args, **kwargs):
        if calls is not None:
            calls.append(argv)
        out, rc = "", 0
        if argv[:3] == ["gh", "repo", "view"]:
            rc = 0 if repo_exists else 1
        elif argv[:2] == ["git", "clone"]:
            Path(argv[-1]).mkdir(parents=True)
        elif argv[-3:] == ["remote", "get-url", "origin"]:
            out = origin + "\n"
        elif argv[-2:] == ["rev-parse", "HEAD"]:
            out = "0123456789abcdef0123456789abcdef01234567\n"
        elif argv[:4] == ["git", "config", "--global", "user.name"]:
            out = "Pat Example\n"
        elif argv[:4] == ["git", "config", "--global", "user.email"]:
            out = "pat@example.org\n"
        return subprocess.CompletedProcess(argv, rc, stdout=out, stderr="")

    return run


def _create(tmp_path: Path):
    return create_run("l3org", "wtf-frontend", ["@pat"], "pat@example.org", tmp_path, dry_run=False, now=NOW)


def test_create_run_writes_session_files(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("scripts.l3_run.subprocess.run", fake_run())
    run_dir = _create(tmp_path)
    home = run_dir / "darnit-home"
    assert run_dir == tmp_path / "wtf-frontend-l3-20261212-153005"
    assert not (run_dir / "source").exists()
    assert home.stat().st_mode & 0o777 == 0o700
    assert (home / ".config/darnit/config.toml").stat().st_mode & 0o777 == 0o600
    assert (run_dir / "darnit-gh.sh").stat().st_mode & 0o777 == 0o700
    assert (run_dir / "start.sh").stat().st_mode & 0o777 == 0o755
    assert "gh auth git-credential" in (home / ".gitconfig").read_text()
    answers = json.loads((run_dir / "answers.json").read_text())
    assert answers["maintainers"] == ["@pat"] and answers["required_status_checks"] == []
    assert "  security_contact: pat@example.org\n" in (run_dir / "start.sh").read_text()
    run = json.loads((run_dir / "run.json").read_text())
    assert run["org"] == "l3org" and run["repo"] == "wtf-frontend-l3-20261212-153005"
    assert run["commit"] == "939e838" and run["darnit_commit"].startswith("0123456789ab")
    assert (run_dir / "plugin/skills/darnit-comply/SKILL.md").exists()
    for f in run_dir.rglob("*"):
        if f.is_file() and "plugin" not in f.parts:
            text = f.read_text()
            assert not any(t in text for t in ("ghp_", "gho_", "github_pat_")), f


def test_create_run_stops_on_wrong_origin(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "scripts.l3_run.subprocess.run", fake_run(origin="https://github.com/whiskeytastingfoundation/wtf-frontend.git")
    )
    with pytest.raises(SystemExit, match="expected"):
        _create(tmp_path)


def test_create_run_refuses_existing_repo(tmp_path: Path, monkeypatch):
    calls: list = []
    monkeypatch.setattr("scripts.l3_run.subprocess.run", fake_run(repo_exists=True, calls=calls))
    with pytest.raises(SystemExit, match="already exists"):
        _create(tmp_path)
    assert all(c[:3] == ["gh", "repo", "view"] for c in calls)


def test_create_run_refuses_existing_run_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("scripts.l3_run.subprocess.run", fake_run())
    (tmp_path / "wtf-frontend-l3-20261212-153005").mkdir()
    with pytest.raises(SystemExit, match="already exists"):
        _create(tmp_path)


def _assistant(msg_id: str, usage: dict, content: list, ts: str = "2026-12-16T21:41:00Z") -> str:
    message = {"id": msg_id, "model": "claude-opus-5-5", "usage": usage, "content": content}
    return json.dumps({"type": "assistant", "timestamp": ts, "message": message})


def _tool_result(tool_use_id: str, content) -> str:
    message = {"content": [{"type": "tool_result", "tool_use_id": tool_use_id, "content": content}]}
    return json.dumps({"type": "user", "message": message})


USAGE_1 = {"input_tokens": 5, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 0, "output_tokens": 50}
USAGE_2 = {"input_tokens": 1, "cache_creation_input_tokens": 200, "cache_read_input_tokens": 1005, "output_tokens": 70}


def test_transcript_dir_matches_claude_code_naming():
    run_dir = Path("/Users/me/.local/share/darnit-l3/wtf-frontend-l3-20261216-160615")
    got = transcript_dir(run_dir, Path("/p"))
    assert got == Path("/p/-Users-me--local-share-darnit-l3-wtf-frontend-l3-20261216-160615-repo")


def test_session_usage_counts_each_model_call_once(tmp_path: Path):
    f = tmp_path / "s.jsonl"
    tool_use = {"type": "tool_use", "id": "t1", "name": "mcp__darnit__audit_openssf_baseline", "input": {}}
    f.write_text(
        "\n".join(
            [
                json.dumps({"type": "summary"}),
                _assistant("m1", USAGE_1, [{"type": "text", "text": "hi"}]),
                _assistant("m1", USAGE_1, [tool_use]),
                _tool_result("t1", [{"type": "text", "text": "x" * 300}]),
                _assistant("m2", USAGE_2, [], ts="2026-12-16T22:00:00Z"),
                "not json",
            ]
        )
        + "\n"
    )
    u = session_usage(f)
    assert u.model_calls == 2
    assert (u.input_tokens, u.cache_write_tokens, u.cache_read_tokens, u.output_tokens) == (6, 1200, 1005, 120)
    assert (u.first_context, u.peak_context) == (1005, 1206)
    assert u.tool_calls == {"mcp__darnit__audit_openssf_baseline": 1}
    assert u.tool_result_chars == {"mcp__darnit__audit_openssf_baseline": 300}
    assert (u.started, u.ended) == ("2026-12-16T21:41:00Z", "2026-12-16T22:00:00Z")
    text = format_usage(u)
    assert "2 model calls" in text and "cache read 1,005" in text and "peak 1,206" in text


def test_tokens_command_reports_missing_transcripts(tmp_path: Path, capsys):
    assert main(["tokens", str(tmp_path / "run"), "--projects", str(tmp_path / "projects")]) == 1
    assert "no Claude Code transcripts" in capsys.readouterr().err


def test_tokens_command_includes_subagents(tmp_path: Path, capsys):
    run_dir = tmp_path / "run"
    d = transcript_dir(run_dir, tmp_path / "projects")
    (d / "s1" / "subagents").mkdir(parents=True)
    (d / "s1.jsonl").write_text(_assistant("m1", USAGE_1, []) + "\n")
    (d / "s1" / "subagents" / "a1.jsonl").write_text(_assistant("m9", USAGE_2, []) + "\n")
    assert main(["tokens", str(run_dir), "--projects", str(tmp_path / "projects")]) == 0
    out = capsys.readouterr().out
    assert "session s1" in out and "subagent a1" in out
