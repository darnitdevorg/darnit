# SPDX-License-Identifier: Apache-2.0
"""Discover commands declared with Click decorators in one Python file."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from typing import Any, NamedTuple

from .parsing import node_text, run_query
from .queries.python import CLICK_COMMAND


def _command_name(call: Any, function: str, source: bytes) -> str | None:
    """Honor literal names and use Click 8.2's naming rule when omitted."""
    args = call.child_by_field_name("arguments")
    explicit = None
    unpacked = False
    for arg in args.named_children if args else ():
        if arg.type == "comment":
            continue
        if arg.type in ("list_splat", "dictionary_splat"):
            unpacked = True
        elif arg.type == "keyword_argument":
            if node_text(arg.child_by_field_name("name"), source) == "name":
                explicit = arg.child_by_field_name("value")
                break
        elif not unpacked:
            explicit = arg
            break
    if explicit is None and unpacked:
        return None
    if explicit is not None and explicit.type != "none":
        if explicit.type not in ("string", "concatenated_string"):
            return None
        try:
            value = ast.literal_eval(node_text(explicit, source))
        except (SyntaxError, ValueError):
            return None
        return value if isinstance(value, str) and value else None

    name = function.lower().replace("_", "-")
    stem, separator, suffix = name.rpartition("-")
    return stem if separator and suffix in {"command", "cmd", "group", "grp"} else name


class _Group(NamedTuple):
    name: str
    decorator: Any


_Bindings = dict[str, str | _Group]


def _record_import(node: Any, source: bytes, names: _Bindings) -> None:
    module = node.child_by_field_name("module_name")
    for item in node.children_by_field_name("name"):
        symbol = node_text(item.child_by_field_name("name") or item, source)
        alias = item.child_by_field_name("alias")
        local = node_text(alias, source) if alias else symbol.split(".")[0]
        if module is not None:
            symbol = f"{node_text(module, source)}.{symbol}"
        elif alias is None:
            symbol = local
        names.pop(local, None)
        if symbol in ("click", "click.command", "click.group"):
            names[local] = symbol


def iter_click_commands(root: Any, source: bytes) -> Iterator[tuple[str, Any, _Group | None]]:
    """Resolve direct decorators against imports and preceding group declarations."""
    candidates = {match["decorator"][0] for match in run_query(CLICK_COMMAND, root)}
    if not candidates:
        return

    def visit(node: Any, names: _Bindings) -> Iterator[tuple[str, Any, _Group | None]]:
        if node.type in ("import_statement", "import_from_statement"):
            _record_import(node, source, names)
        elif node.type == "assignment":
            target = node.child_by_field_name("left")
            if target is not None and target.type == "identifier" and node.child_by_field_name("right"):
                names.pop(node_text(target, source), None)
        elif node.type in ("decorated_definition", "function_definition", "class_definition"):
            definition = node.child_by_field_name("definition") or node
            function = node_text(definition.child_by_field_name("name"), source)
            group = None
            for decorator in node.named_children:
                if decorator not in candidates:
                    continue
                call = decorator.named_children[0]
                target = call.child_by_field_name("function") or call
                parent = None
                if target.type == "attribute":
                    receiver = names.get(node_text(target.child_by_field_name("object"), source))
                    method = node_text(target.child_by_field_name("attribute"), source)
                    if isinstance(receiver, _Group) and method == "command":
                        parent = receiver
                    elif receiver != "click":
                        continue
                    symbol = f"click.{method}"
                else:
                    symbol = names.get(node_text(target, source))
                if symbol not in ("click.command", "click.group"):
                    continue
                name = _command_name(call, function, source)
                if not name:
                    continue
                if symbol == "click.group":
                    group = _Group(name, decorator)
                else:
                    yield name, decorator, parent

            names.pop(function, None)
            if group:
                names[function] = group
            local = names.copy()
            params = definition.child_by_field_name("parameters")
            for param in params.named_children if params else ():
                target = param.child_by_field_name("name") or param
                while target.type != "identifier" and target.named_children:
                    target = target.named_children[0]
                local.pop(node_text(target, source), None)
            body = definition.child_by_field_name("body")
            if body is not None:
                yield from visit(body, local)
        elif node.type in ("module", "block", "expression_statement") or node.type.endswith(("_statement", "_clause")):
            # Follow statement suites, including optional imports inside try blocks.
            for child in node.named_children:
                yield from visit(child, names)

    yield from visit(root, {})
