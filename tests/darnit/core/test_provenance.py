"""Tests for core Provenance model, FrameworkMetadata validation, and cross-format consistency."""

import pytest

from darnit.config.framework_schema import FrameworkMetadata
from darnit.core.models import AuditResult, Provenance
from darnit.tools.audit import format_results_markdown
from darnit_baseline.attestation.predicate import build_assessment_predicate
from darnit_baseline.formatters.sarif import generate_sarif_audit


@pytest.mark.unit
def test_framework_metadata_validates_spec_fields():
    """Structured spec_name, spec_version, and spec_url validate consistently."""
    md = FrameworkMetadata(
        name="openssf-baseline",
        display_name="OpenSSF Baseline",
        version="0.1.0",
        spec_name="OSPS",
        spec_version="OSPS v2026.02.19",
        spec_url="https://baseline.openssf.org/versions/2026-02-19",
    )
    assert md.spec_name == "OSPS"
    assert md.spec_url == "https://baseline.openssf.org/versions/2026-02-19"

    with pytest.raises(ValueError, match="does not match spec_name"):
        FrameworkMetadata(
            name="openssf-baseline",
            display_name="OpenSSF Baseline",
            version="0.1.0",
            spec_name="OSPS",
            spec_version="NIST v1.0",
        )

    with pytest.raises(ValueError, match="https:// URL"):
        FrameworkMetadata(
            name="openssf-baseline",
            display_name="OpenSSF Baseline",
            version="0.1.0",
            spec_url="http://invalid.example.com",
        )

    with pytest.raises(ValueError, match="does not match spec_version"):
        FrameworkMetadata(
            name="openssf-baseline",
            display_name="OpenSSF Baseline",
            version="0.1.0",
            spec_name="OSPS",
            spec_version="OSPS v2026.02.19",
            spec_url="https://baseline.openssf.org/versions/2025-10-10",
        )


@pytest.mark.unit
def test_cross_format_provenance_consistency():
    """Markdown, SARIF, and attestation predicate report identical provenance."""
    prov = Provenance(
        spec_name="OSPS",
        spec_version="OSPS v2026.02.19",
        spec_url="https://baseline.openssf.org/versions/2026-02-19",
        assessor_name="openssf-baseline",
        assessor_uri="https://github.com/darnitdevorg/darnit",
        core_version="0.1.1",
        implementation_version="0.1.1",
        generated_at="2026-12-10T00:00:00Z",
    )
    results = [{"id": "OSPS-AC-01.01", "status": "PASS", "level": 1, "details": "OK"}]
    audit = AuditResult(
        owner="testorg",
        repo="testrepo",
        local_path="/tmp/test",
        level=1,
        default_branch="main",
        all_results=results,
        summary={"PASS": 1, "FAIL": 0, "WARN": 0, "N/A": 0, "ERROR": 0, "total": 1},
        level_compliance={1: True},
        commit="abc123",
        provenance=prov,
    )

    md = format_results_markdown(
        owner="testorg",
        repo="testrepo",
        results=results,
        summary=audit.summary,
        compliance=audit.level_compliance,
        level=1,
        framework_name="openssf-baseline",
        provenance=prov,
    )
    sarif = generate_sarif_audit(audit, include_passing=True)
    predicate = build_assessment_predicate(
        owner=audit.owner,
        repo=audit.repo,
        commit=audit.commit,
        ref=audit.ref,
        level=audit.level,
        results=audit.all_results,
        project_config=None,
        adapters_used=["builtin"],
        provenance=audit.provenance,
    )

    assert "**Spec Version:** OSPS v2026.02.19" in md
    assert sarif["runs"][0]["properties"]["spec_version"] == "OSPS v2026.02.19"
    assert sarif["runs"][0]["properties"]["spec_url"] == prov.spec_url
    assert predicate["baseline"]["version"] == "2026.02.19"
    assert predicate["baseline"]["specification"] == prov.spec_url
    assert predicate["assessor"]["uri"] == prov.assessor_uri
