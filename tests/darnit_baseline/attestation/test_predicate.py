"""Tests for darnit_baseline.attestation.predicate module."""

from datetime import datetime

import pytest

from darnit.config.schema import ProjectConfig
from darnit_baseline.attestation.predicate import build_assessment_predicate


class TestBuildAssessmentPredicate:
    """Tests for build_assessment_predicate function."""

    @pytest.fixture
    def sample_results(self):
        """Create sample check results."""
        return [
            {"id": "OSPS-AC-01.01", "status": "PASS", "level": 1, "details": "OK"},
            {"id": "OSPS-AC-01.02", "status": "PASS", "level": 1, "details": "OK"},
            {"id": "OSPS-VM-02.01", "status": "FAIL", "level": 1, "details": "Missing SECURITY.md"},
            {"id": "OSPS-AC-02.01", "status": "PASS", "level": 2, "details": "OK"},
            {"id": "OSPS-AC-03.01", "status": "WARN", "level": 3, "details": "Warning"},
            {"id": "OSPS-QA-07.01", "status": "N/A", "level": 3, "details": "Not applicable"},
        ]

    @pytest.mark.unit
    def test_assessor_info(self, sample_results):
        """Test assessor information is derived from package metadata."""
        from importlib.metadata import metadata as get_package_metadata
        from importlib.metadata import version as get_package_version

        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=3,
            results=sample_results,
            project_config=None,
            adapters_used=["builtin"]
        )

        pkg_urls = dict(
            entry.split(",", 1)
            for entry in (get_package_metadata("darnit-baseline").get_all("Project-URL") or [])
            if "," in entry
        )
        expected_uri = pkg_urls["Homepage"].strip()

        assert predicate["assessor"]["name"] == "openssf-baseline"
        assert predicate["assessor"]["version"] == get_package_version("darnit-baseline")
        assert predicate["assessor"]["uri"] == expected_uri
        assert predicate["assessor"]["components"] == {
            "darnit-core": get_package_version("darnit-core"),
            "darnit-baseline": get_package_version("darnit-baseline"),
        }

    @pytest.mark.unit
    def test_baseline_info(self, sample_results):
        """Test baseline specification information."""
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=3,
            results=sample_results,
            project_config=None,
            adapters_used=["builtin"]
        )

        assert predicate["baseline"]["version"] == "2026.02.19"
        assert predicate["baseline"]["specification"] == "https://baseline.openssf.org/versions/2026-02-19"

    @pytest.mark.unit
    def test_repository_info(self, sample_results):
        """Test repository information is captured."""
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=3,
            results=sample_results,
            project_config=None,
            adapters_used=["builtin"]
        )

        assert predicate["repository"]["url"] == "https://github.com/testorg/testrepo"
        assert predicate["repository"]["commit"] == "abc123"
        assert predicate["repository"]["ref"] == "main"

    @pytest.mark.unit
    def test_repository_without_ref(self, sample_results):
        """Test repository info when ref is None."""
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref=None,
            level=3,
            results=sample_results,
            project_config=None,
            adapters_used=["builtin"]
        )

        assert "ref" not in predicate["repository"]

    @pytest.mark.unit
    def test_summary_counts(self, sample_results):
        """Test summary counts are correct."""
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=3,
            results=sample_results,
            project_config=None,
            adapters_used=["builtin"]
        )

        summary = predicate["summary"]
        assert summary["level_assessed"] == 3
        assert summary["total_controls"] == 6
        assert summary["passed"] == 3  # 3 PASS
        assert summary["failed"] == 1  # 1 FAIL
        assert summary["warnings"] == 1  # 1 WARN
        assert summary["not_applicable"] == 1  # 1 N/A

    @pytest.mark.unit
    def test_level_compliance(self, sample_results):
        """Test level compliance calculation."""
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=3,
            results=sample_results,
            project_config=None,
            adapters_used=["builtin"]
        )

        levels = predicate["levels"]
        # Level 1 has 1 fail, so not compliant
        assert levels["1"]["compliant"] is False
        assert levels["1"]["failed"] == 1

    @pytest.mark.unit
    def test_controls_list(self, sample_results):
        """Test controls are properly formatted."""
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=3,
            results=sample_results,
            project_config=None,
            adapters_used=["builtin"]
        )

        controls = predicate["controls"]
        assert len(controls) == 6

        # Check first control
        ctrl = controls[0]
        assert "id" in ctrl
        assert "level" in ctrl
        assert "category" in ctrl
        assert "status" in ctrl
        assert "message" in ctrl
        assert "source" in ctrl

    @pytest.mark.unit
    def test_control_category_extraction(self, sample_results):
        """Test control category is extracted from ID."""
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=3,
            results=sample_results,
            project_config=None,
            adapters_used=["builtin"]
        )

        controls = predicate["controls"]
        # OSPS-AC-01.01 should have category "AC"
        ac_control = next(c for c in controls if c["id"] == "OSPS-AC-01.01")
        assert ac_control["category"] == "AC"

        # OSPS-VM-02.01 should have category "VM"
        vm_control = next(c for c in controls if c["id"] == "OSPS-VM-02.01")
        assert vm_control["category"] == "VM"

    @pytest.mark.unit
    def test_timestamp_is_valid_iso(self, sample_results):
        """Test timestamp is valid ISO format."""
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=3,
            results=sample_results,
            project_config=None,
            adapters_used=["builtin"]
        )

        # Should not raise
        timestamp = datetime.fromisoformat(predicate["timestamp"].replace("Z", "+00:00"))
        assert timestamp is not None

    @pytest.mark.unit
    def test_project_type_from_config(self, sample_results):
        """Test project type comes from the schema's type field."""
        project_config = ProjectConfig(name="testrepo", type="specification")
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=3,
            results=sample_results,
            project_config=project_config,
            adapters_used=["builtin"]
        )

        assert predicate["configuration"]["project_type"] == project_config.type

    @pytest.mark.unit
    def test_configuration_without_project_config(self, sample_results):
        """Test project type still falls back to software without a config."""
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=3,
            results=sample_results,
            project_config=None,
            adapters_used=["builtin"]
        )

        config = predicate["configuration"]
        assert config["project_type"] == "software"
        assert config["adapters_used"] == ["builtin"]

    @pytest.mark.unit
    def test_control_with_evidence(self):
        """Test control with evidence is included."""
        results = [
            {
                "id": "OSPS-VM-02.01",
                "status": "PASS",
                "level": 1,
                "details": "Found",
                "evidence": {"file": "SECURITY.md"}
            }
        ]
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=1,
            results=results,
            project_config=None,
            adapters_used=["builtin"]
        )

        controls = predicate["controls"]
        assert len(controls) == 1
        assert controls[0]["evidence"] == {"file": "SECURITY.md"}

    @pytest.mark.unit
    def test_control_with_source(self):
        """Test control source is preserved."""
        results = [
            {
                "id": "OSPS-AC-01.01",
                "status": "PASS",
                "level": 1,
                "details": "OK",
                "source": "sieve"
            }
        ]
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=1,
            results=results,
            project_config=None,
            adapters_used=["sieve"]
        )

        controls = predicate["controls"]
        assert controls[0]["source"] == "sieve"

    @pytest.mark.unit
    def test_empty_results(self):
        """Test with empty results list."""
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=1,
            results=[],
            project_config=None,
            adapters_used=["builtin"]
        )

        assert predicate["summary"]["total_controls"] == 0
        assert predicate["summary"]["passed"] == 0
        assert predicate["controls"] == []

    @pytest.mark.unit
    def test_provenance_preserved_over_current_config(self, sample_results):
        """Cached/captured Provenance on AuditResult overrides current config."""
        from darnit.core.models import Provenance

        captured = Provenance(
            spec_name="OSPS",
            spec_version="OSPS v2025.10.10",
            spec_url="https://baseline.openssf.org/versions/2025-10-10",
            assessor_name="openssf-baseline",
            assessor_uri="https://example.org/darnit-fork",
            core_version="0.9.0",
            implementation_version="0.8.0",
        )
        predicate = build_assessment_predicate(
            owner="testorg",
            repo="testrepo",
            commit="abc123",
            ref="main",
            level=3,
            results=sample_results,
            project_config=None,
            adapters_used=["builtin"],
            provenance=captured,
        )

        assert predicate["baseline"]["version"] == "2025.10.10"
        assert predicate["baseline"]["specification"] == "https://baseline.openssf.org/versions/2025-10-10"
        assert predicate["assessor"]["uri"] == "https://example.org/darnit-fork"
        assert predicate["assessor"]["components"] == {
            "darnit-core": "0.9.0",
            "darnit-baseline": "0.8.0",
        }

    @pytest.mark.unit
    def test_signing_refuses_incomplete_provenance(self, sample_results):
        """Signing must fail loudly when provenance contains 'unknown' fields."""
        import json

        from darnit.core.models import AuditResult, Provenance
        from darnit_baseline.attestation.generator import generate_attestation_from_results

        incomplete = Provenance(
            spec_name="OSPS",
            spec_version="OSPS v2026.02.19",
            spec_url="https://baseline.openssf.org/versions/2026-02-19",
            assessor_name="openssf-baseline",
            assessor_uri="",
            core_version="unknown",
            implementation_version="0.1.1",
        )
        audit = AuditResult(
            owner="testorg",
            repo="testrepo",
            local_path="/tmp/test",
            level=3,
            default_branch="main",
            all_results=sample_results,
            commit="abc123",
            provenance=incomplete,
        )

        raw = generate_attestation_from_results(audit, sign=True)
        payload = json.loads(raw)
        assert "error" in payload
        assert "incomplete provenance metadata" in payload["error"]
        assert "unsigned_statement" in payload

    @pytest.mark.unit
    def test_attestation_install_hint_matches_pyproject_extra(self):
        """The extra named in ATTESTATION_INSTALL_HINT exists in darnit-core pyproject.toml."""
        import tomllib
        from pathlib import Path

        from darnit_baseline.attestation.signing import (
            ATTESTATION_DISTRIBUTION,
            ATTESTATION_INSTALL_HINT,
        )

        pyproject = Path(__file__).resolve().parents[3] / "packages" / "darnit" / "pyproject.toml"
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        assert data["project"]["name"] == ATTESTATION_DISTRIBUTION
        assert "attestation" in data["project"]["optional-dependencies"]
        assert f"{ATTESTATION_DISTRIBUTION}[attestation]" in ATTESTATION_INSTALL_HINT
