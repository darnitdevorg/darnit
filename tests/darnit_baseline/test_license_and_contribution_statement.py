"""OSPS v2026.08.28 changes to LE-03.01 (license directories) and GV-03.01 (no public contributions)."""

from __future__ import annotations

import pytest

from darnit.config.control_loader import load_controls_from_framework
from darnit.config.merger import load_framework_by_name
from darnit.sieve.builtin_handlers import file_exists_handler
from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus


def _file_exists_step(control_id: str) -> dict:
    controls = load_controls_from_framework(load_framework_by_name("openssf-baseline"))
    control = next(c for c in controls if c.control_id == control_id)
    step = next(i for i in control.metadata["handler_invocations"] if i.handler == "file_exists")
    return dict(step.model_extra or {})


def _run(control_id: str, tmp_path, files: dict[str, str]):
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    context = HandlerContext(local_path=str(tmp_path), control_id=control_id)
    return file_exists_handler(_file_exists_step(control_id), context)


@pytest.mark.unit
@pytest.mark.parametrize("name", ["LICENSES/MIT.txt", "LICENSE/MIT"])
def test_license_directory_is_found(tmp_path, name) -> None:
    result = _run("OSPS-LE-03.01", tmp_path, {name: "MIT License"})
    assert result.status == HandlerResultStatus.PASS
    assert result.evidence["relative_path"] == name


@pytest.mark.unit
def test_root_license_wins_over_licenses_directory(tmp_path) -> None:
    result = _run("OSPS-LE-03.01", tmp_path, {"LICENSE": "x", "LICENSES/MIT.txt": "x"})
    assert result.evidence["relative_path"] == "LICENSE"


@pytest.mark.unit
@pytest.mark.parametrize(
    "statement",
    [
        "This project does not accept public contributions.",
        "We don't accept pull requests.",
        "We are not currently accepting\ncontributions.",
        "Pull requests will not be accepted.",
        "External contributions are no longer accepted.",
    ],
)
def test_no_contributions_statement_is_not_a_failure(tmp_path, statement) -> None:
    result = _run("OSPS-GV-03.01", tmp_path, {"README.md": f"# Tool\n\n{statement}\n"})
    assert result.status == HandlerResultStatus.INCONCLUSIVE
    assert result.evidence["mentioned_in"] == ["README.md"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "readme",
    ["# Tool\n", "Contributions are welcome. Pull requests are accepted.", "Does not accept XML input."],
)
def test_missing_contributing_without_statement_still_fails(tmp_path, readme) -> None:
    result = _run("OSPS-GV-03.01", tmp_path, {"README.md": readme})
    assert result.status == HandlerResultStatus.FAIL
