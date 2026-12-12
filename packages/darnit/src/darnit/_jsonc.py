"""Targeted edits to JSONC objects without reserializing unrelated text."""

import json
import re
from dataclasses import dataclass
from typing import Any

_TOKEN = re.compile(
    r'\s+|//[^\r\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|[{}\[\]:,]|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null'
)


@dataclass
class _Member:
    key: int
    value: int
    end: int
    comma: int | None


def _tokens(text: str) -> list[re.Match[str]]:
    tokens = []
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            raise ValueError("Invalid JSONC token")
        token = match.group()
        if not token.isspace() and not token.startswith(("//", "/*")):
            tokens.append(match)
        position = match.end()
    return tokens


def _value_end(tokens: list[re.Match[str]], start: int) -> int:
    if tokens[start].group() not in ("{", "["):
        return start + 1
    stack = []
    for index in range(start, len(tokens)):
        token = tokens[index].group()
        if token in ("{", "["):
            stack.append(token)
        elif token in ("}", "]"):
            if not stack or stack.pop() != ("{" if token == "}" else "["):
                raise ValueError("Unbalanced JSONC object")
            if not stack:
                return index + 1
    raise ValueError("Unterminated JSONC object")


def _members(tokens: list[re.Match[str]], start: int) -> tuple[dict[str, _Member], int]:
    if tokens[start].group() != "{":
        raise ValueError("Expected a JSONC object")
    members = {}
    index = start + 1
    while tokens[index].group() != "}":
        key = json.loads(tokens[index].group())
        if key in members:
            raise ValueError("Cannot safely edit duplicate JSONC properties")
        if tokens[index + 1].group() != ":":
            raise ValueError("Expected a JSONC property")
        end = _value_end(tokens, index + 2)
        comma = end if tokens[end].group() == "," else None
        members[key] = _Member(index, index + 2, end, comma)
        index = end + 1 if comma is not None else end
    return members, index


def _edit(text: str, path: tuple[str, ...], value: Any, *, remove: bool = False) -> str:
    tokens = _tokens(text)
    start = 0
    for depth, key in enumerate(path):
        members, closing = _members(tokens, start)
        member = members.get(key)
        if depth < len(path) - 1 and member is not None:
            start = member.value
            continue
        if remove:
            if member is None:
                return text
            # Delete syntax tokens only, retaining comments even within a legacy value.
            end = member.end + (member.comma is not None)
            deletions = [(tokens[i].start(), tokens[i].end()) for i in range(member.key, end)]
            if member.comma is None:
                previous = list(members.values())
                position = previous.index(member)
                if position:
                    comma = previous[position - 1].comma
                    if comma is not None:
                        deletions.append((tokens[comma].start(), tokens[comma].end()))
            for left, right in sorted(deletions, reverse=True):
                text = text[:left] + text[right:]
            return text
        for parent in reversed(path[depth + 1 :]):
            value = {parent: value}
        rendered = json.dumps(value, ensure_ascii=False)
        if member is not None:
            return text[: tokens[member.value].start()] + rendered + text[tokens[member.end - 1].end() :]

        newline = "\r\n" if "\r\n" in text else "\n"
        close = tokens[closing].start()
        line_start = text.rfind("\n", 0, close) + 1
        closing_indent = text[line_start:close]
        if closing_indent.strip():
            closing_indent = ""
            insertion = close
            prefix = newline
        else:
            insertion = line_start
            prefix = ""
        indent = closing_indent + "  "
        if members:
            first = tokens[next(iter(members.values())).key].start()
            candidate = text[text.rfind("\n", 0, first) + 1 : first]
            if not candidate.strip():
                indent = candidate
        addition = prefix + indent + json.dumps(key) + ": " + rendered + newline
        text = text[:insertion] + addition + text[insertion:]
        if members:
            last = list(members.values())[-1]
            if last.comma is None:
                end = tokens[last.end - 1].end()
                text = text[:end] + "," + text[end:]
        return text
    raise ValueError("Empty JSONC edit path")


def replace_opencode_entry(text: str, entry: dict[str, Any]) -> str:
    """Migrate the legacy entry and update only mcp.servers.darnit."""
    text = _edit(text, ("mcp", "darnit"), None, remove=True)
    return _edit(text, ("mcp", "servers", "darnit"), entry)
