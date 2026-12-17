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
    gitconfig_text,
    launcher_script,
    load_reference,
    mcp_config,
    operator_config_toml,
    plan_actions,
    run_repo_name,
    start_script,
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
