"""A tag- or profile-filtered audit assesses no level (#981).

The fake audit returns only passing results, as a filter that left out a
failing level 1 control would. Unfiltered, the same results are compliant;
filtered, no level may be reported or attested as compliant.
"""

import json

import pytest

PASSING_SUBSET = [
    {"id": "OSPS-LE-03.01", "status": "PASS", "level": 1, "details": "LICENSE found"},
    {"id": "OSPS-LE-03.02", "status": "PASS", "level": 1, "details": "license in release"},
]
SUMMARY = {"PASS": 2, "FAIL": 0, "WARN": 0, "N/A": 0, "ERROR": 0, "PENDING": 0, "total": 2}


@pytest.fixture
def audit_calls(monkeypatch):
    import darnit.tools.audit as audit_mod

    calls = []

    def _fake_run_sieve_audit(*args, **kwargs):
        calls.append(kwargs)
        return PASSING_SUBSET, SUMMARY

    monkeypatch.setattr(audit_mod, "run_sieve_audit", _fake_run_sieve_audit)
    return calls


def _audit(tmp_path, **kwargs):
    from darnit_baseline.tools import audit_openssf_baseline

    return audit_openssf_baseline(owner="acme", repo="widget", local_path=str(tmp_path), level=1, **kwargs)


def _level1_total() -> int:
    from darnit.config import load_controls_from_effective, load_effective_config_by_name

    controls = load_controls_from_effective(load_effective_config_by_name("openssf-baseline"))
    return sum(1 for c in controls if c.level == 1)


class TestMarkdownReport:
    def test_unfiltered_passing_results_are_compliant(self, audit_calls, tmp_path):
        output = _audit(tmp_path)

        assert "- **Level 1:** ✅ Compliant" in output
        assert "**Filter:**" not in output

    def test_tag_filtered_audit_assesses_no_level(self, audit_calls, tmp_path):
        output = _audit(tmp_path, tags=["domain=LE"])

        assert "✅ Compliant" not in output
        assert (
            f"- **Level 1:** ➖ Not assessed (filtered audit: 2 of {_level1_total()} controls ran)" in output
        )
        assert "**Filter:** tags domain=LE (a filtered audit assesses no level)" in output

    def test_profile_filtered_audit_assesses_no_level(self, audit_calls, tmp_path):
        output = _audit(tmp_path, profile="access_control")

        assert "✅ Compliant" not in output
        assert "- **Level 1:** ➖ Not assessed (filtered audit: 2 of" in output
        assert "**Filter:** profile access_control" in output


class TestSarif:
    def test_tag_filtered_sarif_marks_levels_non_compliant(self, audit_calls, tmp_path):
        doc = json.loads(_audit(tmp_path, tags=["domain=LE"], output_format="sarif"))

        assert doc["runs"][0]["properties"]["compliance"] == {"level1": False}

    def test_unfiltered_sarif_unchanged(self, audit_calls, tmp_path):
        doc = json.loads(_audit(tmp_path, output_format="sarif"))

        assert doc["runs"][0]["properties"]["compliance"] == {"level1": True}


class TestAttestation:
    @pytest.mark.parametrize("filter_kwargs", [{"tags": ["domain=LE"]}, {"profile": "access_control"}])
    def test_filtered_audit_refuses_attestation(self, audit_calls, tmp_path, monkeypatch, filter_kwargs):
        import darnit_baseline.attestation as attestation_pkg

        generated = []
        monkeypatch.setattr(
            attestation_pkg,
            "generate_attestation_from_results",
            lambda *a, **k: generated.append(a) or "✅ Attestation saved to: /tmp/fake.intoto.json",
        )

        output = _audit(tmp_path, attest=True, sign_attestation=False, **filter_kwargs)

        assert output.startswith("❌ Error: attest=True needs an unfiltered audit")
        assert generated == []
        assert audit_calls == []
