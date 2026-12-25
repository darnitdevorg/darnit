"""Tests for darnit.context.auto_detect module."""

import os

import pytest

from darnit.context.auto_detect import (
    _extract_hostname,
    collect_auto_context,
    detect_ci_provider,
    detect_languages,
    detect_license_type,
    detect_package_manager_support,
    detect_platform,
    detect_primary_language,
)


class TestExtractHostname:
    def test_https_github(self):
        assert _extract_hostname("https://github.com/owner/repo.git") == "github.com"

    def test_ssh_github(self):
        assert _extract_hostname("git@github.com:owner/repo.git") == "github.com"

    def test_https_gitlab(self):
        assert _extract_hostname("https://gitlab.com/owner/repo.git") == "gitlab.com"

    def test_ssh_gitlab(self):
        assert _extract_hostname("git@gitlab.com:owner/repo.git") == "gitlab.com"

    def test_https_bitbucket(self):
        assert _extract_hostname("https://bitbucket.org/owner/repo.git") == "bitbucket.org"

    def test_invalid_url(self):
        assert _extract_hostname("not-a-url") is None


class TestDetectPlatform:
    def test_detects_github_from_origin(self, tmp_path):
        """detect_platform returns 'github' for a repo with github.com origin."""
        # Set up a bare git repo with an origin remote
        os.system(f"git init {tmp_path} --quiet")
        os.system(f"git -C {tmp_path} remote add origin https://github.com/owner/repo.git")

        assert detect_platform(str(tmp_path)) == "github"

    def test_detects_gitlab_from_origin(self, tmp_path):
        os.system(f"git init {tmp_path} --quiet")
        os.system(f"git -C {tmp_path} remote add origin https://gitlab.com/owner/repo.git")

        assert detect_platform(str(tmp_path)) == "gitlab"

    @pytest.mark.parametrize(
        ("origin", "upstream", "expected"),
        [
            ("https://github.com/owner/repo.git", "https://gitlab.com/group/repo.git", "github"),
            ("https://gitlab.com/group/repo.git", "https://github.com/owner/repo.git", "gitlab"),
        ],
    )
    def test_origin_decides_over_upstream(self, tmp_path, origin, upstream, expected):
        """The audited repository's owner and name come from origin first (#344), so its platform does too (#1272)."""
        os.system(f"git init {tmp_path} --quiet")
        os.system(f"git -C {tmp_path} remote add origin {origin}")
        os.system(f"git -C {tmp_path} remote add upstream {upstream}")

        assert detect_platform(str(tmp_path)) == expected

    def test_origin_on_an_unknown_host_is_not_replaced_by_upstream(self, tmp_path):
        os.system(f"git init {tmp_path} --quiet")
        os.system(f"git -C {tmp_path} remote add origin https://git.example.org/owner/repo.git")
        os.system(f"git -C {tmp_path} remote add upstream https://github.com/owner/repo.git")

        assert detect_platform(str(tmp_path)) is None

    def test_upstream_is_used_without_origin(self, tmp_path):
        os.system(f"git init {tmp_path} --quiet")
        os.system(f"git -C {tmp_path} remote add upstream https://gitlab.com/group/repo.git")

        assert detect_platform(str(tmp_path)) == "gitlab"

    @pytest.mark.parametrize(
        ("target", "expected"),
        [
            ("github.com/octocat/hello-world", "github"),
            ("gitlab.com/group/sub/repo", "gitlab"),
            ("git.example.org/owner/repo", None),
        ],
    )
    def test_named_target_decides_over_remotes(self, tmp_path, target, expected):
        """A repository the operator named is audited as hosted where it is named (#1272)."""
        os.system(f"git init {tmp_path} --quiet")
        os.system(f"git -C {tmp_path} remote add origin https://bitbucket.org/owner/repo.git")

        assert detect_platform(str(tmp_path), target) == expected

    def test_returns_none_for_no_remotes(self, tmp_path):
        os.system(f"git init {tmp_path} --quiet")
        assert detect_platform(str(tmp_path)) is None

    def test_returns_none_for_non_git_dir(self, tmp_path):
        assert detect_platform(str(tmp_path)) is None


