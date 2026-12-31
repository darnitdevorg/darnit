"""The exported report reflects the pytest session that produced it."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("record_fixture", "fail_test", "custom_path", "passed"),
    [(True, False, False, True), (True, False, True, True), (True, True, False, False), (False, False, False, False)],
)
def test_exported_report_matches_session(tmp_path, record_fixture, fail_test, custom_path, passed):
    root = Path(__file__).resolve().parents[3]
    (tmp_path / "conftest.py").write_text(
        "from tests.darnit.conformance.conftest import conformance_outcomes, pytest_sessionfinish\n"
    )
    (tmp_path / "test_example.py").write_text(
        "from darnit.conformance import FixtureOutcome\n"
        "def test_example(conformance_outcomes):\n"
        + (
            "    conformance_outcomes.append(FixtureOutcome(fixture='example', controls_compared=1, agreements=1))\n"
            if record_fixture
            else "    pass\n"
        )
        + ("def test_other():\n    assert False, 'intentional test failure'\n" if fail_test else "")
    )
    env = dict(os.environ)
    env.pop("DARNIT_CONFORMANCE_REPORT", None)
    path = tmp_path / "parity-artifacts" / "conformance-report.json"
    if custom_path:
        path = tmp_path / "report.json"
        env["DARNIT_CONFORMANCE_REPORT"] = str(path)
    env["PYTHONPATH"] = os.pathsep.join([str(root), os.environ.get("PYTHONPATH", "")])
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "--confcutdir",
            str(tmp_path),
            str(tmp_path / "test_example.py"),
            "-q",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == (1 if fail_test else 0), result.stdout + result.stderr
    report = json.loads(path.read_text())
    assert report["passed"] is passed
    assert bool(report["suite_errors"]) is fail_test
