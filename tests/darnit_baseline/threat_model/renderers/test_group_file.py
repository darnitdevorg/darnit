"""Tests for the per-class detail file renderer (T017)."""

from __future__ import annotations

from dataclasses import replace

from darnit_baseline.threat_model.discovery_models import (
    CandidateFinding,
    CodeSnippet,
    FindingGroup,
    FindingSource,
    Location,
)
from darnit_baseline.threat_model.models import StrideCategory
from darnit_baseline.threat_model.renderers.group_file import render_group_file

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _make_finding(
    query_id: str = "python.sink.dangerous_attr",
    severity: int = 5,
    confidence: float = 0.8,
    title: str = "Test finding",
    category: StrideCategory = StrideCategory.TAMPERING,
    file: str = "src/app.py",
    line: int = 10,
    fingerprint: str = "",
) -> CandidateFinding:
    return CandidateFinding(
        category=category,
        title=title,
        source=FindingSource.TREE_SITTER_STRUCTURAL,
        primary_location=Location(file=file, line=line, column=1, end_line=line, end_column=20),
        related_assets=(),
        code_snippet=CodeSnippet(lines=("x = dangerous_call(input)",), start_line=line, marker_line=line),
        severity=severity,
        confidence=confidence,
        rationale="test rationale",
        query_id=query_id,
        fingerprint=fingerprint,
    )


def _make_group(
    query_id: str = "python.sink.dangerous_attr",
    n_findings: int = 3,
    severity: int = 7,
    confidence: float = 0.9,
    title: str = "Command Injection",
    category: StrideCategory = StrideCategory.TAMPERING,
    mitigation_hint: str = "Use parameterized APIs.",
) -> FindingGroup:
    findings = tuple(
        _make_finding(
            query_id=query_id,
            severity=severity,
            confidence=confidence,
            title=title,
            category=category,
            file=f"src/file{i}.py",
            line=10 + i,
        )
        for i in range(n_findings)
    )
    return FindingGroup(
        query_id=query_id,
        slug=query_id.replace(".", "-"),
        stride_category=category,
        class_name=title,
        mitigation_hint=mitigation_hint,
        findings=findings,
        max_severity_score=severity * confidence,
    )


def _instance_table_data_rows(output: str) -> list[str]:
    """Extract data rows from the All Instances table."""
    lines = output.splitlines()
    in_section = False
    table_rows: list[str] = []
    header_seen = 0
    for line in lines:
        if "## All Instances" in line:
            in_section = True
            header_seen = 0
            continue
        if in_section:
            if line.startswith("|"):
                header_seen += 1
                if header_seen > 2:
                    table_rows.append(line)
            elif line.startswith("#") and table_rows:
                break
            elif not line.startswith("|") and header_seen > 2:
                # End of table (e.g. blank line or footnote)
                break
    return table_rows


def _strategy_headings(output: str) -> list[str]:
    return [
        line
        for line in output.splitlines()
        if line.startswith("### ") and " instances)" in line
    ]


def _make_group_with_strategies(
    specs: list[tuple[str, int, int, float]],
) -> tuple[FindingGroup, dict[str, dict[str, str]]]:
    """Build a group and sidecar matches from note, count, severity, confidence."""
    findings: list[CandidateFinding] = []
    sidecar_matches: dict[str, dict[str, str]] = {}
    next_finding = 0
    for note, count, severity, confidence in specs:
        for _ in range(count):
            fingerprint = f"fingerprint-{next_finding}"
            findings.append(
                _make_finding(
                    severity=severity,
                    confidence=confidence,
                    file=f"src/file{next_finding}.py",
                    line=next_finding + 1,
                    fingerprint=fingerprint,
                )
            )
            sidecar_matches[fingerprint] = {
                "status": "mitigated",
                "note": note,
            }
            next_finding += 1

    return (
        FindingGroup(
            query_id="python.sink.dangerous_attr",
            slug="python-sink-dangerous_attr",
            stride_category=StrideCategory.TAMPERING,
            class_name="Command Injection",
            mitigation_hint="",
            findings=tuple(findings),
            max_severity_score=max(f.severity * f.confidence for f in findings),
        ),
        sidecar_matches,
    )


# ---------------------------------------------------------------------------
# T017 tests
# ---------------------------------------------------------------------------


