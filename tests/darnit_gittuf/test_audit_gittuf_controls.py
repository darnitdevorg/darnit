"""gittuf controls through the canonical audit pipeline, with real git."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_git(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's git configuration out of these repositories."""
    global_config = tmp_path_factory.mktemp("home") / "gitconfig"
    global_config.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{name}_NAME", "Test")
        monkeypatch.setenv(f"{name}_EMAIL", "test@example.com")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "initial")
    return repo


def _audit(path: Path, control_id: str) -> dict:
    from darnit_gittuf.implementation import GittufImplementation

    from darnit.config import load_controls_from_framework
    from darnit.config.merger import load_framework_config
    from darnit.tools.audit import run_sieve_audit

    config = load_framework_config(GittufImplementation().get_framework_config_path())
    controls = [c for c in load_controls_from_framework(config) if c.control_id == control_id]
    results, _ = run_sieve_audit(
        "testorg",
        "testrepo",
        str(path),
        "main",
        controls=controls,
        evaluate_claims=False,
        stop_on_llm=False,
        framework_name="gittuf",
        write_cache=False,
    )
    (result,) = results
    return result


class TestGittufInitialized:
    """GT-01.01: is refs/gittuf/policy present?"""

    def test_missing_policy_ref_fails(self, tmp_path: Path) -> None:
        result = _audit(_repo(tmp_path), "GT-01.01")

        assert result["status"] == "FAIL"

    def test_policy_ref_passes(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        _git(repo, "update-ref", "refs/gittuf/policy", "HEAD")

        result = _audit(repo, "GT-01.01")

        assert result["status"] == "PASS"

    def test_not_a_repository_is_not_a_fail(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        plain = tmp_path / "plain"
        plain.mkdir()

        result = _audit(plain, "GT-01.01")

        assert result["status"] not in ("PASS", "FAIL")

    def test_unfetched_remote_metadata_warns_with_fetch_hint(self, tmp_path: Path) -> None:
        # A plain clone does not fetch refs/gittuf/* (#1316).
        remote = _repo(tmp_path)
        _git(remote, "update-ref", "refs/gittuf/policy", "HEAD")
        clone = tmp_path / "clone"
        _git(tmp_path, "clone", "-q", str(remote), str(clone))

        result = _audit(clone, "GT-01.01")

        assert result["status"] == "WARN"
        assert "refs/gittuf/policy" in result["details"]
        assert FETCH in result["details"]

        _git(clone, "fetch", "-q", "origin", "refs/gittuf/*:refs/gittuf/*")

        assert _audit(clone, "GT-01.01")["status"] == "PASS"

    def test_remote_without_metadata_fails(self, tmp_path: Path) -> None:
        clone = tmp_path / "clone"
        _git(tmp_path, "clone", "-q", str(_repo(tmp_path)), str(clone))

        assert _audit(clone, "GT-01.01")["status"] == "FAIL"

    def test_unreachable_origin_is_an_error(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        _git(repo, "remote", "add", "origin", str(tmp_path / "does-not-exist"))

        result = _audit(repo, "GT-01.01")

        assert result["status"] == "ERROR"
        assert result["error"]["class"] == "network"

    def test_credentials_in_origin_url_are_not_reported(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        _git(repo, "remote", "add", "origin", "https://user:secret-token@example.invalid/project.git")

        result = _audit(repo, "GT-01.01")

        assert result["status"] == "ERROR"
        assert "secret-token" not in json.dumps(result)

    def test_planted_ssh_command_is_not_run(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        marker = tmp_path / "marker"
        _git(repo, "remote", "add", "origin", "ssh://example.invalid/project.git")
        _git(repo, "config", "core.sshCommand", f"touch '{marker}'; false")
        _assert_planted_program_runs_in_repository(repo, marker)

        result = _audit(repo, "GT-01.01")

        assert not marker.exists()
        assert result["status"] == "ERROR"

    def test_ext_url_is_not_run(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        marker = tmp_path / "marker"
        # Even with ext:: allowed in the auditor's own configuration.
        _git(repo, "config", "--global", "protocol.ext.allow", "always")
        _git(repo, "remote", "add", "origin", f"ext::sh -c touch% {marker}")
        _assert_planted_program_runs_in_repository(repo, marker)

        result = _audit(repo, "GT-01.01")

        assert not marker.exists()
        assert result["status"] == "ERROR"


FETCH = "git fetch origin 'refs/gittuf/*:refs/gittuf/*'"


def _assert_planted_program_runs_in_repository(repo: Path, marker: Path) -> None:
    """Show the planted program is live: a plain ls-remote inside the repository runs it."""
    subprocess.run(
        ["git", "ls-remote", "origin"],
        cwd=repo,
        capture_output=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        timeout=30,
    )
    assert marker.exists()
    marker.unlink()


class TestGittufPolicyValid:
    """GT-01.02: gittuf verify-ref HEAD."""

    def test_missing_gittuf_is_a_missing_tool_error(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        repo = _repo(tmp_path)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        os.symlink(shutil.which("git"), bin_dir / "git")
        monkeypatch.setenv("PATH", str(bin_dir))

        result = _audit(repo, "GT-01.02")

        assert result["status"] == "ERROR"
        assert result["error"]["class"] == "missing_tool"
