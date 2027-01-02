"""Regression tests for ``file_create`` ``skip_if_exists`` in OpenSSF Baseline (refs #702)."""

from __future__ import annotations

from pathlib import Path

import pytest

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib  # type: ignore

from darnit.config.framework_schema import HandlerInvocation, RemediationConfig
from darnit.remediation.executor import RemediationExecutor
from darnit.sieve.builtin_handlers import file_create_handler
from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus

_FRAMEWORK_TOML = (
    Path(__file__).resolve().parents[3]
    / "packages"
    / "darnit-baseline"
    / "src"
    / "darnit_baseline"
    / "openssf-baseline.toml"
)


def _load_baseline() -> dict:
    with open(_FRAMEWORK_TOML, "rb") as f:
        return tomllib.load(f)


def _ctx(root: Path, control_id: str = "TEST") -> HandlerContext:
    return HandlerContext(
        local_path=str(root),
        owner="test-owner",
        repo="test-repo",
        default_branch="main",
        control_id=control_id,
    )


class TestBaselineRemediationDuplicateDocGuard:
    """Remediation does not create duplicate topic files beside existing dedicated docs (#702)."""

    @pytest.mark.parametrize(
        ("control_id", "existing_rel", "planned_rel"),
        [
            ("OSPS-DO-03.01", "SUPPORT.rst", "SUPPORT.md"),
            ("OSPS-DO-03.02", "docs/releases.rst", "docs/RELEASE-VERIFICATION.md"),
            ("OSPS-DO-04.01", "docs/SUPPORT.md", "SUPPORT.md"),
            ("OSPS-DO-05.01", ".github/SUPPORT.md", "SUPPORT.md"),
            ("OSPS-DO-06.01", "docs/dependency-policy.md", "docs/DEPENDENCIES.md"),
            ("OSPS-QA-06.02", "docs/testing.rst", "docs/TESTING.md"),
            ("OSPS-SA-01.01", "ARCHITECTURE.rst", "ARCHITECTURE.md"),
        ],
    )
    def test_existing_dedicated_doc_skips_duplicate_file_create(
        self, tmp_path: Path, control_id: str, existing_rel: str, planned_rel: str
    ) -> None:
        existing = tmp_path / existing_rel
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_text("Existing dedicated document\n", encoding="utf-8")

        baseline = _load_baseline()
        handlers = baseline["controls"][control_id]["remediation"]["handlers"]
        file_create_cfg = next(h for h in handlers if h["handler"] == "file_create")
        cfg = {k: v for k, v in file_create_cfg.items() if k != "template"}
        cfg["content"] = "# Generated template\n"

        res = file_create_handler(cfg, _ctx(tmp_path, control_id))
        assert res.status == HandlerResultStatus.PASS
        [change] = res.evidence["file_changes"]
        assert (change["path"], change["action"], change["reason"]) == (planned_rel, "none", "already_exists")

    def test_readme_and_contributing_still_allow_dedicated_doc_creation(self, tmp_path: Path) -> None:
        """comply_replay expectation: README.md + CONTRIBUTING.md do not block docs/TESTING.md."""
        (tmp_path / "README.md").write_text("# App\n", encoding="utf-8")
        (tmp_path / "CONTRIBUTING.md").write_text("# Contribute\n", encoding="utf-8")

        baseline = _load_baseline()
        handlers = baseline["controls"]["OSPS-QA-06.02"]["remediation"]["handlers"]
        fallback = next(h for h in handlers if h["handler"] == "file_create" and "when" not in h)

        executor = RemediationExecutor(local_path=str(tmp_path), owner="testorg", repo="testrepo")
        config = RemediationConfig(
            strategy="first_match",
            handlers=[
                HandlerInvocation(
                    **{k: v for k, v in fallback.items() if k != "template"},
                    content="# Testing\n",
                )
            ],
        )
        res = executor.execute("OSPS-QA-06.02", config, dry_run=False)
        assert res.success
        assert (tmp_path / "docs" / "TESTING.md").exists()

    def test_shared_claimed_paths_with_skip_if_exists_across_support_controls(self, tmp_path: Path) -> None:
        """Multiple controls targeting SUPPORT.md with skip_if_exists honor shared claimed_paths."""
        baseline = _load_baseline()
        claimed: dict[str, str] = {}

        for idx, control_id in enumerate(("OSPS-DO-03.01", "OSPS-DO-04.01", "OSPS-DO-05.01")):
            handlers = baseline["controls"][control_id]["remediation"]["handlers"]
            fc = next(h for h in handlers if h["handler"] == "file_create")
            cfg = RemediationConfig(
                strategy="first_match",
                handlers=[
                    HandlerInvocation(
                        **{k: v for k, v in fc.items() if k != "template"},
                        content=f"# Support from {control_id}\n",
                    )
                ],
            )
            executor = RemediationExecutor(
                local_path=str(tmp_path),
                owner="testorg",
                repo="testrepo",
                claimed_paths=claimed,
            )
            res = executor.execute(control_id, cfg, dry_run=True)
            assert res.success
            fc_change = next(c for c in res.file_changes if c.path == "SUPPORT.md")
            if idx == 0:
                assert (fc_change.action, fc_change.reason) == ("create", None)
                assert claimed.get("SUPPORT.md") == "OSPS-DO-03.01"
            else:
                assert (fc_change.action, fc_change.reason) == ("none", "created_by_other_control")
                assert fc_change.created_by == "OSPS-DO-03.01"

    def test_shared_claimed_paths_when_alternate_exists_keeps_all_already_exists(self, tmp_path: Path) -> None:
        """When SUPPORT.rst already exists, DO-03.01/DO-04.01/DO-05.01 all stay already_exists."""
        (tmp_path / "SUPPORT.rst").write_text("Existing RST support policy\n", encoding="utf-8")
        baseline = _load_baseline()
        claimed: dict[str, str] = {}

        for control_id in ("OSPS-DO-03.01", "OSPS-DO-04.01", "OSPS-DO-05.01"):
            handlers = baseline["controls"][control_id]["remediation"]["handlers"]
            fc = next(h for h in handlers if h["handler"] == "file_create")
            cfg = RemediationConfig(
                strategy="first_match",
                handlers=[
                    HandlerInvocation(
                        **{k: v for k, v in fc.items() if k != "template"},
                        content=f"# Support from {control_id}\n",
                    )
                ],
            )
            executor = RemediationExecutor(
                local_path=str(tmp_path),
                owner="testorg",
                repo="testrepo",
                claimed_paths=claimed,
            )
            res = executor.execute(control_id, cfg, dry_run=True)
            assert res.success
            fc_change = next(c for c in res.file_changes if c.path == "SUPPORT.md")
            assert (fc_change.action, fc_change.reason) == ("none", "already_exists")
            assert fc_change.created_by is None
        assert claimed == {}
