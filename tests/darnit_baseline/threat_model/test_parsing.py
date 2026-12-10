"""Smoke tests for darnit_baseline.threat_model.parsing.

Each test parses a small snippet and runs a trivial identifier query to
confirm the grammar is loadable and query execution works end-to-end.
These do NOT test discovery logic — that's in test_discovery.py.
"""

from __future__ import annotations

import pytest

from darnit_baseline.threat_model import parsing
from darnit_baseline.threat_model.parsing import (
    SUPPORTED_LANGUAGES,
    detect_language_from_path,
    make_query,
    node_text,
    parse_source,
    run_query,
)


def test_tree_sitter_available() -> None:
    assert parsing.TREE_SITTER_AVAILABLE, "tree-sitter must be importable"


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/tmp/foo.py", "python"),
        ("/tmp/foo.pyi", "python"),
        ("/tmp/foo.js", "javascript"),
        ("/tmp/foo.mjs", "javascript"),
        ("/tmp/foo.ts", "typescript"),
        ("/tmp/foo.tsx", "tsx"),
        ("/tmp/foo.go", "go"),
        ("/tmp/foo.yml", "yaml"),
        ("/tmp/foo.yaml", "yaml"),
        ("/tmp/foo.toml", None),
        ("/tmp/foo.rs", None),
        ("/tmp/no_extension", None),
    ],
)
def test_detect_language_from_path(path: str, expected: str | None) -> None:
    assert detect_language_from_path(path) == expected


def test_supported_languages_is_frozen() -> None:
    assert isinstance(SUPPORTED_LANGUAGES, frozenset)
    assert "python" in SUPPORTED_LANGUAGES
    assert "toml" not in SUPPORTED_LANGUAGES  # FR-005


@pytest.mark.parametrize(
    "language,snippet",
    [
        ("python", b"def foo():\n    return 1\n"),
        ("javascript", b"function foo() { return 1; }\n"),
        # .jsx files are mapped to the javascript grammar; verify the grammar
        # actually handles JSX so detect_language_from_path('.jsx') is correct
        ("javascript", b"const C = () => <div>hi</div>;\n"),
        ("typescript", b"function foo(): number { return 1; }\n"),
        ("tsx", b"const C = () => <div>hi</div>;\n"),
        ("go", b"package main\n\nfunc foo() int { return 1 }\n"),
        ("yaml", b"name: test\non:\n  push:\n    branches: [main]\n"),
    ],
)
def test_parse_and_query_smoke(language: str, snippet: bytes) -> None:
    tree = parse_source(language, snippet)
    assert tree is not None
    assert not tree.root_node.has_error, (
        f"parse of {language} snippet reported errors: "
        f"{tree.root_node.sexp() if hasattr(tree.root_node, 'sexp') else ''}"
    )

    # Each grammar has at least one identifier-like node type. We use a
    # maximally permissive wildcard query that should always match something.
    query = make_query(language, "(_) @any")
    matches = list(run_query(query, tree.root_node))
    assert len(matches) > 0, f"expected at least one capture for {language}"


def test_parse_source_rejects_str() -> None:
    with pytest.raises(TypeError, match="expected bytes"):
        parse_source("python", "def foo(): pass")  # type: ignore[arg-type]


def test_parse_source_recovers_from_syntax_errors() -> None:
    """Tree-sitter must return a tree even for broken input."""

    broken = b"def foo(\n    broken\n\nclass X(\n"
    tree = parse_source("python", broken)
    assert tree is not None
    assert tree.root_node.has_error  # broken file is flagged but queries still work
    query = make_query("python", "(identifier) @id")
    matches = list(run_query(query, tree.root_node))
    # We should still find at least `foo` and `X` identifiers
    assert len(matches) >= 1


def test_unsupported_language_raises() -> None:
    with pytest.raises(ValueError, match="Unsupported language"):
        parse_source("rust", b"fn main() {}")


def test_parser_tree_and_nodes_are_py_tree_sitter_objects() -> None:
    """#268: tree-sitter-language-pack 1.8+ returns its own Parser, Tree and
    Node types from get_parser (root_node is a method, nodes have no type or
    text). The pipeline must get py-tree-sitter objects whichever pack
    release is installed."""
    import tree_sitter as ts

    assert isinstance(parsing.get_tree_sitter_parser("python"), ts.Parser)
    tree = parse_source("python", b"x = 1\n")
    assert isinstance(tree, ts.Tree)
    assert isinstance(tree.root_node, ts.Node)
    assert tree.root_node.type == "module"


class _ForeignLanguage:
    """Stands in for the grammar object tree-sitter-language-pack 1.8.0 and
    1.9.x return: their own binding's Language, not a tree_sitter.Language."""


def test_grammar_from_another_binding_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """#268: a grammar py-tree-sitter cannot use must fail with a message
    that names the cause, not a TypeError from deep inside tree-sitter."""
    monkeypatch.setattr(parsing, "get_language", lambda _name: _ForeignLanguage())

    with pytest.raises(ValueError, match="cannot be used with py-tree-sitter"):
        parsing.get_tree_sitter_parser("python")
    with pytest.raises(ValueError, match="cannot be used with py-tree-sitter"):
        make_query("python", "(identifier) @id")


def test_node_offsets_index_the_bytes_that_were_parsed() -> None:
    """node_text slices the source by node byte offsets, so the source must
    be parsed as the exact bytes given. Parsing decoded text instead shifts
    every offset after a non-ASCII or invalid UTF-8 byte."""
    source = b"s = '\xc3\xa9\xe2\x98\x83'  # \xff\xfe\ndef target():\n    pass\n"

    tree = parse_source("python", source)
    query = make_query("python", "(function_definition name: (identifier) @name)")
    names = [node_text(caps["name"][0], source) for caps in run_query(query, tree.root_node)]

    assert names == ["target"]


def test_make_query_when_tree_sitter_unavailable_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """When tree-sitter or language pack failed to load, make_query must raise ValueError."""
    monkeypatch.setattr(parsing, "TREE_SITTER_AVAILABLE", False)
    with pytest.raises(ValueError, match="tree-sitter unavailable"):
        make_query("python", "(identifier) @id")


def test_make_query_invalid_sexpr_raises() -> None:
    """Syntax errors in query S-expression must raise ValueError."""
    with pytest.raises(ValueError, match="could not compile query"):
        make_query("python", "(invalid_node_syntax [[")

