"""Keep release-smoke checks and container docs aligned with release.yml (#593)."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
SMOKE_WORKFLOW = ROOT / ".github" / "workflows" / "release-smoke.yml"
CONTAINER_DOCS = [
    ROOT / "docs" / "install" / "container.md",
    ROOT / "packaging" / "container" / "README.md",
]


def _load_workflow(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_container_sbom_smoke_and_docs_match_release_workflow() -> None:
    release_data = _load_workflow(RELEASE_WORKFLOW)
    smoke_data = _load_workflow(SMOKE_WORKFLOW)

    build_steps = release_data["jobs"]["container_build_push"]["steps"]
    build_push = next(step for step in build_steps if str(step.get("uses", "")).startswith("docker/build-push-action@"))
    sbom_enabled = build_push.get("with", {}).get("sbom") is True
    release_jobs_text = yaml.safe_dump(release_data["jobs"])
    if sbom_enabled or "cosign attest" in release_jobs_text:
        return

    container_steps = smoke_data["jobs"]["container_smoke"]["steps"]
    active_sbom_verifications = [
        step.get("name", "") for step in container_steps if "verify-attestation" in str(step.get("run", ""))
    ]
    assert not active_sbom_verifications, (
        "container_smoke verifies an SBOM attestation while release.yml builds with sbom: false: "
        f"{active_sbom_verifications}"
    )

    for doc in CONTAINER_DOCS:
        text = doc.read_text(encoding="utf-8")
        assert "cosign download attestation" not in text
        assert "cosign verify-attestation" not in text


def test_deferred_channel_smoke_jobs_match_release_workflow() -> None:
    release_jobs_text = yaml.safe_dump(_load_workflow(RELEASE_WORKFLOW)["jobs"])
    smoke_jobs = set(_load_workflow(SMOKE_WORKFLOW)["jobs"])

    if "shiv" not in release_jobs_text:
        assert "binary_smoke" not in smoke_jobs
    if "homebrew-tap" not in release_jobs_text:
        assert "homebrew_smoke" not in smoke_jobs
    if "darnit-claude-plugin" not in release_jobs_text:
        assert "plugin_structural_smoke" not in smoke_jobs
        assert "plugin_behavioral_smoke" not in smoke_jobs
