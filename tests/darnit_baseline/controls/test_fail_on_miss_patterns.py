"""Regression tests for issue #702: wrapped-line regexes, .github/CONTRIBUTING coverage,
and dedicated-doc priority under the 5-file cap.
"""

from __future__ import annotations

from pathlib import Path

import pytest

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib  # type: ignore

from darnit.sieve.builtin_handlers import llm_eval_handler, regex_handler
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

    @pytest.mark.parametrize(
        ("control_id", "text"),
        [
            ("OSPS-DO-06.01", "Dependency\n\npolicy is documented separately.\n"),
            ("OSPS-QA-06.02", "How\n\nto test this project.\n"),
            ("OSPS-DO-05.01", "End\n\nof life happens after 12 months.\n"),
            ("OSPS-DO-03.02", "Designed for fast release cycles and artifact builds.\n"),
        ],
    )
    def test_blank_line_and_substring_false_positives_still_miss(
        self, tmp_path: Path, control_id: str, text: str
    ) -> None:
        (tmp_path / "README.md").write_text(text, encoding="utf-8")
        step = _pattern_pass(_load_baseline(), control_id)
        result = regex_handler(step, _ctx(tmp_path, control_id))
        assert result.status == HandlerResultStatus.FAIL