class TestDetectCIProvider:
    def test_github_actions(self, tmp_path):
        workflows = tmp_path / ".github" / "workflows"
        workflows.mkdir(parents=True)
        (workflows / "ci.yml").write_text("on: push")

        assert detect_ci_provider(str(tmp_path)) == "github"

    def test_github_actions_empty_dir(self, tmp_path):
        """Empty .github/workflows/ dir (no .yml files) should not match."""
        workflows = tmp_path / ".github" / "workflows"
        workflows.mkdir(parents=True)

        assert detect_ci_provider(str(tmp_path)) is None

    def test_gitlab_ci(self, tmp_path):
        (tmp_path / ".gitlab-ci.yml").write_text("stages: [build]")

        assert detect_ci_provider(str(tmp_path)) == "gitlab"

    def test_jenkinsfile(self, tmp_path):
        (tmp_path / "Jenkinsfile").write_text("pipeline {}")

        assert detect_ci_provider(str(tmp_path)) == "jenkins"

    def test_circleci(self, tmp_path):
        circleci = tmp_path / ".circleci"
        circleci.mkdir()
        (circleci / "config.yml").write_text("version: 2")

        assert detect_ci_provider(str(tmp_path)) == "circleci"

    def test_no_ci(self, tmp_path):
        assert detect_ci_provider(str(tmp_path)) is None


