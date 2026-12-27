"""Classify how firmly a container build file pins its base images (issue #431).

This module takes text and returns a classification. It performs no file
discovery, constructs no ``HandlerResult``, and decides no verdict -- mapping a
classification to PASS or WARN belongs to the handler. Same boundary as
``requirements_pins`` from feature 037, for the same reason: the edge-case table
is worth testing as a pure function.

See specs/038-repro-false-pass/contracts/build-env-pinning.md.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum


class PinKind(str, Enum):
    """How firmly one ``FROM`` line identifies its image."""

    DIGEST = "digest"
    SCRATCH = "scratch"
    STAGE_REF = "stage_ref"
    TAG = "tag"
    INDETERMINATE = "indeterminate"


#: Kinds that do not weaken the build environment. A digest is immutable,
#: `scratch` is the empty image, and a stage reference is not an image at all.
_ACCEPTABLE: frozenset[PinKind] = frozenset({PinKind.DIGEST, PinKind.SCRATCH, PinKind.STAGE_REF})
ACCEPTABLE_PINS = _ACCEPTABLE


class ContainerClassification(str, Enum):
    """The verdict about the file as a whole. The weakest reference governs."""

    PINNED = "pinned"
    UNPINNED = "unpinned"
    NO_IMAGES = "no_images"


@dataclass
class ImageReference:
    """One ``FROM`` line, after stage aliases are resolved."""

    raw: str
    image: str | None = None
    stage_name: str | None = None
    pin: PinKind = PinKind.INDETERMINATE


@dataclass
class ContainerReport:
    """What the classifier concluded and which references drove it."""

    classification: ContainerClassification
    references: list[ImageReference] = field(default_factory=list)
    unpinned: list[str] = field(default_factory=list)


_FROM = re.compile(r"^\s*FROM\s+(?P<rest>.+?)\s*$", re.IGNORECASE)
_AS_CLAUSE = re.compile(r"\s+AS\s+(?P<name>[A-Za-z0-9._-]+)\s*$", re.IGNORECASE)
_DIGEST = re.compile(r"@sha256:[0-9a-fA-F]{64}\b")
# A digest that ends the reference, so not one inside `${BASE:-image@sha256:...}`.
_FINAL_DIGEST = re.compile(r"@sha256:[0-9a-fA-F]{64}$")
_VARIABLE = re.compile(r"\$\{?[A-Za-z_]")


_ESCAPE_DIRECTIVE = re.compile(r"^\s*#\s*escape\s*=\s*(?P<char>[\\`])\s*$", re.IGNORECASE)
_PARSER_DIRECTIVE = re.compile(r"^\s*#\s*[A-Za-z]+\s*=")
_HEREDOC_INSTRUCTION = re.compile(r"^\s*(?:ONBUILD\s+)?(?:RUN|COPY|ADD)\s", re.IGNORECASE)
_HEREDOC = re.compile(r"(?:^|\s)\d*<<(?P<dash>-?)(?P<quote>[\"']?)(?P<word>[A-Za-z0-9_.-]+)(?P=quote)(?=[\s;&|>)]|$)")


def _escape_character(lines: list[str]) -> str:
    """The line continuation character: a backslash unless a leading ``# escape=`` directive changes it."""
    for line in lines:
        if not _PARSER_DIRECTIVE.match(line):
            break
        if match := _ESCAPE_DIRECTIVE.match(line):
            return match.group("char")
    return "\\"


