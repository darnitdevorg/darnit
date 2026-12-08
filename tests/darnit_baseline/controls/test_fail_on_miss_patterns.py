"""Regression tests for issue #702: wrapped-line regexes, .github/CONTRIBUTING coverage,
dedicated-doc priority under the 5-file cap, and duplicate remediation guards.
"""

from __future__ import annotations

from pathlib import Path

import pytest

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib  # type: ignore

from darnit.config.framework_schema import HandlerInvocation, RemediationConfig
from darnit.remediation.executor import RemediationExecutor
from darnit.sieve.builtin_handlers import file_create_handler, llm_eval_handler, regex_handler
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


def _pattern_pass(baseline: dict, control_id: str) -> dict:
    for p in baseline["controls"][control_id]["passes"]:
        if p.get("handler") in ("pattern", "regex"):
            return dict(p)
    raise AssertionError(f"{control_id} has no pattern pass")


def _llm_eval_pass(baseline: dict, control_id: str) -> dict:
    for p in baseline["controls"][control_id]["passes"]:
        if p.get("handler") == "llm_eval":
            return dict(p)
    raise AssertionError(f"{control_id} has no llm_eval pass")


def _ctx(root: Path, control_id: str = "TEST", gathered: dict | None = None) -> HandlerContext:
    return HandlerContext(
        local_path=str(root),
        owner="test-owner",
        repo="test-repo",
        default_branch="main",
        control_id=control_id,
        gathered_evidence=gathered or {},
    )


class TestWrappedProseAndParagraphBounds:
    """Line-wrapped prose matches within a paragraph without cross-paragraph false matches."""

    @pytest.mark.parametrize(
        ("control_id", "filename", "text"),
        [
            (
                "OSPS-DO-06.01",
                "README.rst",
                "We manage dependencies with pip-tools; each library is pinned in\n"
                "requirements.txt and updated weekly by Renovate after review.\n",
            ),
            (
                "OSPS-QA-06.02",
                "README.rst",
                "To run the full\ntest suite locally before a PR, execute pytest.\n",
            ),
            (
                "OSPS-DO-03.02",
                "README.rst",
                "Instructions to verify each\nrelease signature using cosign or GPG.\n",
            ),
            (
                "OSPS-DO-04.01",
                ".github/CONTRIBUTING.md",
                "We provide security support\nfor the two latest minor versions over a 12-month period.\n",
            ),
            (
                "OSPS-DO-05.01",
                "README.rst",
                "Versions reaching end of\nsupport stop receiving security updates.\n",
            ),
            (
                "OSPS-SA-01.01",
                ".github/CONTRIBUTING.md",
                "The worker component\nhandles background jobs from the queue.\n",
            ),
        ],
    )
    def test_wrapped_prose_matches_without_failing(
        self, tmp_path: Path, control_id: str, filename: str, text: str
    ) -> None:
        target = tmp_path / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

        baseline = _load_baseline()
        step = _pattern_pass(baseline, control_id)
        result = regex_handler(step, _ctx(tmp_path, control_id))

        assert result.status == HandlerResultStatus.PASS
        assert any(Path(p).as_posix().endswith(filename) for p in result.evidence.get("resolved_files", []))

    @pytest.mark.parametrize(
        "control_id",
        ["OSPS-DO-03.02", "OSPS-DO-04.01", "OSPS-DO-05.01", "OSPS-DO-06.01", "OSPS-QA-06.02"],
    )
    def test_cross_paragraph_badges_and_checklist_still_miss(self, tmp_path: Path, control_id: str) -> None:
        """Blank lines separate unrelated shields/badges from distant checklists (#748 guard)."""
        (tmp_path / "README.md").write_text(
            "[![PyPI package](https://img.shields.io/pypi/v/example.svg)](https://pypi.org/project/example/)\n"
            "[![Tests](https://github.com/example/repo/actions/workflows/ci.yml/badge.svg)](https://example.com)\n\n"
            "Example is a minimal HTTP client.\n\n"
            "Install with `pip install example`.\n\n"
            "Release checklist:\n"
            "- update changelog\n"
            "- tag artifact in git\n",
            encoding="utf-8",
        )

        baseline = _load_baseline()
        step = _pattern_pass(baseline, control_id)
        result = regex_handler(step, _ctx(tmp_path, control_id))

        assert result.status == HandlerResultStatus.FAIL

    def test_dedicated_doc_not_dropped_by_five_file_cap(self, tmp_path: Path) -> None:
        """Dedicated docs appear before generic README/CONTRIBUTING variants in resolved_files."""
        for name in ("README.md", "README.rst", "README.txt", "CONTRIBUTING.md", "CONTRIBUTING.rst"):
            (tmp_path / name).write_text("# Generic\n", encoding="utf-8")
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "dependency-policy.md").write_text(
            "Dependencies are selected by maintainers and updated weekly.\n", encoding="utf-8"
        )

        baseline = _load_baseline()
        pat_res = regex_handler(_pattern_pass(baseline, "OSPS-DO-06.01"), _ctx(tmp_path, "OSPS-DO-06.01"))
        assert pat_res.status == HandlerResultStatus.PASS

        llm_res = llm_eval_handler(
            _llm_eval_pass(baseline, "OSPS-DO-06.01"),
            _ctx(tmp_path, "OSPS-DO-06.01", gathered=pat_res.evidence),
        )
        included = llm_res.details["consultation_request"]["file_contents"]
        assert "docs/dependency-policy.md" in included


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
