"""Keep release-smoke checks and container docs aligned with release.yml (#593)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
SMOKE_WORKFLOW = ROOT / ".github" / "workflows" / "release-smoke.yml"


def _load_workflow(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _required_commands(job: dict) -> str:
    assert "if" not in job
    assert not job.get("continue-on-error")
    return "\n".join(
        step["run"] for step in job["steps"] if "run" in step and "if" not in step and not step.get("continue-on-error")
    )


def test_deferred_channels_have_no_smoke_jobs() -> None:
    jobs = _load_workflow(SMOKE_WORKFLOW)["jobs"]
    deferred = {"binary_smoke", "homebrew_smoke", "plugin_structural_smoke", "plugin_behavioral_smoke"}
    assert not deferred.intersection(jobs)


def test_pypi_smoke_verifies_all_public_packages() -> None:
    job = _load_workflow(SMOKE_WORKFLOW)["jobs"]["pypi_smoke"]
    packages = ROOT / "packaging" / "pypi" / "public-packages.txt"
    assert set(job["strategy"]["matrix"]["package"]) == set(packages.read_text(encoding="utf-8").splitlines())
    assert re.search(r"^\s*pypi-attestations verify pypi\b", _required_commands(job), re.MULTILINE)


def test_container_smoke_verifies_the_signed_image_without_an_sbom() -> None:
    build_steps = _load_workflow(RELEASE_WORKFLOW)["jobs"]["container_build_push"]["steps"]
    build = next(step for step in build_steps if step.get("uses", "").startswith("docker/build-push-action@"))
    assert build["with"]["sbom"] is False

    job = _load_workflow(SMOKE_WORKFLOW)["jobs"]["container_smoke"]
    assert set(job["strategy"]["matrix"]["platform"]) == set(build["with"]["platforms"].split(","))
    assert re.search(r'^\s*cosign verify "\$REF"', _required_commands(job), re.MULTILINE)
    for step in job["steps"]:
        assert "verify-attestation" not in step.get("run", "")


@pytest.mark.parametrize(
    "path", ["docs/install/container.md", "packaging/container/README.md", "packaging/RECOVERY.md"]
)
def test_container_docs_only_require_the_image_signature(path: str) -> None:
    text = (ROOT / path).read_text(encoding="utf-8")
    if path == "packaging/RECOVERY.md":
        text = text.split("\n## Container image\n", 1)[1].split("\n## ", 1)[0]
    assert "cosign verify " in text
    assert "cosign download attestation" not in text
    assert "cosign verify-attestation" not in text
    assert "cosign attest " not in text
