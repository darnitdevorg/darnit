"""Dependency controls apply only when the project uses a package manager.

OSPS-QA-02.01 requires a dependency list when the package management system
supports it; OSPS-BR-05.01 applies when a build pipeline ingests dependencies.
Projects with only scripts or standard-library Python imports have nothing to
list or ingest. Uncertain projects must still be checked.
"""

import tomllib
from importlib.resources import files

import pytest

from darnit.config.when_evaluator import evaluate_when
from darnit.context.auto_detect import collect_auto_context
from darnit.tools.audit import calculate_compliance

_DEPENDENCY_CONTROLS = ("OSPS-QA-02.01", "OSPS-BR-05.01")


def _control_when(control_id: str) -> dict:
    toml_path = files("darnit_baseline") / "openssf-baseline.toml"
    data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    return data["controls"][control_id]["when"]


def _applies(control_id: str, repo) -> bool:
    context = collect_auto_context(str(repo), include_stored=False)
    return evaluate_when(_control_when(control_id), context)


class TestDependencyControlApplicability:
    @pytest.mark.parametrize("control_id", _DEPENDENCY_CONTROLS)
    def test_script_only_project_is_not_applicable(self, tmp_path, control_id):
        (tmp_path / "run.sh").write_text("echo hi")
        assert _applies(control_id, tmp_path) is False

    @pytest.mark.parametrize("control_id", _DEPENDENCY_CONTROLS)
    def test_stdlib_only_python_project_is_not_applicable(self, tmp_path, control_id):
        (tmp_path / "main.py").write_text("import json, sys\nfrom pathlib import Path")
        assert _applies(control_id, tmp_path) is False

    @pytest.mark.parametrize("control_id", _DEPENDENCY_CONTROLS)
    @pytest.mark.parametrize("source", ["import requests", "from flask import Flask"])
    def test_python_third_party_project_without_manifest_is_checked(self, tmp_path, control_id, source):
        (tmp_path / "main.py").write_text(source)
        assert _applies(control_id, tmp_path) is True

    @pytest.mark.parametrize("control_id", _DEPENDENCY_CONTROLS)
    @pytest.mark.parametrize("manifest", ["requirements.txt", "pyproject.toml"])
    def test_python_project_with_manifest_is_checked(self, tmp_path, control_id, manifest):
        (tmp_path / manifest).write_text("")
        (tmp_path / "main.py").write_text("import json")
        assert _applies(control_id, tmp_path) is True

    @pytest.mark.parametrize("control_id", _DEPENDENCY_CONTROLS)
    def test_mixed_python_and_shell_stdlib_project_is_not_applicable(self, tmp_path, control_id):
        (tmp_path / "main.py").write_text("import json")
        (tmp_path / "run.sh").write_text("python main.py")
        assert _applies(control_id, tmp_path) is False

    @pytest.mark.parametrize("control_id", _DEPENDENCY_CONTROLS)
    def test_package_managed_project_missing_its_manifest_is_still_checked(self, tmp_path, control_id):
        (tmp_path / "index.js").write_text("console.log(1)")
        assert _applies(control_id, tmp_path) is True

    @pytest.mark.parametrize("control_id", _DEPENDENCY_CONTROLS)
    def test_dynamic_import_is_uncertain_and_still_checked(self, tmp_path, control_id):
        (tmp_path / "main.py").write_text("import importlib\nimportlib.import_module(module_name)")
        assert _applies(control_id, tmp_path) is True

    @pytest.mark.parametrize(
        "files_in_repo",
        [
            [],  # empty repository
            ["README.md"],  # no code at all
            ["run.sh", "main.c"],  # a language darnit does not classify
            ["run.sh", "analysis.ipynb"],  # a notebook is not a known non-code file
            ["run.sh", "a/b/c/d/e/package.json"],  # below the scan's depth limit
        ],
    )
    def test_uncertain_project_is_still_checked(self, tmp_path, files_in_repo):
        for name in files_in_repo:
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
        assert _applies("OSPS-QA-02.01", tmp_path) is True


class TestNotApplicableDoesNotBlockLevel:
    def test_na_control_is_excluded_from_level_one(self):
        results = [
            {"id": "OSPS-QA-02.01", "status": "N/A", "level": 1},
            {"id": "OSPS-QA-01.01", "status": "PASS", "level": 1},
        ]
        assert calculate_compliance(results, level=1) == {1: True}

    def test_failed_control_still_blocks_level_one(self):
        results = [
            {"id": "OSPS-QA-02.01", "status": "FAIL", "level": 1},
            {"id": "OSPS-QA-01.01", "status": "PASS", "level": 1},
        ]
        assert calculate_compliance(results, level=1) == {1: False}
