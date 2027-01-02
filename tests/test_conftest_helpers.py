"""Regression tests for the shared offline command stand-ins.

SPDX-License-Identifier: Apache-2.0
"""

import os
import subprocess
from pathlib import Path

import pytest

from tests.conftest_helpers import stand_in_tool, write_stand_in_tool


@pytest.mark.parametrize("dirname", ["tools", "tools with spaces", "developer's tools"])
def test_stand_in_preserves_output_and_exit_code(tmp_path: Path, dirname: str) -> None:
    bin_dir = tmp_path / dirname
    bin_dir.mkdir()
    output = "literal $HOME `whoami` 'quotes'\nsecond line\n"
    tool = write_stand_in_tool(bin_dir, "fake-tool", stdout=output, exit_code=7)

    result = subprocess.run([str(tool)], capture_output=True, text=True, check=False)

    assert result.stdout == output
    assert result.stderr == ""
    assert result.returncode == 7


def test_stand_in_passes_arguments_and_restores_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original_path = os.environ.get("PATH")
    with monkeypatch.context() as patch:
        stand_in_tool(patch, tmp_path, "fake-tool", script='printf "%s\\n" "$@"')
        result = subprocess.run(["fake-tool", "two words", "literal $HOME"], capture_output=True, text=True, check=True)
        assert result.stdout == "two words\nliteral $HOME\n"
        assert result.stderr == ""

    assert os.environ.get("PATH") == original_path
