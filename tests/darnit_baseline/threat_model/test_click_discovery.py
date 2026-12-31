# SPDX-License-Identifier: Apache-2.0
"""Check Click discovery and the public CLI reports without executing the scanned code."""

import json
from textwrap import dedent

from darnit_baseline.threat_model.grouping import group_by_cli_family
from darnit_baseline.threat_model.ts_discovery import discover_all
from darnit_baseline.tools import generate_threat_model


def test_click_group_in_public_reports(tmp_path):
    (tmp_path / "cli.py").write_text(
        dedent("""\
        import click
        import hashlib

        @click.group(name="ops")
        def cli(): pass

        @cli.command("list")
        @click.option("--verbose")
        def list_items(): pass

        @cli.command()
        def check_config(): pass
    """)
    )
    root = str(tmp_path)
    report = json.loads(generate_threat_model(local_path=root, output_format="json"))
    (family,) = [row for row in report["findings"] if row.get("kind") == "cli_command"]
    assert family["display_name"] == "ops"
    assert family["source_query"] == "python.entry.click_command"
    assert family["members"] == [
        {"name": "list", "location": {"file": "cli.py", "line": 7}},
        {"name": "check-config", "location": {"file": "cli.py", "line": 11}},
    ]
    assert family["stride_categories"] == ["Repudiation"]
    assert family["needs_reviewer_attention"] is True

    markdown = generate_threat_model(local_path=root)
    assert "#### Family: ops" in markdown
    assert "| check-config | `cli.py:11` |" in markdown
    assert "needs reviewer attention" in markdown.lower()
    (run,) = json.loads(generate_threat_model(local_path=root, output_format="sarif"))["runs"]
    (result,) = run["results"]
    assert result["ruleId"] == "click.cli_family"
    assert result["properties"]["family_key"] == family["family_key"]


def test_separate_groups_and_one_standalone_family_across_files(tmp_path):
    for name in ("first", "second"):
        (tmp_path / f"{name}.py").write_text(
            dedent(f"""\
            import click
            from click import group

            @group("same")
            def cli(): pass
            @cli.command(name="{name}")
            def run(): pass

            @click.command()
            def {name}_cmd(): pass
        """)
        )
    families = group_by_cli_family(discover_all(tmp_path).entry_points)
    assert len({family.family_key for family in families}) == len(families) == 3
    assert {(f.display_name, tuple(sorted(m.name for m in f.members))) for f in families} == {
        ("same", ("first",)),
        ("same", ("second",)),
        ("ungrouped", ("first", "second")),
    }


def test_only_click_declarations_with_known_names_are_reported(tmp_path):
    (tmp_path / "cli.py").write_text(
        dedent("""\
        import click
        @click.command(name="Keep_Exact")
        def real(): pass
        @other.command()
        def unrelated(): pass
        @click.command(name=computed)
        def dynamic(): pass
        @click.group()
        def cli(): pass
        def build(cli):
            @cli.command()
            def shadowed(): pass
        cli = other
        @cli.command()
        def replaced(): pass
    """)
    )
    assert [(ep.framework, ep.name) for ep in discover_all(tmp_path).entry_points] == [("click", "Keep_Exact")]
