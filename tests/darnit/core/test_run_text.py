"""Tests for :func:`darnit.core.utils.run_text` and codebase UTF-8 subprocess discipline (#904)."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from darnit.core.utils import SUBPROCESS_TEXT_KWARGS, run_text

REPO_ROOT = Path(__file__).resolve().parents[3]


class TestRunText:
    def test_defaults_to_utf8_replace(self) -> None:
        cp = subprocess.CompletedProcess(["echo"], 0, stdout="ok\n", stderr="")
        with patch("darnit.core.utils.subprocess.run", return_value=cp) as mock_run:
            result = run_text(["echo", "ok"], capture_output=True, timeout=5)

        assert result is cp
        mock_run.assert_called_once_with(
            ["echo", "ok"],
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=5,
        )

    def test_drops_redundant_text_and_universal_newlines_kwargs(self) -> None:
        cp = subprocess.CompletedProcess(["echo"], 0, stdout="ok\n", stderr="")
        with patch("darnit.core.utils.subprocess.run", return_value=cp) as mock_run:
            run_text(["echo"], text=True, universal_newlines=True, capture_output=True)

        mock_run.assert_called_once_with(
            ["echo"],
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
        )

    def test_shared_kwargs_constant_matches_defaults(self) -> None:
        assert SUBPROCESS_TEXT_KWARGS == {
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }

    def test_decodes_utf8_and_replaces_invalid_bytes_real_subprocess(self) -> None:
        script = "import sys; sys.stdout.buffer.write(b'caf\\xc3\\xa9 \\xff ok\\n')"
        proc = run_text([sys.executable, "-c", script], capture_output=True)
        assert proc.returncode == 0
        assert proc.stdout == "café \ufffd ok\n"

    def test_strict_errors_raises_on_invalid_utf8_bytes(self) -> None:
        script = "import sys; sys.stdout.buffer.write(b'caf\\xc3\\xa9 \\xff ok\\n')"
        with pytest.raises(UnicodeDecodeError):
            run_text([sys.executable, "-c", script], capture_output=True, errors="strict")

    def test_decodes_utf8_under_non_utf8_c_locale(self) -> None:
        """Simulate a non-UTF-8 platform locale (e.g. Windows cp1252) via LC_ALL=C."""
        env = {
            **os.environ,
            "LC_ALL": "C",
            "LANG": "C",
            "PYTHONUTF8": "0",
            "PYTHONCOERCECLOCALE": "0",
        }
        driver = (
            "import sys; "
            "from darnit.core.utils import run_text; "
            "proc = run_text([sys.executable, '-c', "
            "\"import sys; sys.stdout.buffer.write(b'caf\\\\xc3\\\\xa9 \\\\xff ok')\""
            "], capture_output=True); "
            "assert proc.stdout == 'caf\\u00e9 \\ufffd ok', repr(proc.stdout)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", driver],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        assert proc.returncode == 0, f"stderr={proc.stderr!r}"


def test_no_raw_text_subprocess_run_in_packages() -> None:
    """Every text-mode subprocess.run in packages/ must go through darnit.core.utils.run_text."""
    offenders: list[str] = []
    allowed = Path("packages/darnit/src/darnit/core/utils.py")

    for py_file in sorted((REPO_ROOT / "packages").rglob("*.py")):
        rel = py_file.relative_to(REPO_ROOT)
        if rel == allowed:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(rel))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (
                isinstance(func, ast.Attribute)
                and func.attr == "run"
                and isinstance(func.value, ast.Name)
                and func.value.id == "subprocess"
            ):
                continue
            kw_names = {kw.arg for kw in node.keywords if kw.arg}
            if "text" in kw_names or "universal_newlines" in kw_names:
                offenders.append(f"{rel}:{node.lineno}")

    assert not offenders, (
        "Direct text-mode subprocess.run calls found outside darnit.core.utils.run_text: "
        + ", ".join(offenders)
    )
