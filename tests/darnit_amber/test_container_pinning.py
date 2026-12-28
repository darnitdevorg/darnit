"""Base-image pin classification (feature 038, issue #431).

Covers contracts/build-env-pinning.md obligations BE-1 through BE-7. The
classifier is a pure function over text, so these need no fixtures on disk and
no sieve scaffolding.
"""

from __future__ import annotations

import pytest
from darnit_amber.container_pinning import (
    ContainerClassification,
    PinKind,
    classify,
    parse,
)

DIGEST = "sha256:" + "a" * 64


def _kinds(text: str) -> list[PinKind]:
    return [ref.pin for ref in parse(text)]


class TestReferenceClassification:
    """BE-1 through BE-6, one row each."""

    @pytest.mark.unit
    @pytest.mark.parametrize(
        ("line", "expected"),
        [
            (f"FROM alpine@{DIGEST}", PinKind.DIGEST),
            ("FROM alpine:latest", PinKind.TAG),
            # A specific-looking tag is still a tag: `3.12-slim-bookworm` is
            # rebuilt regularly and resolves to different bytes over time.
            ("FROM python:3.12-slim-bookworm", PinKind.TAG),
            ("FROM alpine", PinKind.TAG),
            ("FROM scratch", PinKind.SCRATCH),
            ("FROM $BASE_IMAGE", PinKind.INDETERMINATE),
            ("FROM ${BASE_IMAGE}", PinKind.INDETERMINATE),
            # A literal digest at the end fixes the bytes whatever the variable expands to.
            (f"FROM python:${{PYTHON_VERSION}}-slim@{DIGEST}", PinKind.DIGEST),
            (f"FROM ${{REGISTRY}}/library/python@{DIGEST}", PinKind.DIGEST),
            # A digest that is itself a variable is not visible, so not a pin.
            ("FROM python@sha256:${PYTHON_DIGEST}", PinKind.INDETERMINATE),
            # The digest is only a default here: an ARG set to a tag replaces it.
            (f"FROM ${{BASE:-python@{DIGEST}}}", PinKind.INDETERMINATE),
        ],
    )
    def test_single_reference(self, line: str, expected: PinKind) -> None:
        assert _kinds(line) == [expected]

    @pytest.mark.unit
    def test_platform_flag_is_not_the_image(self) -> None:
        assert _kinds(f"FROM --platform=linux/amd64 alpine@{DIGEST}") == [PinKind.DIGEST]

    @pytest.mark.unit
    def test_lowercase_from_is_accepted(self) -> None:
        assert _kinds("from alpine:latest") == [PinKind.TAG]


class TestStageReferences:
    """BE-4. The case a naive scan gets wrong on every multi-stage build."""

    @pytest.mark.unit
    def test_stage_reference_is_not_an_image(self) -> None:
        kinds = _kinds("FROM python:3.12 AS builder\nRUN true\nFROM builder\n")
        assert kinds == [PinKind.TAG, PinKind.STAGE_REF]

    @pytest.mark.unit
    def test_stage_reference_is_case_insensitive(self) -> None:
        assert _kinds(f"FROM alpine@{DIGEST} AS Builder\nFROM builder\n")[1] is (PinKind.STAGE_REF)

    @pytest.mark.unit
    def test_repo_own_dockerfile_shape_reports_only_real_images(self) -> None:
        """The shape of packaging/container/Dockerfile in this repository."""
        text = (
            "FROM python:3.12-slim-bookworm AS builder\n"
            "RUN pip install .\n"
            "FROM python:3.12-slim-bookworm\n"
            "COPY --from=builder /app /app\n"
        )
        report = classify(text)
        assert report.classification is ContainerClassification.UNPINNED
        assert report.unpinned == [
            "python:3.12-slim-bookworm",
            "python:3.12-slim-bookworm",
        ]
        assert "builder" not in report.unpinned

    @pytest.mark.unit
    def test_own_alias_does_not_make_the_image_a_stage(self) -> None:
        """`FROM node AS node` pulls node:latest; its own alias is not an earlier stage."""
        report = classify("FROM node AS node\nRUN true\n")
        assert report.classification is ContainerClassification.UNPINNED
        assert report.unpinned == ["node"]

    @pytest.mark.unit
    def test_forward_reference_is_a_registry_image(self) -> None:
        """Docker resolves a name to a stage only if the stage was defined earlier."""
        kinds = _kinds(f"FROM builder\nFROM alpine@{DIGEST} AS builder\n")
        assert kinds == [PinKind.TAG, PinKind.DIGEST]


