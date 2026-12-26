"""A composite gets the ``[templates]`` and ``[context]`` its controls refer to (feature 013, FR-019)."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest
import yaml

from darnit.config.context_keys import value_digest
from darnit.config.context_resolve import Standing, resolve_context
from darnit.config.context_storage import framework_definitions
from darnit.config.merger import _parse_framework_only, load_framework_config
from darnit.core.composition import (
    CompositionDefinitionConflictError,
    CompositionError,
    resolve_composition,
)
from darnit.core.registry import get_plugin_registry
from darnit.remediation.executor import RemediationExecutor


def _control(cid: str, template: str = "contact") -> str:
    return f"""
[controls."{cid}"]
name = "{cid}"
description = "{cid}.md exists"
tags = {{ level = 1 }}
[[controls."{cid}".passes]]
handler = "file_exists"
files = ["{cid}.md"]
[[controls."{cid}".remediation.handlers]]
handler = "file_create"
path = "{cid}.md"
template = "{template}"
"""


def _template(name: str, content: str) -> str:
    return f'\n[templates.{name}]\ncontent = "{content}"\n'


def _question(key: str, prompt: str = "Pager?", extra: str = "") -> str:
    return f'\n[context.{key}]\ntype = "boolean"\nprompt = "{prompt}"\n{extra}\n'


def _compose(*sources: str) -> str:
    return "".join(f'\n[[compose]]\nsource = "{s}"\ninclude_all = true\n' for s in sources)


class _Plugins:
    """Frameworks on disk, each in its own folder like installed packages."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def add(self, slug: str, body: str, head: str = "", files: dict[str, bytes] | None = None) -> None:
        folder = self.root / slug
        folder.mkdir()
        metadata = f'[metadata]\nname = "{slug}"\ndisplay_name = "{slug}"\nversion = "1.0.0"\n'
        (folder / f"{slug}.toml").write_text(head + metadata + body, encoding="utf-8")
        for name, data in (files or {}).items():
            (folder / name).write_bytes(data)

    def parse(self, slug: str):
        path = self.root / slug / f"{slug}.toml"
        return _parse_framework_only(path) if path.exists() else None

    def resolve(self, slug: str):
        return resolve_composition(self.parse(slug), source_loader=self.parse)


@pytest.fixture
def plugins(tmp_path: Path) -> _Plugins:
    return _Plugins(tmp_path)


@pytest.fixture
def registered_plugins(plugins, monkeypatch):
    """Use the production loader with the test plugins in place of installed ones."""

    def lookup(slug):
        return plugins.root / slug / f"{slug}.toml"

    monkeypatch.setattr(get_plugin_registry(), "get_framework_path", lookup)
    return plugins


def _apply(framework, control_id: str, repo: Path) -> str | None:
    """Run the control's remediation as darnit does and return what it wrote."""
    repo.mkdir()
    RemediationExecutor(
        local_path=str(repo),
        templates=framework.templates,
        framework_path=framework._source_path,
    ).execute(control_id, framework.controls[control_id].remediation, dry_run=False)
    written = repo / f"{control_id}.md"
    return written.read_text(encoding="utf-8") if written.exists() else None


@pytest.mark.unit
def test_remediation_of_a_composed_control_writes_the_source_template(plugins, tmp_path):
    plugins.add("src", _template("contact", "from src") + _control("SEC"))
    plugins.add("org", _compose("src"))

    assert _apply(plugins.resolve("org"), "SEC", tmp_path / "repo").startswith("from src")


@pytest.mark.unit
def test_source_file_template_is_read_from_the_source_folder(plugins, tmp_path):
    plugins.add(
        "src",
        '\n[templates.contact]\nfile = "contact.md"\n' + _control("SEC"),
        files={"contact.md": b"from src file"},
    )
    plugins.add("org", _compose("src"), files={"contact.md": b"unrelated file beside the composite"})

    assert _apply(plugins.resolve("org"), "SEC", tmp_path / "repo").startswith("from src file")


