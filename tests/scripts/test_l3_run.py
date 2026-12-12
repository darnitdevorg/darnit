"""scripts/l3_run.py: the run-directory helpers and the create plan, without network."""

from __future__ import annotations

import tomllib
from datetime import datetime
from pathlib import Path

import pytest

from scripts.l3_run import (
    DISALLOWED_TOOLS,
    Reference,
    copy_answers,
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
    s = start_script(tmp_path)
    assert f'cd "{tmp_path}/repo"' in s
    assert "env -u GH_TOKEN -u GITHUB_TOKEN claude" in s
    assert "--strict-mcp-config" in s and "--setting-sources project" in s
    assert DISALLOWED_TOOLS == ("mcp__darnit__create_test_repository",)
    assert "create_remediation_pr" not in s and "enable_branch_protection" not in s


def test_rendered_files_contain_no_token(tmp_path: Path):
    text = launcher_script(Path("/x/.venv/bin/darnit"), Path("/Users/me")) + start_script(tmp_path)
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
