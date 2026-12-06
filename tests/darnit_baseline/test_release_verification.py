"""OSPS-DO-03.01 measures release verification, not support files (#511)."""

from pathlib import Path

import pytest

from darnit.config import load_controls_from_effective, load_effective_config_by_name
from darnit.config.merger import load_framework_config
from darnit.remediation.executor import RemediationExecutor
from darnit.sieve.models import CheckContext, LLMConsultationResponse, PassOutcome
from darnit.sieve.orchestrator import SieveOrchestrator
from darnit_baseline import get_framework_path

CONTROL = "OSPS-DO-03.01"
INSTRUCTIONS = """# Verifying a release

Download widget.tar.gz and widget.tar.gz.asc from the release page.
Obtain the maintainer's public key from our independently published security
policy and check its fingerprint against that policy. Import the verified key,
then run `gpg --verify widget.tar.gz.asc widget.tar.gz`.
Proceed only if GPG reports a good signature from that expected key; stop if
the signature is invalid or the key does not match.
"""
pytestmark = pytest.mark.unit


@pytest.fixture
def control():
    config = load_effective_config_by_name("openssf-baseline")
    return next(c for c in load_controls_from_effective(config) if c.control_id == CONTROL)


def _context(repo: Path, values=None, neutral=None) -> CheckContext:
    return CheckContext(
        owner="example",
        repo="widget",
        local_path=str(repo),
        default_branch="main",
        control_id=CONTROL,
        project_context={} if values is None else values,
        neutral_context=neutral,
    )


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "README.rst",
        "README",
        ".github/README.md",
        "SECURITY.md",
        ".github/SECURITY.md",
        "docs/SECURITY.md",
        "docs/releases.md",
        "docs/releases.rst",
        "docs/RELEASE-VERIFICATION.md",
        "RELEASE-NOTES.md",
    ],
)
def test_verification_instructions_reach_judgment_without_support_file(tmp_path, control, path):
    document = tmp_path / path
    document.parent.mkdir(parents=True, exist_ok=True)
    document.write_text(INSTRUCTIONS, encoding="utf-8")

    result = SieveOrchestrator().verify(control, _context(tmp_path, {"has_releases": True}))

    assert result.status == "PENDING"
    assert result.pending["kind"] == "llm_judgment"
    assert result.evidence["llm_consultation"]["file_contents"][path] == INSTRUCTIONS
    assert not (tmp_path / "SUPPORT.md").exists()


@pytest.mark.parametrize(
    "documents",
    [
        {"SUPPORT.md": "# Support\nGet help and report issues on our issue tracker.\n"},
        {"README.md": "# Widget\nA file conversion utility.\n"},
        {"README.md": "# Widget\nAll releases are signed.\n"},
        {"README.md": "# Widget\nKeywords: gpg cosign sha256sum signature verification.\n"},
        {},
    ],
)
def test_inadequate_documents_do_not_pass_and_can_receive_negative_judgment(tmp_path, control, documents):
    for name, content in documents.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    context = _context(tmp_path, {"has_releases": True})
    sieve = SieveOrchestrator()
    pending = sieve.verify(control, context)

    assert pending.status == "PENDING"
    result = sieve.verify_with_llm_response(
        control,
        context,
        LLMConsultationResponse(
            status=PassOutcome.FAIL,
            confidence=0.9,
            reasoning="No usable release asset verification procedure is documented.",
        ),
        consultation=pending.evidence["llm_consultation"],
    )
    assert result.status == "FAIL"
    assert result.authority == "suggestive"


def test_positive_judgment_still_requires_operator_confirmation(tmp_path, control):
    (tmp_path / "README.md").write_text(INSTRUCTIONS, encoding="utf-8")
    context = _context(tmp_path, {"has_releases": True})
    sieve = SieveOrchestrator()
    pending = sieve.verify(control, context)
    assert pending.status == "PENDING"
    result = sieve.verify_with_llm_response(
        control,
        context,
        LLMConsultationResponse(
            status=PassOutcome.PASS,
            confidence=1.0,
            reasoning="The instructions identify the asset, trusted key and verification command.",
            evidence_cited=["gpg --verify widget.tar.gz.asc widget.tar.gz"],
        ),
        consultation=pending.evidence["llm_consultation"],
    )
    assert result.status == "PENDING"
    assert result.pending["kind"] == "confirmation"


@pytest.mark.parametrize(
    ("values", "neutral", "status"),
    [
        ({"has_releases": False}, None, "N/A"),
        ({"has_releases": True}, None, "PENDING"),
        ({}, None, "PENDING"),
        ({"has_releases": None}, None, "PENDING"),
        ({"has_releases": False}, {}, "PENDING"),  # unconfirmed repository data cannot exclude
        ({"has_releases": False}, {"has_releases": True}, "PENDING"),
    ],
)
def test_release_applicability_preserves_unknown_and_untrusted_context(tmp_path, control, values, neutral, status):
    assert SieveOrchestrator().verify(control, _context(tmp_path, values, neutral)).status == status


@pytest.mark.parametrize("dry_run", [True, False])
def test_remediation_gives_release_guidance_without_creating_support_docs(tmp_path, dry_run):
    config = load_framework_config(get_framework_path())
    result = RemediationExecutor(local_path=str(tmp_path), owner="example", repo="widget").execute(
        CONTROL,
        config.controls[CONTROL].remediation,
        dry_run=dry_run,
    )

    assert result.success
    assert "verification" in str(result.details).lower()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("dry_run", [True, False])
def test_baseline_remediation_routes_to_manual_release_guidance(tmp_path, dry_run):
    from darnit_baseline.remediation.orchestrator import _apply_control_remediation

    result = _apply_control_remediation(CONTROL, str(tmp_path), owner="example", repo="widget", dry_run=dry_run)

    assert result["status"] == "manual"
    assert "release asset verification instructions" in result["result"]
    assert "SUPPORT.md" not in result["result"]
    assert not list(tmp_path.iterdir())