def _logical_lines(text: str) -> list[str]:
    """Dockerfile instructions, one per item, as Docker reads them.

    Continued lines are joined, comment and blank lines are dropped (also inside
    a continued instruction), and heredoc bodies are skipped: a ``FROM`` in any
    of those is not an instruction.
    """
    # A UTF-8 BOM belongs to the file, not the first Dockerfile directive or instruction.
    physical = text.removeprefix("\ufeff").splitlines()
    escape = _escape_character(physical)
    logical: list[str] = []
    buffer = ""
    index = 0
    while index < len(physical):
        line = physical[index].rstrip()
        index += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.endswith(escape) and not line.endswith(escape * 2):  # a doubled one is a literal character
            buffer += line[:-1] + " "
            continue
        instruction = buffer + line
        buffer = ""
        logical.append(instruction)
        if not _HEREDOC_INSTRUCTION.match(instruction):
            continue
        for heredoc in _HEREDOC.finditer(instruction):
            end = index
            while end < len(physical):
                body = physical[end].lstrip("\t") if heredoc.group("dash") else physical[end]
                if body == heredoc.group("word"):
                    break
                end += 1
            if end == len(physical):
                break  # no terminator: not a heredoc, so skip nothing
            index = end + 1
    if buffer:
        logical.append(buffer)
    return logical


_RUN_FLAGS_WITH_ARGS: frozenset[str] = frozenset(
    {
        "-v",
        "--volume",
        "-p",
        "--publish",
        "-e",
        "--env",
        "--env-file",
        "-w",
        "--workdir",
        "-u",
        "--user",
        "--name",
        "--platform",
        "--network",
        "--net",
        "--entrypoint",
        "--mount",
        "-m",
        "--memory",
        "--cpus",
        "--shm-size",
        "--hostname",
        "-h",
        "--gpus",
        "--restart",
        "--add-host",
        "-l",
        "--label",
        "--cap-add",
        "--cap-drop",
        "--device",
        "--pull",
        "--log-driver",
        "--log-opt",
        "--ulimit",
        "--security-opt",
    }
)

_PULL_FLAGS_WITH_ARGS: frozenset[str] = frozenset(
    {
        "--platform",
        "--arch",
        "--os",
        "--variant",
    }
)

_CONTAINER_CMD_RE = re.compile(r"\b(?:docker|podman)\s+(?P<subcmd>pull|run)\s+(?P<args>.+)")
_IMAGE_LIKE_PUNCT = frozenset("/:@")
_PROMPT_PREFIXES = frozenset({"", "$", "%", ">", "> $", "sudo"})


def _command_span(segment: str, start: int) -> str:
    """Bound inline backtick-wrapped commands at their closing backtick."""
    if segment[:start].count("`") % 2 == 1 and "`" in segment[start:]:
        return segment[start : start + segment[start:].index("`")]
    return segment[start:]


def _extract_image_from_args(args_str: str, flags_with_args: frozenset[str]) -> str | None:
    """Return the positional image token after CLI flags, or None."""
    tokens = args_str.strip().split()
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok in flags_with_args and idx + 1 < len(tokens):
            idx += 2
        elif tok.startswith("-") or tok == "\\":
            idx += 1
        else:
            break
    if idx < len(tokens):
        candidate = tokens[idx].strip("`\"';,.)]")
        if (
            candidate
            and not candidate.startswith(("-", "["))
            and "<" not in candidate
            and ">" not in candidate
            and (any(c.islower() for c in candidate.split("@", 1)[0]) or "@sha256:" in candidate)
        ):
            return candidate
    return None


def _join_command_lines(text: str) -> list[str]:
    """Join shell lines continued with a trailing backslash, so a command split over lines is read whole.

    A code fence always ends a command, and a comment line is never continued.
    """
    joined: list[str] = []
    buffer = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if buffer and line.startswith(("```", "~~~")):
            joined.append(buffer.rstrip())
            buffer = ""
        if line.endswith("\\") and (buffer or not line.startswith("#")):
            buffer += line[:-1].rstrip() + " "
            continue
        joined.append(buffer + line)
        buffer = ""
    if buffer:
        joined.append(buffer.rstrip())
    return joined