@pytest.mark.unit
def test_reload_picks_up_a_nested_control_edit_with_the_same_mtime(registered_plugins, tmp_path):
    registered_plugins.add("leaf", _control("SEC"))
    registered_plugins.add("mid", _compose("leaf"))
    registered_plugins.add("top", _compose("mid"))
    top = tmp_path / "top/top.toml"
    leaf = tmp_path / "leaf/leaf.toml"
    before = load_framework_config(top)
    assert before.controls["SEC"].passes[0].files == ["SEC.md"]

    stat = leaf.stat()
    leaf.write_bytes(leaf.read_bytes().replace(b'files = ["SEC.md"]', b'files = ["DOC.md"]'))
    os.utime(leaf, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    assert load_framework_config(top).controls["SEC"].passes[0].files == ["DOC.md"]
    assert before.controls["SEC"].passes[0].files == ["SEC.md"]


@pytest.mark.unit
def test_reload_picks_up_a_source_template_edit_without_toml_changes(registered_plugins, tmp_path):
    registered_plugins.add(
        "src", '\n[templates.contact]\nfile = "contact.md"\n' + _control("SEC"), files={"contact.md": b"one"}
    )
    registered_plugins.add("org", _compose("src"))
    org = tmp_path / "org/org.toml"
    assert _apply(load_framework_config(org), "SEC", tmp_path / "first").startswith("one")

    template = tmp_path / "src/contact.md"
    stat = template.stat()
    template.write_bytes(b"two")
    os.utime(template, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    assert _apply(load_framework_config(org), "SEC", tmp_path / "second").startswith("two")


@pytest.mark.unit
def test_reload_rejects_a_missing_source(registered_plugins, tmp_path):
    registered_plugins.add("src", _control("SEC"))
    registered_plugins.add("org", _compose("src"))
    org = tmp_path / "org/org.toml"
    assert "SEC" in load_framework_config(org).controls

    (tmp_path / "src/src.toml").unlink()

    with pytest.raises(FileNotFoundError, match=r"src\.toml"):
        load_framework_config(org)


@pytest.mark.unit
def test_context_questions_come_with_the_controls(plugins):
    plugins.add("src", _question("has_pager") + _control("SEC"))
    plugins.add("org", _compose("src"))

    assert plugins.resolve("org").context.definitions["has_pager"].prompt == "Pager?"


@pytest.mark.unit
def test_composite_of_a_composite_keeps_definitions(plugins, tmp_path):
    plugins.add("leaf", _template("contact", "from leaf") + _question("has_pager") + _control("SEC"))
    plugins.add(
        "mid",
        _compose("leaf") + '\n[templates.own]\nfile = "own.md"\n' + _control("MID", "own"),
        files={"own.md": b"from mid file"},
    )
    plugins.add("top", _compose("mid"))
    top = plugins.resolve("top")

    assert "has_pager" in top.context.definitions
    assert _apply(top, "SEC", tmp_path / "a").startswith("from leaf")
    assert _apply(top, "MID", tmp_path / "b").startswith("from mid file")


@pytest.mark.unit
def test_composite_definitions_replace_the_sources_and_say_so(plugins, caplog):
    plugins.add("src", _template("contact", "from src") + _question("has_pager") + _control("SEC"))
    plugins.add("org", _compose("src") + _template("contact", "from org") + _question("has_pager", "Ours?"))

    with caplog.at_level(logging.INFO, logger="darnit.core.composition"):
        result = plugins.resolve("org")

    assert result.templates["contact"].content == "from org"
    assert result.context.definitions["has_pager"].prompt == "Ours?"
    assert "[templates.contact] replaces the one from src" in caplog.text
    assert "[context.has_pager] replaces the one from src" in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize(
    ("name", "first", "second"),
    [
        ("templates.contact", _template("contact", "one"), _template("contact", "two")),
        ("context.has_pager", _question("has_pager", "One?"), _question("has_pager", "Two?")),
    ],
    ids=["template", "question"],
)
def test_sources_that_disagree_are_refused_unless_conflicts_are_allowed(plugins, name, first, second):
    plugins.add("one", first + _control("ONE"))
    plugins.add("two", second + _control("TWO"))
    plugins.add("strict", _compose("one", "two"))
    plugins.add("lenient", _compose("one", "two"), head="allow_conflicts = true\n")

    with pytest.raises(CompositionDefinitionConflictError, match=rf"\[{name}\].*'one'.*'two'"):
        plugins.resolve("strict")

    result = plugins.resolve("lenient")
    later = plugins.parse("two")
    table, key = name.split(".")
    if table == "templates":
        assert result.templates[key].content == later.templates[key].content
    else:
        assert result.context.definitions[key].prompt == later.context.definitions[key].prompt


@pytest.mark.unit
def test_questions_that_differ_only_in_wording_load_and_combine_affects(plugins):
    plugins.add("one", _question("has_pager", extra='hint = "a"\naffects = ["ONE"]') + _control("ONE"))
    plugins.add("two", _question("has_pager", extra='hint = "b"\naffects = ["TWO"]') + _control("TWO"))
    plugins.add("org", _compose("one", "two"))

    assert plugins.resolve("org").context.definitions["has_pager"].affects == ["ONE", "TWO"]


@pytest.mark.unit
def test_source_with_no_selected_control_contributes_nothing(plugins):
    plugins.add("one", _template("contact", "one") + _control("ONE"))
    plugins.add("two", _template("contact", "two") + _question("has_pager") + _control("TWO"))
    plugins.add("org", _compose("one", "two") + 'exclude_controls = ["TWO"]\n')
    result = plugins.resolve("org")

    assert result.templates["contact"].content == "one"
    assert result.context.definitions == {}


@pytest.mark.unit
def test_composed_controls_keep_the_source_order(plugins):
    ids = [f"C{n:02d}" for n in range(30)]
    plugins.add("src", "".join(_control(cid) for cid in ids))
    plugins.add("org", _compose("src"))

    assert list(plugins.resolve("org").controls) == ids


@pytest.mark.unit
def test_source_template_that_cannot_be_read_names_source_and_file(plugins):
    plugins.add(
        "src",
        '\n[templates.contact]\nfile = "bad.md"\n' + _control("SEC"),
        files={"bad.md": b"\xff\xfe\x00x"},
    )
    plugins.add("org", _compose("src"))

    with pytest.raises(CompositionError, match="src.*templates.contact.*bad.md"):
        plugins.resolve("org")


@pytest.mark.unit
def test_confirmed_answer_is_read_for_a_composed_question(plugins, tmp_path):
    plugins.add("src", _question("has_pager") + _control("SEC"))
    plugins.add("org", _compose("src"))
    repo = tmp_path / "repo"
    (repo / ".project").mkdir(parents=True)
    record = {
        "value_digest": value_digest("has_pager", False),
        "confirmed_by": "alice",
        "confirmed_at": "2026-09-01T00:00:00Z",
        "last_validated": "2026-09-01T00:00:00Z",
    }
    (repo / ".project" / "darnit.yaml").write_text(
        yaml.safe_dump({"context": {"has_pager": False}, "confirmations": {"has_pager": record}}),
        encoding="utf-8",
    )

    answer = resolve_context(str(repo), framework_definitions(plugins.resolve("org")), detect=False).values["has_pager"]

    assert (answer.standing, answer.value) == (Standing.CONFIRMED, False)


@pytest.mark.unit
def test_identical_definitions_from_two_sources_load(plugins):
    shared = _template("contact", "same") + _question("has_pager")
    plugins.add("one", shared + _control("ONE"))
    plugins.add("two", shared + _control("TWO"))
    plugins.add("org", _compose("one", "two"))

    assert plugins.resolve("org").templates["contact"].content == "same"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("first", "second"),
    [
        ('type = "boolean"', 'type = "string"'),
        ('type = "boolean"', 'type = "boolean"\nauto_detect = true'),
        ('type = "boolean"', 'type = "boolean"\nvalidity_days = 30'),
    ],
    ids=["type", "auto_detect", "validity_days"],
)
def test_questions_that_behave_differently_are_refused(plugins, first, second):
    for slug, fields in (("one", first), ("two", second)):
        question = f'\n[context.has_pager]\nprompt = "Pager?"\n{fields}\n'
        plugins.add(slug, question + _control(slug.upper()))
    plugins.add("org", _compose("one", "two"))

    with pytest.raises(CompositionDefinitionConflictError, match=r"context\.has_pager"):
        plugins.resolve("org")
