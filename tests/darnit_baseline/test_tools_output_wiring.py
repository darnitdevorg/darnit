"""Regression tests for audit_openssf_baseline output/attestation wiring.

These guard two previously-silent failures:
- output_format="sarif" was advertised but fell through to markdown
- the generate_attestation tool imported a function that does not exist
"""

import json
import subprocess
from pathlib import Path

import pytest

FAKE_RESULTS = [
    {"id": "OSPS-LE-02.01", "status": "FAIL", "level": 1, "details": "no license"},
    {"id": "OSPS-AC-01.01", "status": "PASS", "level": 1, "details": "MFA enforced"},
]
FAKE_SUMMARY = {"PASS": 1, "FAIL": 1, "WARN": 0, "N/A": 0, "ERROR": 0, "total": 2}


@pytest.fixture
def fake_audit(monkeypatch):
    import darnit.tools.audit as audit_mod

    def _fake_run_sieve_audit(*args, **kwargs):
        return FAKE_RESULTS, FAKE_SUMMARY

    monkeypatch.setattr(audit_mod, "run_sieve_audit", _fake_run_sieve_audit)


def _init_git_repo(path: Path) -> None:
    subprocess.run(["git", "init", "--quiet"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True)
    (path / "SECURITY.md").write_text("committed policy\n", encoding="utf-8")
    subprocess.run(["git", "add", "SECURITY.md"], cwd=path, check=True)
    subprocess.run(["git", "commit", "--quiet", "-m", "initial"], cwd=path, check=True)


class TestSarifOutputFormat:
    def test_sarif_format_returns_sarif_document(self, fake_audit, tmp_path):
        from darnit_baseline.tools import audit_openssf_baseline

        output = audit_openssf_baseline(
            owner="acme",
            repo="widget",
            local_path=str(tmp_path),
            level=1,
            output_format="sarif",
        )

        doc = json.loads(output)
        assert doc["version"] == "2.1.0"
        assert "sarif" in doc["$schema"]
        run = doc["runs"][0]
        rule_ids = {r["id"] for r in run["tool"]["driver"]["rules"]}
        assert "OSPS-LE-02.01" in rule_ids
        assert run["properties"]["owner"] == "acme"
        # PASS results are excluded by default; the FAIL must be present
        result_rules = {r["ruleId"] for r in run["results"]}
        assert result_rules == {"OSPS-LE-02.01"}

    def test_sarif_format_is_not_markdown(self, fake_audit, tmp_path):
        from darnit_baseline.tools import audit_openssf_baseline

        output = audit_openssf_baseline(
            owner="acme",
            repo="widget",
            local_path=str(tmp_path),
            level=1,
            output_format="sarif",
        )
        assert not output.startswith("#")


class TestAttestWiring:
    def test_attest_appends_section_to_markdown(self, fake_audit, tmp_path, monkeypatch):
        import darnit_baseline.attestation as attestation_pkg
        from darnit_baseline.tools import audit_openssf_baseline

        _init_git_repo(tmp_path)
        captured = {}

        def _fake_generate(audit_result, sign=True, staging=False, **kwargs):
            captured["audit_result"] = audit_result
            captured["sign"] = sign
            return "✅ Attestation saved to: /tmp/fake.intoto.json\n\n{}"

        monkeypatch.setattr(attestation_pkg, "generate_attestation_from_results", _fake_generate)

        output = audit_openssf_baseline(
            owner="acme",
            repo="widget",
            local_path=str(tmp_path),
            level=1,
            attest=True,
            sign_attestation=False,
        )

        assert "## Attestation" in output
        assert "✅ Attestation saved to:" in output
        assert captured["sign"] is False
        assert captured["audit_result"].owner == "acme"
        assert captured["audit_result"].all_results == FAKE_RESULTS

    def test_attestation_refuses_a_dirty_worktree_before_audit(self, tmp_path, monkeypatch):
        import darnit.tools.audit as audit_mod
        from darnit_baseline.tools import generate_attestation

        _init_git_repo(tmp_path)
        (tmp_path / "SECURITY.md").write_text("uncommitted policy\n", encoding="utf-8")
        monkeypatch.setattr("darnit_baseline.tools.distrust_repository", lambda _path: None)

        def unexpected_audit(*_args, **_kwargs):
            raise AssertionError("attestation must not audit a dirty working tree")

        monkeypatch.setattr(audit_mod, "run_sieve_audit", unexpected_audit)
        output = generate_attestation(
            owner="acme",
            repo="widget",
            local_path=str(tmp_path),
            level=1,
            sign=False,
        )

        assert "uncommitted changes" in output.lower()

    def test_audit_runs_but_skips_attestation_for_a_dirty_worktree(self, fake_audit, tmp_path, monkeypatch):
        import darnit_baseline.attestation as attestation_pkg
        from darnit_baseline.tools import audit_openssf_baseline

        _init_git_repo(tmp_path)
        (tmp_path / "SECURITY.md").write_text("uncommitted policy\n", encoding="utf-8")
        monkeypatch.setattr(
            attestation_pkg,
            "generate_attestation_from_results",
            lambda *_args, **_kwargs: pytest.fail("must not generate an attestation"),
        )

        output = audit_openssf_baseline(
            owner="acme",
            repo="widget",
            local_path=str(tmp_path),
            level=1,
            attest=True,
            sign_attestation=False,
        )

        assert "OpenSSF Baseline Audit Report" in output
        assert "uncommitted changes" in output.lower()

    def test_attest_skipped_without_owner_repo(self, fake_audit, tmp_path):
        from darnit_baseline.tools import audit_openssf_baseline

        output = audit_openssf_baseline(
            local_path=str(tmp_path),
            level=1,
            attest=True,
        )
        assert "Attestation skipped" in output

    def test_no_attest_section_by_default(self, fake_audit, tmp_path):
        from darnit_baseline.tools import audit_openssf_baseline

        output = audit_openssf_baseline(
            owner="acme",
            repo="widget",
            local_path=str(tmp_path),
            level=1,
        )
        assert "## Attestation" not in output


class TestGenerateAttestationToolImports:
    def test_generate_attestation_from_results_importable(self):
        # The tool previously imported `generate_attestation`, which does
        # not exist in the attestation package and raised ImportError at
        # call time.
        from darnit_baseline.attestation import (
            generate_attestation_from_results,  # noqa: F401
        )

    def test_tool_uses_existing_attestation_api(self, fake_audit, tmp_path, monkeypatch):
        import darnit_baseline.attestation as attestation_pkg
        from darnit_baseline.tools import generate_attestation

        _init_git_repo(tmp_path)

        def _fake_generate(audit_result, **kwargs):
            return "✅ Attestation saved to: /tmp/fake.intoto.json"

        monkeypatch.setattr(attestation_pkg, "generate_attestation_from_results", _fake_generate)

        output = generate_attestation(
            owner="acme",
            repo="widget",
            local_path=str(tmp_path),
            level=1,
            sign=False,
        )
        assert output.startswith("✅")
