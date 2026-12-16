"""Issue #1109: OSPS-LE-03.01 recognizes BSD and ISC license text.

The grant-language regex listed "redistribute", but BSD licenses say
"Redistribution" and "Redistributions", and ISC says "... is hereby granted"
rather than "Permission is hereby granted". Since feature 041 made that regex
the only step that concludes PASS, every BSD or ISC licensed repository got
WARN, including a LICENSE written from darnit's own license_bsd3 template.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from darnit.config.control_loader import control_from_framework
from darnit.config.merger import load_framework_by_name
from darnit.sieve.models import CheckContext
from darnit.sieve.orchestrator import SieveOrchestrator

CONTROL_ID = "OSPS-LE-03.01"
_TEMPLATES = (
    Path(__file__).resolve().parents[3] / "packages" / "darnit-baseline" / "src" / "darnit_baseline" / "templates"
)

BSD_2 = """Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice.
2. Redistributions in binary form must reproduce the above copyright notice.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES ARE DISCLAIMED.
"""

ISC = """Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES.
"""


def _verify(tmp_path: Path, text: str) -> str:
    (tmp_path / "LICENSE").write_text(text, encoding="utf-8")
    config = load_framework_by_name("openssf-baseline")
    control = control_from_framework(CONTROL_ID, config.controls[CONTROL_ID])
    context = CheckContext(
        owner="test", repo="test-repo", local_path=str(tmp_path), default_branch="main", control_id=CONTROL_ID
    )
    return SieveOrchestrator(stop_on_llm=False).verify(control, context).status


@pytest.mark.parametrize("template", ["license_mit.tmpl", "license_apache.tmpl", "license_bsd3.tmpl"])
def test_darnit_license_templates_pass_their_own_check(tmp_path: Path, template: str) -> None:
    assert _verify(tmp_path, (_TEMPLATES / template).read_text(encoding="utf-8")) == "PASS"


@pytest.mark.parametrize("text", [BSD_2, ISC], ids=["bsd-2-clause", "isc"])
def test_bsd_and_isc_text_pass(tmp_path: Path, text: str) -> None:
    assert _verify(tmp_path, text) == "PASS"


@pytest.mark.parametrize("text", ["TODO: add a license\n", "License: BSD-3-Clause\n"], ids=["todo", "name-only"])
def test_a_license_name_without_grant_text_does_not_pass(tmp_path: Path, text: str) -> None:
    assert _verify(tmp_path, text) != "PASS"


@pytest.mark.parametrize(
    "text",
    [
        "TODO: decide on redistribution and redistribution rules\n",
        'Provided "as is". Provided "as is".\n',
    ],
    ids=["redistribution-twice", "as-is-twice"],
)
def test_one_phrase_repeated_does_not_pass(tmp_path: Path, text: str) -> None:
    """min_matches counts occurrences, so the pattern itself needs two different phrases."""
    assert _verify(tmp_path, text) != "PASS"