class TestT017GroupFile:
    """Per-class detail file rendering (T017)."""

    def test_has_class_name_heading(self) -> None:
        group = _make_group(title="Command Injection")
        output = render_group_file(group, {})
        assert output.startswith("# Command Injection\n")

    def test_shows_stride_category(self) -> None:
        group = _make_group(category=StrideCategory.TAMPERING)
        output = render_group_file(group, {})
        assert "Tampering" in output

    def test_mitigation_section_present(self) -> None:
        hint = "Use parameterized APIs."
        group = _make_group(mitigation_hint=hint)
        output = render_group_file(group, {})
        assert "## Mitigation" in output
        assert hint in output

    def test_mitigation_fallback_when_no_hint(self) -> None:
        group = _make_group(mitigation_hint="")
        output = render_group_file(group, {})
        assert "## Mitigation" in output
        assert "No specific guidance" in output

    def test_representative_snippets_max_3(self) -> None:
        group = _make_group(n_findings=10)
        output = render_group_file(group, {})
        details_count = output.count("<details>")
        assert details_count <= 3

    def test_instance_table_row_count_equals_findings(self) -> None:
        group = _make_group(n_findings=7)
        output = render_group_file(group, {})
        rows = _instance_table_data_rows(output)
        assert len(rows) == 7

    def test_status_defaults_to_unmitigated(self) -> None:
        group = _make_group(n_findings=4)
        output = render_group_file(group, {})
        rows = _instance_table_data_rows(output)
        for row in rows:
            assert "Unmitigated" in row

    def test_no_per_row_code_blocks(self) -> None:
        group = _make_group(n_findings=5)
        output = render_group_file(group, {})
        rows = _instance_table_data_rows(output)
        for row in rows:
            assert "```" not in row

    def test_strategy_names_are_derived_from_notes(self) -> None:
        group, sidecar_matches = _make_group_with_strategies(
            [
                ("TOML configuration commands using typed options.", 1, 7, 0.9),
                ("Git CLI operations with fixed arguments.", 1, 7, 0.9),
            ]
        )

        output = render_group_file(group, sidecar_matches)

        assert "### Git CLI operations (1 instances)" in output
        assert "### TOML configuration commands (1 instances)" in output
        assert "### Strategy 1" not in output

    def test_strategies_sort_by_count_then_risk_then_name(self) -> None:
        group, sidecar_matches = _make_group_with_strategies(
            [
                ("TOML configuration commands using typed options.", 2, 9, 0.9),
                ("Git CLI operations with fixed arguments.", 2, 7, 0.9),
                ("Filesystem modification commands using pathlib.", 3, 4, 0.9),
                ("Shell command execution via fixed argv.", 2, 9, 0.9),
            ]
        )

        output = render_group_file(group, sidecar_matches)
        headings = [line for line in output.splitlines() if line.startswith("### ")]

        assert headings == [
            "### Filesystem modification commands (3 instances)",
            "### Shell command execution (2 instances)",
            "### TOML configuration commands (2 instances)",
            "### Git CLI operations (2 instances)",
        ]

    def test_strategy_output_is_independent_of_finding_order(self) -> None:
        group, sidecar_matches = _make_group_with_strategies(
            [
                ("TOML configuration commands using typed options.", 2, 8, 0.9),
                ("Git CLI operations with fixed arguments.", 3, 7, 0.9),
            ]
        )
        reversed_group = replace(group, findings=tuple(reversed(group.findings)))

        original_headings = _strategy_headings(
            render_group_file(group, sidecar_matches)
        )
        reversed_headings = _strategy_headings(
            render_group_file(reversed_group, sidecar_matches)
        )

        assert original_headings == reversed_headings

    def test_missing_strategy_note_uses_fallback_name(self) -> None:
        group, sidecar_matches = _make_group_with_strategies(
            [
                ("", 1, 5, 0.8),
                ("Filesystem operations using pathlib.", 1, 5, 0.8),
                ("Git CLI operations with fixed arguments.", 1, 5, 0.8),
            ]
        )
        for match in sidecar_matches.values():
            if not match["note"]:
                del match["note"]
            elif match["note"].startswith("Git"):
                del match["status"]

        output = render_group_file(group, sidecar_matches)

        assert "### Unspecified mitigation (1 instances)" in output
        assert "(no rationale provided)" in output
        assert "### Unmitigated (1 instances)" in output

    def test_duplicate_strategy_names_are_disambiguated(self) -> None:
        group, sidecar_matches = _make_group_with_strategies(
            [
                ("Git CLI invocation with fixed arguments.", 1, 7, 0.9),
                ("Git CLI invocation with validated paths.", 1, 7, 0.9),
            ]
        )

        headings = _strategy_headings(render_group_file(group, sidecar_matches))

        assert headings == [
            "### Git CLI invocation (1 instances)",
            "### Git CLI invocation (2) (1 instances)",
        ]

    def test_duplicate_strategy_name_suffix_is_stable_when_findings_reverse(
        self,
    ) -> None:
        group, sidecar_matches = _make_group_with_strategies(
            [
                ("Git CLI invocation with fixed arguments.", 2, 7, 0.9),
                ("Git CLI invocation with validated paths.", 2, 7, 0.9),
            ]
        )
        reversed_group = replace(group, findings=tuple(reversed(group.findings)))

        original_headings = _strategy_headings(
            render_group_file(group, sidecar_matches)
        )
        reversed_headings = _strategy_headings(
            render_group_file(reversed_group, sidecar_matches)
        )

        assert original_headings == [
            "### Git CLI invocation (2 instances)",
            "### Git CLI invocation (2) (2 instances)",
        ]
        assert reversed_headings == original_headings


    def test_generated_suffix_does_not_collide_with_natural_strategy_name(self) -> None:
        group, sidecar_matches = _make_group_with_strategies(
            [
                ("Git CLI invocation with fixed arguments.", 1, 7, 0.9),
                ("Git CLI invocation with validated paths.", 1, 7, 0.9),
                ("Git CLI invocation (2) with fixed arguments.", 1, 7, 0.9),
            ]
        )

        headings = _strategy_headings(render_group_file(group, sidecar_matches))

        assert headings == [
        "### Git CLI invocation (1 instances)",
        "### Git CLI invocation (3) (1 instances)",
        "### Git CLI invocation (2) (1 instances)",
    ]

    def test_repeat_rendering_preserves_contract_sections_and_order(self) -> None:
        group, sidecar_matches = _make_group_with_strategies(
            [
                ("Git CLI operations with fixed arguments.", 2, 8, 0.9),
                ("TOML configuration commands using typed options.", 1, 7, 0.9),
            ]
        )

        first = render_group_file(group, sidecar_matches)
        second = render_group_file(group, sidecar_matches)

        assert first == second
        assert "## Mitigation" in first
        assert "## Representative Examples" in first
        assert "<details>" in first
        assert "</details>" in first
        assert "## All Instances" in first
        assert len(_instance_table_data_rows(first)) == len(group.findings)
