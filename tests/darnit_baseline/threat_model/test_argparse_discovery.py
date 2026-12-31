# SPDX-License-Identifier: Apache-2.0
"""Regression tests for static argparse command discovery."""

import json
from html import unescape
from pathlib import Path
from textwrap import dedent

import pytest

from darnit.sieve.handler_registry import HandlerContext
from darnit_baseline.threat_model.grouping import group_by_cli_family
from darnit_baseline.threat_model.ranking import assign_stride_for_cli_families
from darnit_baseline.threat_model.remediation import generate_threat_model_handler
from darnit_baseline.threat_model.renderers.common import table_code
from darnit_baseline.threat_model.ts_discovery import discover_all
from darnit_baseline.threat_model.ts_generators import (
    generate_json_summary,
    generate_markdown_threat_model,
    generate_sarif_threat_model,
)
from darnit_baseline.tools import generate_threat_model


@pytest.mark.parametrize("label", ["paired `one` and `two`", r"path\|name *literal* [x](y)"])
def test_table_code_preserves_literal_punctuation(label):
    cell = table_code(label)
    assert cell.startswith("<code>") and cell.endswith("</code>")
    content = cell.removeprefix("<code>").removesuffix("</code>")
    assert unescape(content) == label
    assert all(char not in content for char in "`|*[]\\")


def test_argparse_families_in_reports(tmp_path):
    (tmp_path / "cli.py").write_text(
        dedent("""\
        import argparse as ap
        import hashlib

        root = ap.ArgumentParser(prog="tool")
        commands = root.add_subparsers()
        commands.add_parser("run")
        config = commands.add_parser("config")
        settings = config.add_subparsers()
        settings.add_parser(name="show")
    """)
    )
    result = discover_all(tmp_path)
    families = group_by_cli_family(result.entry_points)
    assert [(f.display_name, [m.name for m in f.members]) for f in families] == [
        ("tool", ["run", "config"]),
        ("tool config", ["show"]),
    ]
    assert [m.location.line for m in families[0].members] == [6, 7]
    assign_stride_for_cli_families(families, result.cli_file_imports)
    markdown = generate_markdown_threat_model(str(tmp_path), result, [], None, cli_families=families)
    assert "### CLI Entry Points" in markdown
    assert "| run | `cli.py:6` |" in markdown
    assert "needs reviewer attention" in markdown
    assert families[0].stride_categories == ["Repudiation"]
    summary = json.loads(generate_json_summary(result, [], None, cli_families=families))
    rows = [r for r in summary["findings"] if r.get("kind") == "cli_command"]
    assert [r["source_query"] for r in rows] == ["python.entry.argparse_command"] * 2
    run = json.loads(generate_sarif_threat_model(result, [], cli_families=families))["runs"][0]
    assert [r["ruleId"] for r in run["results"]] == ["argparse.cli_family"] * 2
    assert len(run["tool"]["driver"]["rules"]) == 1


def test_argparse_requires_a_literal_and_a_bound_receiver(tmp_path):
    (tmp_path / "cli.py").write_text(
        dedent("""\
        from argparse import ArgumentParser as Parser

        def build():
            p = Parser()
            subs = p.add_subparsers()
            subs.add_parser("yes")
            subs.add_parser(dynamic, help="not a command name")
            subs.add_parser(f"dynamic-{name}")
            subs.add_parser("")
            other.add_parser("unrelated")
            subs = other
            subs.add_parser("reassigned")

        def unrelated(subs):
            subs.add_parser("other scope")

        def shadowed(Parser):
            p = Parser()
            subs = p.add_subparsers()
            subs.add_parser("shadowed parameter")

        def outer(Parser):
            def inner():
                p = Parser()
                commands = p.add_subparsers()
                commands.add_parser("shadowed closure")

        class Parser:
            pass

        p = Parser()
        subs = p.add_subparsers()
        subs.add_parser("shadowed constructor")
    """)
    )
    assert [e.name for e in discover_all(tmp_path).entry_points] == ["yes"]


def test_distinct_parsers_in_a_mixed_project(tmp_path):
    (tmp_path / "main.go").write_bytes((Path(__file__).parent / "fixtures/cobra_minimal/main.go").read_bytes())
    (tmp_path / "tasks.py").write_text(
        dedent("""\
        from argparse import ArgumentParser
        def a():
            p = ArgumentParser(prog="tool")
            commands = p.add_subparsers()
            commands.add_parser("one")
        def b():
            p = ArgumentParser(prog="tool")
            commands = p.add_subparsers()
            commands.add_parser("two")
    """)
    )
    result = discover_all(tmp_path)
    families = group_by_cli_family(result.entry_points)
    assert len({f.family_key for f in families}) == 3
    assert sorted([m.name for m in f.members] for f in families) == [["hello"], ["one"], ["two"]]
    run = json.loads(generate_sarif_threat_model(result, [], cli_families=families))["runs"][0]
    rules = run["tool"]["driver"]["rules"]
    assert {rule["id"] for rule in rules} == {"argparse.cli_family", "cobra.cli_family"}
    assert all(rules[row["ruleIndex"]]["id"] == row["ruleId"] for row in run["results"])


def test_darnit_cli_top_level_commands(tmp_path):
    cli_path = Path(__file__).resolve().parents[3] / "packages/darnit/src/darnit/cli.py"
    directory = tmp_path / "project"
    directory.mkdir()
    (directory / "cli.py").write_bytes(cli_path.read_bytes())
    families = group_by_cli_family(discover_all(tmp_path).entry_points)
    top = next(f for f in families if f.display_name == "darnit")
    assert top.source_root == "project/"
    assert {Path(m.location.file).as_posix() for m in top.members} == {"project/cli.py"}
    assert {m.name for m in top.members} == {
        "audit",
        "config",
        "harness",
        "init",
        "install",
        "list",
        "plan",
        "profiles",
        "run",
        "serve",
        "validate",
    }
    config = next(f for f in families if f.display_name == "darnit config")
    assert {m.name for m in config.members} == {"show", "trust", "migrate"}