def extract_documented_containers(text: str) -> list[tuple[str, str]]:
    """Extract (command_snippet, image_reference) pairs from documentation text (fixes #535)."""
    results: list[tuple[str, str]] = []
    seen_images: set[str] = set()
    in_fence = False

    for line_clean in _join_command_lines(text):
        if line_clean.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if not line_clean or line_clean.startswith("#"):
            continue

        # Split commands on semicolon or logical operators if chained
        for segment in re.split(r"\s*(?:&&|\|\||;)\s*", line_clean):
            pos = 0
            while pos < len(segment):
                match = _CONTAINER_CMD_RE.search(segment, pos)
                if not match:
                    break
                span = _command_span(segment, match.start()).strip()
                cmd_match = _CONTAINER_CMD_RE.match(span)
                if not cmd_match:
                    pos = match.start() + 1
                    continue

                flags = _PULL_FLAGS_WITH_ARGS if cmd_match.group("subcmd") == "pull" else _RUN_FLAGS_WITH_ARGS
                img = _extract_image_from_args(cmd_match.group("args"), flags)
                if img and img not in seen_images:
                    in_backticks = segment[: match.start()].count("`") % 2 == 1
                    at_cmd_start = segment[: match.start()].strip() in _PROMPT_PREFIXES
                    looks_like_image = any(ch in img for ch in _IMAGE_LIKE_PUNCT)
                    if in_fence or in_backticks or at_cmd_start or looks_like_image:
                        seen_images.add(img)
                        results.append((span, img))
                pos = match.start() + len(span)

    return results


def _classify_reference(image: str, known_stages: set[str] | None = None) -> PinKind:
    if known_stages and image.lower() in known_stages:
        # A multi-stage build refers back to an earlier stage by name. This is
        # not a registry image, and reporting it as unpinned produces a spurious
        # finding on every multi-stage Dockerfile -- including this repository's
        # own packaging/container/Dockerfile.
        return PinKind.STAGE_REF
    if image.lower() == "scratch":
        return PinKind.SCRATCH
    if _VARIABLE.search(image) and not _FINAL_DIGEST.search(image):
        # Built from an ARG. The tool cannot see what it resolves to, and
        # Principle II resolves doubt against the claim. A literal digest that
        # ends the reference (`python:${PY}-slim@sha256:...`) still fixes the
        # bytes; one inside a default (`${BASE:-python@sha256:...}`) does not.
        return PinKind.INDETERMINATE
    if _DIGEST.search(image):
        return PinKind.DIGEST
    return PinKind.TAG


classify_reference = _classify_reference


def parse(text: str) -> list[ImageReference]:
    """Parse ``FROM`` lines, classifying each against the stages defined above it.

    Docker resolves `FROM builder` to a stage only when `... AS builder`
    appeared on an earlier line. A line's own alias and any forward reference
    name a registry image, so counting them as stages would be a false PASS.
    """
    refs: list[ImageReference] = []
    known_stages: set[str] = set()

    for line in _logical_lines(text):
        match = _FROM.match(line)
        if not match:
            continue
        rest = match.group("rest")

        stage_name = None
        alias = _AS_CLAUSE.search(rest)
        if alias:
            stage_name = alias.group("name")
            rest = rest[: alias.start()].strip()

        # `FROM --platform=... image` -- drop flags, keep the image.
        parts = [p for p in rest.split() if not p.startswith("--")]
        image = parts[0] if parts else ""
        refs.append(
            ImageReference(
                raw=line.strip(),
                image=image or None,
                stage_name=stage_name,
                pin=_classify_reference(image, known_stages),
            )
        )
        if stage_name:
            known_stages.add(stage_name.lower())

    return refs


def classify(text: str) -> ContainerReport:
    """Classify a container build file by its weakest base-image reference."""
    references = parse(text)
    if not references:
        return ContainerReport(classification=ContainerClassification.NO_IMAGES)

    unpinned = [r.image or r.raw for r in references if r.pin not in _ACCEPTABLE]
    return ContainerReport(
        classification=(ContainerClassification.UNPINNED if unpinned else ContainerClassification.PINNED),
        references=references,
        unpinned=unpinned,
    )