class TestFileClassification:
    """BE-7 and the file-level rules."""

    @pytest.mark.unit
    def test_all_digest_pinned(self) -> None:
        text = f"FROM alpine@{DIGEST} AS a\nFROM alpine@{DIGEST}\n"
        assert classify(text).classification is ContainerClassification.PINNED

    @pytest.mark.unit
    def test_weakest_reference_governs(self) -> None:
        """BE-7: one floating stage is enough."""
        report = classify(f"FROM alpine@{DIGEST}\nFROM debian:bookworm\n")
        assert report.classification is ContainerClassification.UNPINNED
        assert report.unpinned == ["debian:bookworm"]

    @pytest.mark.unit
    def test_scratch_only_is_pinned(self) -> None:
        assert classify("FROM scratch\nCOPY app /app\n").classification is (ContainerClassification.PINNED)

    @pytest.mark.unit
    def test_no_from_lines(self) -> None:
        assert classify("RUN echo hi\n").classification is (ContainerClassification.NO_IMAGES)

    @pytest.mark.unit
    def test_commented_from_is_ignored(self) -> None:
        report = classify("# FROM alpine:latest\nFROM scratch\n")
        assert report.classification is ContainerClassification.PINNED
        assert report.unpinned == []


class TestInstructionBoundaries:
    """Only a ``FROM`` that Docker reads as an instruction names a base image."""

    @pytest.mark.unit
    @pytest.mark.parametrize(
        "text",
        [
            "\ufeffFROM scratch AS builder\nFROM builder\n",
            "\ufeff# escape=`\nFROM scratch `\n  AS builder\nFROM builder\n",
        ],
    )
    def test_bom_before_first_instruction_or_escape_directive(self, text: str) -> None:
        report = classify(text)
        assert report.classification is ContainerClassification.PINNED
        assert [ref.pin for ref in report.references] == [PinKind.SCRATCH, PinKind.STAGE_REF]

    @pytest.mark.unit
    @pytest.mark.parametrize(
        "prefix",
        [
            "# escape=`\n# escape=\\\n",
            "# escape=`\nFROM scratch\n# escape=\\\n",
        ],
    )
    def test_only_first_leading_escape_directive_takes_effect(self, prefix: str) -> None:
        report = classify(prefix + "FROM scratch `\n  AS builder\nFROM builder\n")
        assert report.classification is ContainerClassification.PINNED
        assert report.references[-1].pin is PinKind.STAGE_REF

    @pytest.mark.unit
    @pytest.mark.parametrize(
        "body",
        [
            'RUN psql -c "SELECT * \\\n  FROM users"\n',
            "RUN echo start \\\n# a comment\n\n  from here\n",
            "RUN python3 <<EOF\nfrom os import path\nEOF\n",
            "COPY <<-'EOF' /app/run.py\n\tfrom os import path\n\tEOF\n",
            "RUN <<ONE cat && <<TWO cat\nfrom a\nONE\nfrom b\nTWO\n",
        ],
    )
    def test_from_inside_another_instruction_is_not_an_image(self, body: str) -> None:
        report = classify(f"FROM python@{DIGEST}\n{body}")
        assert report.unpinned == []
        assert report.classification is ContainerClassification.PINNED

    @pytest.mark.unit
    def test_from_split_over_lines_is_read_whole(self) -> None:
        refs = parse(f"FROM --platform=linux/amd64 \\\n  python@{DIGEST} \\\n  AS build\nFROM build\n")
        assert [(ref.image, ref.stage_name) for ref in refs] == [(f"python@{DIGEST}", "build"), ("build", None)]
        assert [ref.pin for ref in refs] == [PinKind.DIGEST, PinKind.STAGE_REF]

    @pytest.mark.unit
    @pytest.mark.parametrize(
        "text",
        [
            # With `escape=` set, a trailing backslash is a Windows path, not a continuation.
            f"# escape=`\nFROM python@{DIGEST}\nCOPY app C:\\\nFROM alpine:latest\n",
            f"FROM python@{DIGEST}\nCOPY app C:\\\\\nFROM alpine:latest\n",
            # Not heredocs: a here-string, and a shift with no terminator line.
            f"FROM python@{DIGEST}\nRUN cat <<<EOF\nFROM alpine:latest\n",
            f"FROM python@{DIGEST}\nRUN echo $((1 <<EOF))\nFROM alpine:latest\n",
            # An instruction after a heredoc is read again.
            f"FROM python@{DIGEST}\nRUN cat <<EOF\nhi\nEOF\nFROM alpine:latest\n",
        ],
    )
    def test_a_real_floating_from_is_still_reported(self, text: str) -> None:
        assert classify(text).unpinned == ["alpine:latest"]
