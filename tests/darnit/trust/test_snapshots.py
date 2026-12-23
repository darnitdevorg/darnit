"""Operator-side audit snapshots and change reporting (#915)."""

from __future__ import annotations

import asyncio
import stat
import subprocess
from pathlib import Path

import pytest

from darnit.cli import main as cli_main
from darnit.trust import snapshots
from darnit.trust.snapshots import (
    compute_audit_delta,
    format_audit_delta_markdown,
    format_audit_delta_text,
    load_snapshot,
    save_snapshot,
    snapshot_repository_key,
)


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data" / "darnit"
    monkeypatch.setattr(snapshots, "user_data_root", lambda: root)
    return root


def _sample_results() -> list[dict]:
    return [
        {"id": "CTRL-1", "status": "FAIL", "level": 1, "evidence": {"found": []}},
        {"id": "CTRL-2", "status": "ERROR", "level": 1, "error_class": "auth"},
        {
            "id": "CTRL-3",
            "status": "PENDING",
            "level": 1,
            "pending": {"kind": "confirmation"},
            "candidate": {"evidence_digest": "sha256:aaa", "verdict": "pass"},
        },
        {"id": "CTRL-4", "status": "PASS", "level": 1, "evidence": {"ok": True}},
        {"id": "CTRL-5", "status": "ERROR", "level": 2, "error_class": "timeout"},
    ]


@pytest.mark.unit
class TestAuditSnapshots:
    def test_stored_under_data_root_not_checkout(self, data_root: Path, tmp_path: Path) -> None:
        checkout = tmp_path / "checkout"
        checkout.mkdir()

        save_snapshot("github.com/org/repo", "openssf-baseline", _sample_results(), checkout=checkout)

        path = data_root / "trust" / "audit_snapshots.json"
        assert path.is_file()
        assert not (checkout / ".darnit").exists()
        loaded = load_snapshot("github.com/org/repo", "openssf-baseline", checkout=checkout)
        assert loaded is not None
        assert loaded["CTRL-1"].status == "FAIL"
        assert loaded["CTRL-2"].error_class == "auth"
        assert loaded["CTRL-3"].evidence_digest == "sha256:aaa"

    @pytest.mark.skipif(not hasattr(stat, "S_IMODE"), reason="POSIX permissions")
    def test_store_permissions_are_private(self, data_root: Path) -> None:
        save_snapshot("github.com/org/repo", "openssf-baseline", _sample_results())

        assert stat.S_IMODE((data_root / "trust").stat().st_mode) == 0o700
        assert stat.S_IMODE((data_root / "trust" / "audit_snapshots.json").stat().st_mode) == 0o600

    def test_never_written_to_or_read_from_checkout(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        checkout = tmp_path / "checkout"
        checkout.mkdir()
        monkeypatch.setattr(snapshots, "user_data_root", lambda: checkout / ".darnit")

        with pytest.raises(ValueError, match="inside the audited repository"):
            save_snapshot("github.com/org/repo", "openssf-baseline", _sample_results(), checkout=checkout)
        assert not (checkout / ".darnit").exists()
        assert load_snapshot("github.com/org/repo", "openssf-baseline", checkout=checkout) is None

    def test_unreadable_and_bom_store_handling(self, data_root: Path) -> None:
        path = data_root / "trust" / "audit_snapshots.json"
        path.parent.mkdir(parents=True)
        path.write_text("{bad json", encoding="utf-8")
        assert load_snapshot("github.com/org/repo", "openssf-baseline") is None

        save_snapshot("github.com/org/repo", "openssf-baseline", _sample_results())
        raw = path.read_text(encoding="utf-8")
        path.write_bytes(("\ufeff" + raw).encode("utf-8"))
        assert load_snapshot("github.com/org/repo", "openssf-baseline") is not None

    def test_delta_detects_status_and_digest_changes_and_classifies_blockers(self, data_root: Path) -> None:
        previous = save_snapshot("github.com/org/repo", "openssf-baseline", _sample_results())

        updated = [
            {"id": "CTRL-1", "status": "PASS", "level": 1, "evidence": {"found": ["README.md"]}},
            {"id": "CTRL-2", "status": "ERROR", "level": 1, "error": {"class": "auth", "cause": "401"}},
            {
                "id": "CTRL-3",
                "status": "PENDING",
                "level": 1,
                "pending": {"kind": "confirmation"},
                "candidate": {"evidence_digest": "sha256:bbb", "verdict": "pass"},
            },
            {"id": "CTRL-4", "status": "PASS", "level": 1, "evidence": {"ok": True}},
            {"id": "CTRL-6", "status": "FAIL", "level": 1},
        ]
        delta = compute_audit_delta(previous, updated)

        changed_ids = [c.control_id for c in delta.changed]
        assert changed_ids == ["CTRL-1", "CTRL-3", "CTRL-6"]
        assert delta.failures == ("CTRL-6",)
        assert delta.auth_errors == ("CTRL-2",)
        assert delta.awaiting_confirmation == ("CTRL-3",)

        rendered_text = format_audit_delta_text(delta)
        assert "CTRL-1: FAIL -> PASS" in rendered_text
        assert "CTRL-3: PENDING (evidence changed)" in rendered_text
        assert "CTRL-6: new (FAIL)" in rendered_text
        assert "Failures (1): CTRL-6" in rendered_text
        assert "Auth errors (1): CTRL-2" in rendered_text
        assert "Candidates awaiting confirmation (1): CTRL-3" in rendered_text

        rendered_md = "\n".join(format_audit_delta_markdown(delta))
        assert "## Changes Since Last Audit" in rendered_md
        assert "**CTRL-1**: FAIL -> PASS" in rendered_md
        assert "**Auth errors (1):** `CTRL-2`" in rendered_md

    def test_filtered_save_preserves_unseen_controls(self, data_root: Path) -> None:
        save_snapshot("github.com/org/repo", "openssf-baseline", _sample_results())
        filtered_results = [{"id": "CTRL-1", "status": "PASS", "level": 1}]
        save_snapshot("github.com/org/repo", "openssf-baseline", filtered_results, filtered=True)

        loaded = load_snapshot("github.com/org/repo", "openssf-baseline")
        assert loaded is not None
        assert set(loaded) == {"CTRL-1", "CTRL-2", "CTRL-3", "CTRL-4", "CTRL-5"}
        assert loaded["CTRL-1"].status == "PASS"

    def test_repository_key_prefers_target_then_remote_then_checkout(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)

        assert snapshot_repository_key(repo) == f"checkout:{repo.resolve()}"

        subprocess.run(
            ["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/Org/Repo.git"], check=True
        )
        assert snapshot_repository_key(repo) == "github.com/org/repo"
        assert snapshot_repository_key(repo, target="https://gitlab.com/Team/App.git") == "gitlab.com/team/app"


@pytest.mark.unit
def test_cli_audit_e2e_shows_changes_only_after_first_audit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/example/hello.git"], check=True
    )

    code1 = cli_main(["audit", "-f", "hello", "--no-fail", str(repo)])
    assert code1 == 0
    out1 = capsys.readouterr().out
    assert "Changes Since Last Audit" not in out1
    assert not (repo / ".darnit").exists()

    code2 = cli_main(["audit", "-f", "hello", "--no-fail", str(repo)])
    assert code2 == 0
    out2 = capsys.readouterr().out
    assert "--- Changes Since Last Audit ---" in out2
    assert "No control status or evidence changes." in out2
    assert "Failures (1): HELLO-01.01" in out2

    (repo / "README.md").write_text("# Hello\n", encoding="utf-8")
    code3 = cli_main(["audit", "-f", "hello", "--no-fail", str(repo)])
    assert code3 == 0
    out3 = capsys.readouterr().out
    assert "HELLO-01.01: FAIL -> WARN" in out3
    assert "Failures (0): none" in out3


