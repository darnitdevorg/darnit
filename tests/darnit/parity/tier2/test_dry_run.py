"""--dry-run reaches the parser and the diff (#1019)."""

from tests.darnit.parity.tier1.comparator import AuditResult, Control
from tests.darnit.parity.tier2.diff import diff
from tests.darnit.parity.tier2.run import _dry_run_summary
from tests.darnit.parity.tier2.skill_markdown_parser import SkillReport


def test_dry_run_summary_matches_the_mcp_result() -> None:
    mcp = AuditResult(
        controls=(Control(id="OSPS-AC-01.01", status="PASS"), Control(id="OSPS-BR-01.01", status="FAIL")),
        source="mcp_tool",
    )

    report = SkillReport.parse(_dry_run_summary(mcp))

    assert diff(mcp, report, "dry-run").outcome == "success"