def test_binding_order_and_shadowing(tmp_path):
    (tmp_path / "cli.py").write_text(
        dedent("""\
        from argparse import ArgumentParser
        from contextlib import nullcontext

        class Other:
            def add_parser(self, name):
                return name

        p = ArgumentParser()
        s = p.add_subparsers()
        s: object
        s.add_parser(("first"))
        [s.add_parser("shadow") for s in [Other()]]
        [s.add_parser("re" "load") for item in [1]]
        [s, saved] = [Other(), s.add_parser("before")]
        s.add_parser("list")
        p = ArgumentParser()
        s = p.add_subparsers()
        (old, (s,)) = (s, (Other(),))
        s.add_parser("tuple")
        p = ArgumentParser()
        s = p.add_subparsers()
        with nullcontext(Other()) as s:
            s.add_parser("context")
        s.add_parser("after context")
        p = ArgumentParser()
        s = p.add_subparsers()
        for s in [s.add_parser("iterable")]:
            pass
        s = Other()
        s.add_parser("after loop")
    """)
    )
    assert [ep.name for ep in discover_all(tmp_path).entry_points] == ["first", "reload", "before", "iterable"]


def test_chained_calls_and_late_import(tmp_path):
    (tmp_path / "cli.py").write_text(
        dedent("""\
        def build():
            p = ArgumentParser(prog="tool")
            commands = p.add_subparsers()
            if False:
                commands = other
            commands.add_parser("config").add_subparsers().add_parser(name=("show"))
            return p

        from argparse import ArgumentParser
        build()
    """)
    )
    families = group_by_cli_family(discover_all(tmp_path).entry_points)
    assert {f.display_name: [m.name for m in f.members] for f in families} == {
        "tool": ["config"],
        "tool config": ["show"],
    }


def test_assignment_aliases_share_parser_identity(tmp_path):
    (tmp_path / "cli.py").write_text(
        dedent("""\
        from argparse import ArgumentParser
        class Other:
            def add_parser(self, name):
                return name

        parser = ArgumentParser(prog="tool")
        original = parser.add_subparsers()
        commands = original
        commands.add_parser("one")
        original.add_parser("two")
        original = Other()
        original.add_parser("unrelated")
        commands.add_parser("three")
    """)
    )
    (family,) = group_by_cli_family(discover_all(tmp_path).entry_points)
    assert family.display_name == "tool"
    assert [ep.name for ep in family.members] == ["one", "two", "three"]


def test_public_reports_keep_route_warning_and_cli_family(tmp_path):
    directory = tmp_path / "project"
    directory.mkdir()
    (directory / "app.py").write_text(
        dedent("""\
        import argparse
        from flask import Flask
        app = Flask(__name__)
        @app.get("/home")
        def home():
            return "home"

        parser = argparse.ArgumentParser(prog="<tool>")
        commands = parser.add_subparsers()
        commands.add_parser("a|b")
        commands.add_parser(r"dir\\leaf")
        commands.add_parser("<build>")
    """)
    )
    entries = discover_all(tmp_path).entry_points
    assert len(entries) == 4
    assert len({ep.location.file for ep in entries}) == 1
    root = str(tmp_path)
    run = json.loads(generate_threat_model(local_path=root, output_format="sarif"))["runs"][0]
    assert sorted((row["ruleId"], row["level"]) for row in run["results"]) == [
        ("argparse.cli_family", "note"),
        ("python.entry.decorated_route", "warning"),
    ]
    markdown = generate_threat_model(local_path=root)
    assert r"| `dir\leaf` |" in markdown
    summary = json.loads(generate_threat_model(local_path=root, output_format="json"))
    (family,) = [row for row in summary["findings"] if row.get("kind") == "cli_command"]
    assert family["members"][0]["name"] == "a|b"
    context = HandlerContext(local_path=root, owner="", repo="", control_id="OSPS-SA-03.02", mode="plan")
    plan = generate_threat_model_handler({"path": ".project/threatmodel/SUMMARY.md"}, context)
    files = {Path(c["path"]).name: c["content"] for c in plan.evidence["file_changes"]}
    for report in (markdown, files["SUMMARY.md"]):
        assert "#### Family: `<tool>`" in report
        assert r"**Subcommands**: 3 (`a|b`, `dir\leaf`, `<build>`)" in report
        assert r"| `a\|b` |" in report
        assert "| `<build>` |" in report
    assert r"`a\|b`" in files["data-flow.md"]
    assert r"| `dir\leaf` |" in files["data-flow.md"]
    assert family in json.loads(files["raw-findings.json"])["findings"]


@pytest.mark.parametrize(
    ("imports", "expected"),
    [
        ("", ["Tampering"]),
        ("import hashlib", ["Repudiation"]),
        ("import hashlib, http", ["Spoofing", "Information Disclosure"]),
        ("import http, subprocess", ["Elevation of Privilege"]),
    ],
)
def test_cli_import_priority(tmp_path, imports, expected):
    (tmp_path / "cli.py").write_text(
        f"{imports}\nimport argparse\np = argparse.ArgumentParser()\ns = p.add_subparsers()\ns.add_parser('run')\n"
    )
    result = discover_all(tmp_path)
    families = group_by_cli_family(result.entry_points)
    assign_stride_for_cli_families(families, result.cli_file_imports)
    assert families[0].stride_categories == expected