@pytest.mark.unit
def test_builtin_audit_markdown_appends_delta_on_subsequent_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from darnit.server.tools.builtin_audit import builtin_audit

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/example/hello.git"], check=True
    )

    first = asyncio.run(builtin_audit(local_path=str(repo), _framework_name="hello"))
    assert "## Changes Since Last Audit" not in first

    (repo / "README.md").write_text("# Hello\n", encoding="utf-8")
    second = asyncio.run(builtin_audit(local_path=str(repo), _framework_name="hello"))
    capsys.readouterr()
    assert "## Changes Since Last Audit" in second
    assert "**HELLO-01.01**: FAIL -> WARN" in second
    assert "**Failures (0):** none" in second


@pytest.mark.unit
def test_openssf_baseline_audit_reports_delta_and_auth_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from darnit_baseline.tools import audit_openssf_baseline

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/example/baseline.git"], check=True
    )

    first = cli_main(
        ["audit", "-f", "openssf-baseline", "--include", "OSPS-LE-02.01,OSPS-VM-02.01", "--no-fail", str(repo)]
    )
    assert first == 0
    assert "Changes Since Last Audit" not in capsys.readouterr().out

    (repo / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    (repo / "SECURITY.md").write_text(
        "# Security\n\nReport vulnerabilities to security@example.com; response within 3 business days.\n",
        encoding="utf-8",
    )
    second = cli_main(
        ["audit", "-f", "openssf-baseline", "--include", "OSPS-LE-02.01,OSPS-VM-02.01", "--no-fail", str(repo)]
    )
    assert second == 0
    out2 = capsys.readouterr().out
    assert "OSPS-LE-02.01: ERROR [unavailable] (evidence changed)" in out2
    assert "OSPS-VM-02.01: FAIL -> PENDING" in out2

    md1 = audit_openssf_baseline(local_path=str(repo), owner="example", repo="baseline", tags=["license"])
    assert "## Changes Since Last Audit" in md1

    md2 = audit_openssf_baseline(local_path=str(repo), owner="example", repo="baseline", tags=["license"])
    capsys.readouterr()
    assert "## Changes Since Last Audit" in md2
    assert "No control status or evidence changes." in md2