class TestDetectPrimaryLanguage:
    def test_python_pyproject(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text("[project]")
        assert detect_primary_language(str(tmp_path)) == "python"

    def test_go_mod(self, tmp_path):
        (tmp_path / "go.mod").write_text("module example.com")
        assert detect_primary_language(str(tmp_path)) == "go"

    def test_rust_cargo(self, tmp_path):
        (tmp_path / "Cargo.toml").write_text("[package]")
        assert detect_primary_language(str(tmp_path)) == "rust"

    def test_javascript_package_json(self, tmp_path):
        (tmp_path / "package.json").write_text("{}")
        assert detect_primary_language(str(tmp_path)) == "javascript"

    def test_typescript_override(self, tmp_path):
        (tmp_path / "package.json").write_text("{}")
        (tmp_path / "tsconfig.json").write_text("{}")
        assert detect_primary_language(str(tmp_path)) == "typescript"

    def test_java_pom(self, tmp_path):
        (tmp_path / "pom.xml").write_text("<project/>")
        assert detect_primary_language(str(tmp_path)) == "java"

    def test_no_language(self, tmp_path):
        assert detect_primary_language(str(tmp_path)) is None


class TestDetectPackageManagerSupport:
    """Dependency controls are skipped only on positive evidence of no dependencies."""

    def test_shell_scripts_only_is_unsupported(self, tmp_path):
        (tmp_path / "run.sh").write_text("echo hi")
        (tmp_path / "README.md").write_text("# tool")
        assert detect_package_manager_support(str(tmp_path)) == "unsupported"

    def test_nested_shell_scripts_only_is_unsupported(self, tmp_path):
        (tmp_path / "scripts").mkdir()
        (tmp_path / "scripts" / "build.bash").write_text("echo hi")
        assert detect_package_manager_support(str(tmp_path)) == "unsupported"

    def test_manifest_is_supported(self, tmp_path):
        (tmp_path / "run.sh").write_text("echo hi")
        (tmp_path / "package.json").write_text("{}")
        assert detect_package_manager_support(str(tmp_path)) == "supported"

    @pytest.mark.parametrize("manifest", ["requirements.txt", "pyproject.toml"])
    def test_python_manifest_is_supported(self, tmp_path, manifest):
        (tmp_path / manifest).write_text("")
        (tmp_path / "main.py").write_text("import json")
        assert detect_package_manager_support(str(tmp_path)) == "supported"

    def test_nested_manifest_is_supported(self, tmp_path):
        (tmp_path / "run.sh").write_text("echo hi")
        (tmp_path / "cmd").mkdir()
        (tmp_path / "cmd" / "go.mod").write_text("module example.com")
        assert detect_package_manager_support(str(tmp_path)) == "supported"

    def test_stdlib_only_python_project_is_unsupported(self, tmp_path):
        (tmp_path / "main.py").write_text("import json, sys\nfrom pathlib import Path")
        assert detect_package_manager_support(str(tmp_path)) == "unsupported"

    def test_nested_stdlib_only_python_project_is_unsupported(self, tmp_path):
        source = tmp_path / "src" / "tool"
        source.mkdir(parents=True)
        (source / "__init__.py").write_text("from .helpers import run")
        (source / "helpers.py").write_text("from collections import deque")
        assert detect_package_manager_support(str(tmp_path)) == "unsupported"

    @pytest.mark.parametrize(
        "source",
        ["import requests", "from flask import Flask"],
    )
    def test_python_third_party_import_without_manifest_is_supported(self, tmp_path, source):
        (tmp_path / "main.py").write_text(source)
        assert detect_package_manager_support(str(tmp_path)) == "supported"

    def test_nested_python_third_party_import_is_supported(self, tmp_path):
        nested = tmp_path / "src" / "app"
        nested.mkdir(parents=True)
        (nested / "main.py").write_text("from requests import get")
        assert detect_package_manager_support(str(tmp_path)) == "supported"

    @pytest.mark.parametrize("local_module", ["tests/fixtures/requests.py", "src/requests.py"])
    def test_unrelated_nested_module_does_not_hide_external_import(self, tmp_path, local_module):
        (tmp_path / "main.py").write_text("import requests")
        local_source = tmp_path / local_module
        local_source.parent.mkdir(parents=True)
        local_source.write_text("value = 1")
        assert detect_package_manager_support(str(tmp_path)) == "supported"

    def test_local_python_import_does_not_count_as_external(self, tmp_path):
        (tmp_path / "main.py").write_text("import helpers")
        (tmp_path / "helpers.py").write_text("from json import dumps")
        assert detect_package_manager_support(str(tmp_path)) == "unsupported"

    @pytest.mark.parametrize(
        "source",
        [
            "import importlib\nimportlib.import_module(module_name)",
            "from importlib import import_module as load_module\nload_module(module_name)",
            "__import__(module_name)",
            "loader = __import__\nloader(module_name)",
            "import builtins as bi\nbi.__import__(module_name)",
            'import importlib\nloader = getattr(importlib, "import_module")\nloader(module_name)',
            "exec(source)",
        ],
    )
    def test_dynamic_imports_are_uncertain(self, tmp_path, source):
        (tmp_path / "main.py").write_text(source)
        assert detect_package_manager_support(str(tmp_path)) is None

    def test_static_dynamic_import_of_third_party_module_is_supported(self, tmp_path):
        (tmp_path / "main.py").write_text('from importlib import import_module\nimport_module("requests")')
        assert detect_package_manager_support(str(tmp_path)) == "supported"

    def test_static_builtin_import_of_third_party_module_is_supported(self, tmp_path):
        (tmp_path / "main.py").write_text('__import__("requests")')
        assert detect_package_manager_support(str(tmp_path)) == "supported"

    def test_invalid_python_is_uncertain(self, tmp_path):
        (tmp_path / "main.py").write_text("from pathlib import")
        assert detect_package_manager_support(str(tmp_path)) is None

    def test_python_and_shell_scripts_with_only_stdlib_are_unsupported(self, tmp_path):
        (tmp_path / "main.py").write_text("import json")
        (tmp_path / "run.sh").write_text("python main.py")
        assert detect_package_manager_support(str(tmp_path)) == "unsupported"

    def test_package_managed_source_without_manifest_is_supported(self, tmp_path):
        """A Node project that forgot its package.json must still be checked."""
        (tmp_path / "run.sh").write_text("echo hi")
        (tmp_path / "index.js").write_text("console.log(1)")
        assert detect_package_manager_support(str(tmp_path)) == "supported"

    def test_unclassified_language_is_uncertain(self, tmp_path):
        (tmp_path / "run.sh").write_text("echo hi")
        (tmp_path / "main.c").write_text("int main(){}")
        assert detect_package_manager_support(str(tmp_path)) is None

    def test_no_scripts_is_uncertain(self, tmp_path):
        (tmp_path / "README.md").write_text("# docs only")
        assert detect_package_manager_support(str(tmp_path)) is None

    def test_empty_repo_is_uncertain(self, tmp_path):
        assert detect_package_manager_support(str(tmp_path)) is None

    def test_missing_path_is_uncertain(self, tmp_path):
        assert detect_package_manager_support(str(tmp_path / "nope")) is None

    def test_vendored_code_is_ignored(self, tmp_path):
        (tmp_path / "run.sh").write_text("echo hi")
        (tmp_path / "node_modules" / "dep").mkdir(parents=True)
        (tmp_path / "node_modules" / "dep" / "package.json").write_text("{}")
        assert detect_package_manager_support(str(tmp_path)) == "unsupported"

    def test_oversized_tree_is_uncertain(self, tmp_path, monkeypatch):
        monkeypatch.setattr("darnit.context.auto_detect._PACKAGE_SCAN_MAX_ENTRIES", 3)
        (tmp_path / "run.sh").write_text("echo hi")
        for i in range(5):
            (tmp_path / f"notes{i}.txt").write_text("x")
        assert detect_package_manager_support(str(tmp_path)) is None

    def test_manifest_below_depth_limit_is_uncertain(self, tmp_path):
        """A scan that stopped at the depth limit has not seen everything."""
        (tmp_path / "run.sh").write_text("echo hi")
        deep = tmp_path / "a" / "b" / "c" / "d" / "e"
        deep.mkdir(parents=True)
        (deep / "package.json").write_text("{}")
        assert detect_package_manager_support(str(tmp_path)) is None

    def test_manifest_at_depth_limit_is_still_found(self, tmp_path):
        (tmp_path / "run.sh").write_text("echo hi")
        edge = tmp_path / "a" / "b" / "c" / "d"
        edge.mkdir(parents=True)
        (edge / "package.json").write_text("{}")
        assert detect_package_manager_support(str(tmp_path)) == "supported"

    def test_shallow_script_project_is_not_blocked_by_depth_limit(self, tmp_path):
        """Reaching depth 4 with nothing deeper is a complete scan."""
        (tmp_path / "run.sh").write_text("echo hi")
        edge = tmp_path / "a" / "b" / "c" / "d"
        edge.mkdir(parents=True)
        (edge / "helper.sh").write_text("echo hi")
        assert detect_package_manager_support(str(tmp_path)) == "unsupported"

    @pytest.mark.parametrize(
        "other_file",
        ["analysis.ipynb", "deploy.ps1", "model.fs", "main.tf", "flake.nix", "script"],
    )
    def test_file_nobody_classified_is_uncertain(self, tmp_path, other_file):
        """Shell scripts plus a file darnit cannot classify must not conclude."""
        (tmp_path / "run.sh").write_text("echo hi")
        (tmp_path / other_file).write_text("x")
        assert detect_package_manager_support(str(tmp_path)) is None

    def test_known_non_code_files_do_not_block_the_conclusion(self, tmp_path):
        for name in ["run.sh", "README.md", "LICENSE", "logo.png", "ci.yml", ".editorconfig", "Dockerfile"]:
            (tmp_path / name).write_text("x")
        assert detect_package_manager_support(str(tmp_path)) == "unsupported"


class TestCollectAutoContextPackageManagerSupport:
    def test_key_present_only_when_decided(self, tmp_path):
        (tmp_path / "run.sh").write_text("echo hi")
        ctx = collect_auto_context(str(tmp_path), include_stored=False)
        assert ctx["package_manager_support"] == "unsupported"

        (tmp_path / "go.mod").write_text("module example.com")
        ctx = collect_auto_context(str(tmp_path), include_stored=False)
        assert ctx["package_manager_support"] == "supported"

    def test_key_absent_when_uncertain(self, tmp_path):
        ctx = collect_auto_context(str(tmp_path), include_stored=False)
        assert "package_manager_support" not in ctx


class TestDetectLanguages:
    def test_single_language(self, tmp_path):
        (tmp_path / "go.mod").write_text("module example.com")
        assert detect_languages(str(tmp_path)) == ["go"]

    def test_multi_language(self, tmp_path):
        (tmp_path / "go.mod").write_text("module example.com")
        (tmp_path / "package.json").write_text("{}")
        assert detect_languages(str(tmp_path)) == ["go", "javascript"]

    def test_typescript_refinement(self, tmp_path):
        (tmp_path / "package.json").write_text("{}")
        (tmp_path / "tsconfig.json").write_text("{}")
        assert detect_languages(str(tmp_path)) == ["typescript"]

    def test_multi_language_with_typescript(self, tmp_path):
        (tmp_path / "go.mod").write_text("module example.com")
        (tmp_path / "package.json").write_text("{}")
        (tmp_path / "tsconfig.json").write_text("{}")
        assert detect_languages(str(tmp_path)) == ["go", "typescript"]

    def test_no_manifests(self, tmp_path):
        assert detect_languages(str(tmp_path)) == []

    def test_deduplication_python(self, tmp_path):
        """Multiple Python manifests should produce a single 'python' entry."""
        (tmp_path / "pyproject.toml").write_text("[project]")
        (tmp_path / "setup.py").write_text("from setuptools import setup")
        assert detect_languages(str(tmp_path)) == ["python"]

    def test_deduplication_java(self, tmp_path):
        """Multiple Java manifests should produce a single 'java' entry."""
        (tmp_path / "pom.xml").write_text("<project/>")
        (tmp_path / "build.gradle").write_text("plugins {}")
        assert detect_languages(str(tmp_path)) == ["java"]


class TestDetectLicenseType:
    def test_apache(self, tmp_path):
        (tmp_path / "LICENSE").write_text("Apache License\nVersion 2.0, January 2004")
        assert detect_license_type(str(tmp_path)) == "apache-2.0"

    def test_mit(self, tmp_path):
        (tmp_path / "LICENSE").write_text("MIT License\n\nCopyright (c) 2024")
        assert detect_license_type(str(tmp_path)) == "mit"

    def test_mit_permission_grant(self, tmp_path):
        (tmp_path / "LICENSE").write_text(
            "Permission is hereby granted, free of charge, to any person"
        )
        assert detect_license_type(str(tmp_path)) == "mit"

    def test_bsd_3_clause(self, tmp_path):
        (tmp_path / "LICENSE").write_text("BSD 3-Clause License\n\nRedistribution")
        assert detect_license_type(str(tmp_path)) == "bsd-3-clause"

    def test_gpl(self, tmp_path):
        (tmp_path / "LICENSE").write_text("GNU General Public License\nVersion 3")
        assert detect_license_type(str(tmp_path)) == "gpl"

    def test_isc(self, tmp_path):
        (tmp_path / "LICENSE").write_text("ISC License\n\nCopyright (c) 2024")
        assert detect_license_type(str(tmp_path)) == "isc"

    def test_mpl(self, tmp_path):
        (tmp_path / "LICENSE").write_text("Mozilla Public License Version 2.0")
        assert detect_license_type(str(tmp_path)) == "mpl-2.0"

    def test_lgpl(self, tmp_path):
        (tmp_path / "LICENSE").write_text("GNU Lesser General Public License\nVersion 2.1")
        assert detect_license_type(str(tmp_path)) == "lgpl"

    def test_unlicense(self, tmp_path):
        (tmp_path / "LICENSE").write_text("The Unlicense\n\nThis is free and unencumbered")
        assert detect_license_type(str(tmp_path)) == "unlicense"

    def test_unlicense_alt_header(self, tmp_path):
        (tmp_path / "LICENSE").write_text(
            "This is free and unencumbered software released into the public domain."
        )
        assert detect_license_type(str(tmp_path)) == "unlicense"

    def test_no_license_file(self, tmp_path):
        assert detect_license_type(str(tmp_path)) is None

    def test_unrecognized_content(self, tmp_path):
        (tmp_path / "LICENSE").write_text("Some proprietary license text here.")
        assert detect_license_type(str(tmp_path)) is None

    def test_license_md_fallback(self, tmp_path):
        (tmp_path / "LICENSE.md").write_text("# MIT License\n\nCopyright (c) 2024")
        assert detect_license_type(str(tmp_path)) == "mit"

    def test_license_txt_fallback(self, tmp_path):
        (tmp_path / "LICENSE.txt").write_text("Apache License\nVersion 2.0")
        assert detect_license_type(str(tmp_path)) == "apache-2.0"

    def test_prefers_license_over_license_md(self, tmp_path):
        """LICENSE file takes precedence over LICENSE.md."""
        (tmp_path / "LICENSE").write_text("Apache License\nVersion 2.0")
        (tmp_path / "LICENSE.md").write_text("# MIT License")
        assert detect_license_type(str(tmp_path)) == "apache-2.0"

    def test_lowercase_license_detected(self, tmp_path):
        """Issue #717: detect_license_type recognizes lowercase license file."""
        (tmp_path / "license").write_text("MIT License\n\nCopyright (c) 2026")
        assert detect_license_type(str(tmp_path)) == "mit"

    def test_lowercase_license_md_detected(self, tmp_path):
        (tmp_path / "license.md").write_text("Apache License\nVersion 2.0")
        assert detect_license_type(str(tmp_path)) == "apache-2.0"

    def test_licence_detected(self, tmp_path):
        (tmp_path / "licence").write_text("MIT License\n\nCopyright (c) 2026")
        assert detect_license_type(str(tmp_path)) == "mit"

    def test_copying_detected(self, tmp_path):
        (tmp_path / "copying").write_text("GNU General Public License\nVersion 3")
        assert detect_license_type(str(tmp_path)) == "gpl"


class TestCollectAutoContext:
    def test_collects_all(self, tmp_path):
        # Set up git + GitHub remote + Python + GitHub Actions
        os.system(f"git init {tmp_path} --quiet")
        os.system(f"git -C {tmp_path} remote add origin https://github.com/owner/repo.git")
        (tmp_path / "pyproject.toml").write_text("[project]")
        workflows = tmp_path / ".github" / "workflows"
        workflows.mkdir(parents=True)
        (workflows / "ci.yml").write_text("on: push")

        result = collect_auto_context(str(tmp_path))

        assert result["platform"] == "github"
        assert result["ci_provider"] == "github"
        assert result["primary_language"] == "python"
        assert result["languages"] == ["python"]

    def test_languages_always_included(self, tmp_path):
        """languages key is always present, even as empty list."""
        result = collect_auto_context(str(tmp_path))
        assert result["languages"] == []

    def test_omits_undetectable(self, tmp_path):
        """Keys with None detection are omitted from the result."""
        os.system(f"git init {tmp_path} --quiet")
        os.system(f"git -C {tmp_path} remote add origin https://github.com/owner/repo.git")
        # No language files, no CI files

        result = collect_auto_context(str(tmp_path))
        assert result["platform"] == "github"
        assert result["languages"] == []
        assert "ci_provider" not in result
        assert "primary_language" not in result

    def test_platform_follows_the_named_target(self, tmp_path):
        os.system(f"git init {tmp_path} --quiet")
        os.system(f"git -C {tmp_path} remote add origin https://gitlab.com/group/repo.git")

        result = collect_auto_context(str(tmp_path), include_stored=False, target="github.com/owner/repo")

        assert result["platform"] == "github"


def _confirmed(key, value):
    from darnit.config.context_keys import value_digest

    return {
        "value_digest": value_digest(key, value),
        "confirmed_by": "alice",
        "confirmed_at": "2026-09-01T00:00:00Z",
        "last_validated": "2026-09-01T00:00:00Z",
    }


def _write_darnit(tmp_path, context, *, confirmed=True):
    import yaml

    project_dir = tmp_path / ".project"
    project_dir.mkdir()
    (project_dir / "project.yaml").write_text("name: test-project\n")
    data = {"context": context}
    if confirmed:
        data["confirmations"] = {key: _confirmed(key, value) for key, value in context.items()}
    (project_dir / "darnit.yaml").write_text(yaml.safe_dump(data))


class TestCollectAutoContextWithPersisted:
    """collect_auto_context overlays confirmed .project/ context (FR-4).

    Feature 042 (FR-006): only confirmed values are overlaid, under their
    canonical names; a stored value without a confirmation record is a
    candidate and is not returned (was: every stored value, under its
    storage category name).
    """

    def test_returns_confirmed_ci_provider(self, tmp_path):
        os.system(f"git init {tmp_path} --quiet")
        _write_darnit(tmp_path, {"ci_provider": "gitlab"})

        result = collect_auto_context(str(tmp_path))

        assert result["ci_provider"] == "gitlab"
        assert "provider" not in result

    def test_confirmed_overrides_auto_detected(self, tmp_path):
        os.system(f"git init {tmp_path} --quiet")
        os.system(
            f"git -C {tmp_path} remote add origin https://github.com/owner/repo.git"
        )
        _write_darnit(tmp_path, {"platform": "gitlab"})

        result = collect_auto_context(str(tmp_path))
        assert result.get("platform") == "gitlab"

    def test_unconfirmed_stored_value_is_not_returned(self, tmp_path):
        os.system(f"git init {tmp_path} --quiet")
        os.system(
            f"git -C {tmp_path} remote add origin https://github.com/owner/repo.git"
        )
        _write_darnit(tmp_path, {"platform": "gitlab", "has_releases": True}, confirmed=False)

        result = collect_auto_context(str(tmp_path))
        assert result.get("platform") == "github"
        assert "has_releases" not in result

    def test_works_without_project_dir(self, tmp_path):
        """Auto-detection works normally when no .project/ dir exists."""
        os.system(f"git init {tmp_path} --quiet")
        os.system(
            f"git -C {tmp_path} remote add origin https://github.com/owner/repo.git"
        )

        result = collect_auto_context(str(tmp_path))
        assert result["platform"] == "github"
        assert result["languages"] == []

    def test_mixed_persisted_and_detected(self, tmp_path):
        """Some values from .project/, others auto-detected."""
        os.system(f"git init {tmp_path} --quiet")
        os.system(
            f"git -C {tmp_path} remote add origin https://github.com/owner/repo.git"
        )
        (tmp_path / "pyproject.toml").write_text("[project]\n")
        _write_darnit(tmp_path, {"has_releases": True})

        result = collect_auto_context(str(tmp_path))
        # Persisted value
        assert result.get("has_releases") is True
        # Auto-detected values
        assert result["platform"] == "github"
        assert result["primary_language"] == "python"
