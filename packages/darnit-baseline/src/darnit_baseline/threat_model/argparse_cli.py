# SPDX-License-Identifier: Apache-2.0
"""Resolve literal argparse registrations without importing the audited project."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .parsing import node_text, run_query
from .queries.python import ARGPARSE_COMMAND


@dataclass(frozen=True)
class _Binding:
    kind: str
    node: Any
    name: str = ""


def _unwrap(node: Any) -> Any:
    while node is not None and node.type == "parenthesized_expression":
        values = [child for child in node.named_children if child.type != "comment"]
        if len(values) != 1:
            break
        node = values[0]
    return node


def _literal_argument(call: Any, keyword: str, source: bytes, *, positional: bool = False) -> str | None:
    args = call.child_by_field_name("arguments")
    for index, arg in enumerate(n for n in args.named_children if n.type != "comment"):
        if arg.type == "keyword_argument":
            if node_text(arg.child_by_field_name("name"), source) != keyword:
                continue
            arg = arg.child_by_field_name("value")
        elif not (positional and index == 0):
            continue
        arg = _unwrap(arg)
        if arg is not None and arg.type in ("string", "concatenated_string"):
            try:
                value = ast.literal_eval("(" + node_text(arg, source) + "\n)")
            except (SyntaxError, ValueError):
                return None
            return value if isinstance(value, str) and value else None
        return None
    return None


def _import_names(node: Any, source: bytes) -> Iterator[tuple[str, _Binding | None]]:
    module = node.child_by_field_name("module_name")
    for item in node.children_by_field_name("name"):
        name = node_text(item.child_by_field_name("name") or item, source)
        alias = item.child_by_field_name("alias")
        local = node_text(alias, source) if alias else name.split(".")[0]
        kind = None
        if module is None and name == "argparse":
            kind = "module"
        elif module is not None and node_text(module, source) == "argparse" and name == "ArgumentParser":
            kind = "constructor"
        yield local, _Binding(kind, node) if kind else None


def _parameter_names(params: Any, source: bytes) -> Iterator[str]:
    for param in params.named_children:
        # Strip annotations, defaults and * / ** from the binding position.
        while param.type != "identifier" and param.named_child_count:
            param = param.child_by_field_name("name") or param.named_children[0]
        if param.type == "identifier":
            yield node_text(param, source)


_Bindings = dict[str, _Binding | None]
_COMPREHENSIONS = {"list_comprehension", "set_comprehension", "dictionary_comprehension", "generator_expression"}


def _clear_target(target: Any, names: _Bindings, source: bytes) -> None:
    """Invalidate only binding positions. Assigning obj.attr or items[i] keeps the receiver."""
    if target is None:
        return
    if target.type == "identifier":
        names[node_text(target, source)] = None
    elif target.type in (
        "pattern_list",
        "tuple_pattern",
        "list_pattern",
        "list_splat_pattern",
        "as_pattern_target",
        "expression_list",
        "tuple",
        "list",
        "parenthesized_expression",
    ):
        for child in target.named_children:
            _clear_target(child, names, source)


def _imports(names: _Bindings) -> _Bindings:
    return {key: value for key, value in names.items() if value and value.kind in ("module", "constructor")}


class _Discovery:
    def __init__(self, source: bytes, relpath: str, registrations: set[Any]):
        self.source = source
        self.program = Path(relpath).stem
        self.registrations = registrations
        self.command_scopes = set()
        for registration in registrations:
            ancestor = registration.parent
            while ancestor is not None:
                if ancestor.type in ("function_definition", "class_definition", "lambda"):
                    self.command_scopes.add(ancestor)
                ancestor = ancestor.parent
        self.commands: list[tuple[str, Any, _Binding]] = []
        self.functions: list[tuple[Any, _Bindings, _Bindings, set[str]]] = []

    def scan(self, root: Any) -> None:
        self.visit(root, {})
        # Use the imports visible at definition and allow later imports for
        # previously unbound names. Static discovery does not infer call order.
        for function, outer, at_definition, unresolved in self.functions:
            local = at_definition.copy()
            local.update(_imports({name: outer.get(name) for name in unresolved}))
            params = function.child_by_field_name("parameters")
            if params is not None:
                for name in _parameter_names(params, self.source):
                    local[name] = None
            self.visit(function.child_by_field_name("body"), local)

    def visit(self, node: Any, names: _Bindings, class_outer: _Bindings | None = None) -> _Binding | None:
        node = _unwrap(node)
        if node is None:
            return None
        kind = node.type
        if kind == "identifier":
            return names.get(node_text(node, self.source))
        if kind in ("import_statement", "import_from_statement"):
            names.update(_import_names(node, self.source))
        elif kind in ("function_definition", "class_definition", "lambda"):
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                _clear_target(name_node, names, self.source)
            if node not in self.command_scopes:
                return None
            # Methods skip the class namespace when looking up free names.
            outer = names if class_outer is None else class_outer
            if kind == "class_definition":
                self.visit(node.child_by_field_name("body"), _imports(names), outer)
            else:
                # Keep only free-name candidates mentioned in this builder.
                # The rest of the enclosing namespace can grow independently.
                body = node.child_by_field_name("body")
                mentioned = set()
                pending = [body] if body is not None else []
                while pending:
                    child = pending.pop()
                    if child.type == "identifier":
                        mentioned.add(node_text(child, self.source))
                    else:
                        pending.extend(child.named_children)
                visible = _imports({name: outer.get(name) for name in mentioned})
                self.functions.append((node, outer, visible, {name for name in mentioned if name not in outer}))
        elif kind in ("assignment", "augmented_assignment", "named_expression"):
            target = node.child_by_field_name("left") or node.child_by_field_name("name")
            value = node.child_by_field_name("right") or node.child_by_field_name("value")
            if value is None or target is None:
                return None  # An annotation alone does not replace a binding.
            binding = self.visit(value, names)
            _clear_target(target, names, self.source)
            if kind != "augmented_assignment" and target.type == "identifier" and binding:
                names[node_text(target, self.source)] = binding
            return binding
        elif kind == "as_pattern":
            for child in node.named_children:
                if child == node.child_by_field_name("alias"):
                    _clear_target(child, names, self.source)
                else:
                    self.visit(child, names)
        elif kind == "delete_statement":
            for target in node.named_children:
                _clear_target(target, names, self.source)
        elif kind in ("for_statement", "for_in_clause"):
            for value in node.children_by_field_name("right"):
                self.visit(value, names)
            _clear_target(node.child_by_field_name("left"), names, self.source)
            self.visit(node.child_by_field_name("body"), names, class_outer)
            self.visit(node.child_by_field_name("alternative"), names, class_outer)
        elif kind in _COMPREHENSIONS:
            local = names.copy()
            body = node.child_by_field_name("body")
            for child in node.named_children:
                if child != body:
                    self.visit(child, local)
            self.visit(body, local)
        elif kind == "if_statement":
            self.visit_branches(node, names, class_outer)
        elif kind == "call":
            return self.call(node, names)
        else:
            for child in node.named_children:
                self.visit(child, names, class_outer)
        return None

    def visit_branches(self, node: Any, names: _Bindings, class_outer: _Bindings | None) -> None:
        # An assignment in one branch must not supply a receiver to its sibling.
        branches = []
        for branch in (node, *node.children_by_field_name("alternative")):
            if branch.type == "else_clause":
                self.visit(branch, names, class_outer)
                break
            condition = _unwrap(branch.child_by_field_name("condition"))
            self.visit(condition, names)
            if condition is not None and condition.type == "false":
                continue
            if condition is not None and condition.type == "true":
                self.visit(branch.child_by_field_name("consequence"), names, class_outer)
                break
            local = names.copy()
            self.visit(branch.child_by_field_name("consequence"), local, class_outer)
            branches.append(local)
        for key in list(names):
            if any(branch.get(key) != names[key] for branch in branches):
                names[key] = None

    def call(self, node: Any, names: _Bindings) -> _Binding | None:
        func = _unwrap(node.child_by_field_name("function"))
        if func is None:
            return None
        receiver = _unwrap(func.child_by_field_name("object")) if func.type == "attribute" else func
        if receiver is None:
            return None
        ref = self.visit(receiver, names)
        self.visit(node.child_by_field_name("arguments"), names)
        if ref is None:
            return None
        attr = func.child_by_field_name("attribute")
        method = node_text(attr, self.source) if attr else None
        if (ref.kind == "module" and method == "ArgumentParser") or (ref.kind == "constructor" and method is None):
            prog = _literal_argument(node, "prog", self.source, positional=True)
            return _Binding("parser", node, prog or self.program)
        if ref.kind == "parser" and method == "add_subparsers":
            return _Binding("group", ref.node, ref.name)
        if ref.kind == "group" and node in self.registrations:
            command = _literal_argument(node, "name", self.source, positional=True)
            if command:
                self.commands.append((command, node, ref))
                return _Binding("parser", node, f"{ref.name} {command}")
        return None


def iter_argparse_commands(root: Any, source: bytes, relpath: str) -> Iterator[tuple[str, Any, _Binding]]:
    """Yield literal command names, registration calls and declaring parsers in source order."""
    registrations = {match["command"][0] for match in run_query(ARGPARSE_COMMAND, root)}
    if registrations:
        discovery = _Discovery(source, relpath, registrations)
        discovery.scan(root)
        yield from sorted(discovery.commands, key=lambda item: item[1].end_byte)
