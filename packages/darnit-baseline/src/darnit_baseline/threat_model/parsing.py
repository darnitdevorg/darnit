"""Tree-sitter wrappers and query execution helpers.

This module isolates every interaction with the tree-sitter 0.25 API so the
rest of the discovery pipeline stays ergonomic. Queries are constructed as
module-level constants in `queries/<language>.py` and re-used across files.

Thread-safety notes:

* ``tree_sitter.Language`` is thread-safe and can be shared.
* ``tree_sitter.Parser`` is NOT thread-safe. Create one per worker.
* ``tree_sitter.QueryCursor`` is NOT thread-safe. Create one per call.

Error recovery:

Tree-sitter never raises on malformed input; ``parser.parse()`` returns a tree
with ``ERROR`` / ``MISSING`` nodes and queries still work on recoverable parts.
The wrappers below never wrap ``parse()`` in a ``try`` block.

Language pack compatibility (#268):

``tree-sitter-language-pack`` is used only for its grammars (``get_language``).
Parsing and queries always go through py-tree-sitter's own ``Parser``,
``Query`` and ``QueryCursor``, so every tree and node is a ``tree_sitter``
object whichever pack release is installed. The pack's own ``get_parser``
returns a different binding in 1.8+ (``root_node`` and ``start_byte`` are
methods, nodes have no ``type`` or ``text``, and py-tree-sitter queries reject
them) and is gone in 2.x, so it is not used. Releases whose ``get_language``
does not return a ``tree_sitter.Language`` (1.8.0, 1.9.x) are refused with
an explicit error rather than producing an empty model.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

_IMPORT_FAILURE: str = ""
try:
    import tree_sitter as ts
    from tree_sitter_language_pack import get_language

    TREE_SITTER_AVAILABLE = True
except Exception as _import_error:  # pragma: no cover — dependency is required in pyproject.toml
    TREE_SITTER_AVAILABLE = False
    ts = None  # type: ignore[assignment]
    # Keep the real cause. A release that installs without an importable module
    # (tree-sitter-language-pack 1.6.3, #573) or fails to load/download parsers (#716).
    _IMPORT_FAILURE = f"tree-sitter-language-pack could not be loaded: {_import_error}"

    def get_language(name: str) -> Any:  # type: ignore[misc]
        raise RuntimeError(_IMPORT_FAILURE)


logger = logging.getLogger("darnit_baseline.threat_model.parsing")


# ---------------------------------------------------------------------------
# Supported languages
# ---------------------------------------------------------------------------


#: Languages the discovery pipeline understands structurally. TOML is not in
#: this list — see FR-005 in spec.md.
SUPPORTED_LANGUAGES: frozenset[str] = frozenset(
    {"python", "javascript", "typescript", "tsx", "go", "yaml"}
)


#: Map file extensions to the tree-sitter grammar name. Every entry here must
#: resolve via ``get_language`` in ``tree-sitter-language-pack``.
_EXTENSION_TO_LANGUAGE: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".yml": "yaml",
    ".yaml": "yaml",
}


def detect_language_from_path(path: str | Path) -> str | None:
    """Return the tree-sitter grammar name for a file path, or None.

    Unknown extensions return None; callers should skip such files silently
    (they count toward `FileScanStats.total_files_seen` but not
    `in_scope_files`).
    """

    suffix = Path(path).suffix.lower()
    return _EXTENSION_TO_LANGUAGE.get(suffix)


# ---------------------------------------------------------------------------
# Parser / query helpers
# ---------------------------------------------------------------------------


def _get_ts_language(language_name: str) -> Any:
    """Return the grammar for ``language_name`` as a ``tree_sitter.Language``.

    Raises ValueError when the installed language pack returns a grammar
    object from its own binding, which py-tree-sitter cannot use (#268).
    """

    language = get_language(language_name)
    if not isinstance(language, ts.Language):
        kind = f"{type(language).__module__}.{type(language).__qualname__}"
        raise ValueError(
            f"tree-sitter-language-pack returned a {kind} for {language_name!r}, "
            "not a tree_sitter.Language; this release cannot be used with "
            "py-tree-sitter (see darnit #268)"
        )
    return language


def get_tree_sitter_parser(language_name: str) -> Any:
    """Return a ready-to-use ``tree_sitter.Parser`` for the given language.

    Builds py-tree-sitter's own ``Parser`` from the language pack's grammar
    (see the module docstring), in one place so caching / pooling can be
    introduced without touching call sites.
    """

    if language_name not in SUPPORTED_LANGUAGES:
        raise ValueError(
            f"Unsupported language: {language_name!r}. "
            f"Supported: {sorted(SUPPORTED_LANGUAGES)}"
        )
    if not TREE_SITTER_AVAILABLE or ts is None:
        raise ValueError(f"tree-sitter unavailable: {_IMPORT_FAILURE}")
    try:
        return ts.Parser(_get_ts_language(language_name))
    except Exception as e:
        raise ValueError(f"could not obtain parser for {language_name}: {e}") from e


def parse_source(language_name: str, content: bytes) -> Any:
    """Parse source bytes into a tree-sitter Tree.

    Never raises on malformed input; tree-sitter recovers and returns a tree
    with ``ERROR`` nodes for the broken portions. Callers can inspect
    ``tree.root_node.has_error`` for diagnostic logging but the remaining
    captures are still valid.

    The content is parsed as the exact bytes given, so node byte offsets
    index ``content`` directly (``node_text`` relies on this). Bytes that
    are not valid UTF-8 are parsed as-is; tree-sitter does not reject them.
    """

    if not isinstance(content, (bytes, bytearray)):
        raise TypeError(
            f"parse_source expected bytes, got {type(content).__name__}"
        )
    parser = get_tree_sitter_parser(language_name)
    tree = parser.parse(bytes(content))
    if tree.root_node.has_error:
        logger.debug(
            "tree-sitter reported parse errors for %s (recoverable)", language_name
        )
    return tree


def make_query(language_name: str, sexpr: str) -> Any:
    """Compile an S-expression query against the grammar for the given language.

    Queries should be constructed once at module load time and cached as
    module-level constants; query construction is significantly more expensive
    than execution.
    """

    if language_name not in SUPPORTED_LANGUAGES:
        raise ValueError(
            f"Unsupported language: {language_name!r}. "
            f"Supported: {sorted(SUPPORTED_LANGUAGES)}"
        )
    if not TREE_SITTER_AVAILABLE or ts is None:
        raise ValueError(f"tree-sitter unavailable: {_IMPORT_FAILURE}")
    try:
        language = _get_ts_language(language_name)
        return ts.Query(language, sexpr)
    except Exception as e:
        raise ValueError(f"could not compile query for {language_name}: {e}") from e


def run_query(query: Any, root_node: Any) -> Iterator[dict[str, list[Any]]]:
    """Execute a compiled query and yield one capture dict per match.

    Each yielded dict maps capture names to lists of ``tree_sitter.Node``.
    Note that every capture name maps to a *list* even when only one node
    matched — always index ``[0]`` or iterate.
    """

    cursor = ts.QueryCursor(query)
    for _pattern_index, captures in cursor.matches(root_node):
        yield captures


def node_text(node: Any, source: bytes) -> str:
    """Return the UTF-8 decoded text of a tree-sitter node.

    Handles the common failure mode where callers pass a ``str`` source by
    decoding lazily via ``node.text`` when the source is not available.
    """

    if source is not None:
        return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
    return node.text.decode("utf-8", errors="replace")


__all__ = [
    "SUPPORTED_LANGUAGES",
    "detect_language_from_path",
    "get_tree_sitter_parser",
    "parse_source",
    "make_query",
    "run_query",
    "node_text",
    "TREE_SITTER_AVAILABLE",
]
