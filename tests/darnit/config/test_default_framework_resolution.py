"""Tests for framework-neutral default framework resolution in config merger and agent graph."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from darnit.agent import graph
from darnit.config import merger
from darnit.config.framework_schema import FrameworkConfig, FrameworkMetadata
from darnit.config.operator.schema import OperatorConfig, PluginSettings


def _fake_framework(name: str) -> FrameworkConfig:
    return FrameworkConfig(
        metadata=FrameworkMetadata(
            name=name,
            display_name=name,
            version="1.0.0",
            schema_version="0.1.0-alpha",
        ),
        controls={},
    )


class TestSelectDefaultFramework:
    """Unit tests for the shared select_default_framework() rule."""

    @pytest.mark.parametrize(
        ("frameworks", "expected"),
        [
            (["openssf-baseline"], "openssf-baseline"),
            (["community-spec", "gittuf", "hello", "openssf-baseline"], "openssf-baseline"),
            (["hello"], "hello"),
            (["community-spec"], "community-spec"),
            ([], None),
            (["community-spec", "hello"], None),
        ],
    )
    def test_selection_rules(self, frameworks: list[str], expected: str | None) -> None:
        assert merger.select_default_framework(frameworks) == expected


class TestLoadEffectiveConfigAuto:
    """Unit tests for load_effective_config_auto() default and allow-list resolution."""

    def test_selects_sole_non_baseline_framework(self, monkeypatch: pytest.MonkeyPatch) -> None:
        loaded: list[str] = []

        def fake_load(name: str) -> FrameworkConfig:
            loaded.append(name)
            return _fake_framework(name)

        monkeypatch.setattr(merger, "list_available_frameworks", lambda: ["hello"])
        monkeypatch.setattr(merger, "load_framework_by_name", fake_load)

        effective = merger.load_effective_config_auto()
        assert effective.framework_name == "hello"
        assert loaded == ["hello"]

    def test_prefers_baseline_when_multiple_installed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        loaded: list[str] = []

        def fake_load(name: str) -> FrameworkConfig:
            loaded.append(name)
            return _fake_framework(name)

        monkeypatch.setattr(merger, "list_available_frameworks", lambda: ["community-spec", "hello", "openssf-baseline"])
        monkeypatch.setattr(merger, "load_framework_by_name", fake_load)

        effective = merger.load_effective_config_auto()
        assert effective.framework_name == "openssf-baseline"
        assert loaded == ["openssf-baseline"]

    def test_raises_listing_choices_when_multiple_non_baseline_installed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(merger, "list_available_frameworks", lambda: ["community-spec", "hello"])

        with pytest.raises(ValueError, match=r"community-spec, hello.*--framework"):
            merger.load_effective_config_auto()

    def test_raises_clear_error_when_no_frameworks_installed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(merger, "list_available_frameworks", lambda: [])

        with pytest.raises(ValueError, match=r"No framework specified and none found"):
            merger.load_effective_config_auto()

    def test_respects_operator_plugins_allowed_without_loading_disallowed_baseline(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        loaded: list[str] = []

        def fake_load(name: str) -> FrameworkConfig:
            loaded.append(name)
            return _fake_framework(name)

        monkeypatch.setattr(merger, "list_available_frameworks", lambda: ["hello", "openssf-baseline"])
        monkeypatch.setattr(merger, "load_framework_by_name", fake_load)
        operator = OperatorConfig(schema_version=1, plugins=PluginSettings(allowed=["hello"]))

        effective = merger.load_effective_config_auto(operator=operator)
        assert effective.framework_name == "hello"
        assert loaded == ["hello"]

    def test_raises_when_multiple_non_baseline_frameworks_allowed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            merger,
            "list_available_frameworks",
            lambda: ["community-spec", "hello", "openssf-baseline"],
        )
        operator = OperatorConfig(schema_version=1, plugins=PluginSettings(allowed=["community-spec", "hello"]))

        with pytest.raises(ValueError, match=r"community-spec, hello.*--framework"):
            merger.load_effective_config_auto(operator=operator)


class TestAgentGraphDefaultFramework:
    """Unit tests for agent.graph default framework resolution helpers."""

    def test_resolves_sole_non_baseline_framework(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        toml_path = tmp_path / "hello.toml"
        toml_path.write_text("# stub\n", encoding="utf-8")
        sentinel = SimpleNamespace(metadata=SimpleNamespace(name="hello"))

        monkeypatch.setattr(merger, "list_available_frameworks", lambda: ["hello"])
        monkeypatch.setattr(merger, "resolve_framework_path", lambda name: toml_path if name == "hello" else None)
        monkeypatch.setattr(merger, "load_framework_config", lambda p: sentinel if p == toml_path else None)

        assert graph._get_framework_path(None) == str(toml_path)
        assert graph._load_framework_config(None) is sentinel

    def test_returns_none_when_ambiguous_without_baseline(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(merger, "list_available_frameworks", lambda: ["community-spec", "hello"])

        assert graph._get_framework_path(None) is None
        assert graph._load_framework_config(None) is None


_CLI_PROBE = """
import json, sys
from darnit.cli import main

code = main(sys.argv[1:])
print(json.dumps({
    "exit": code,
    "modules": sorted({m.split(".")[0] for m in sys.modules if m.startswith("darnit_")}),
}))
"""


@pytest.mark.integration
def test_cli_audit_without_framework_uses_sole_allowed_non_baseline_plugin(tmp_path: Path) -> None:
    """`darnit audit` without `--framework` runs the sole allowed non-baseline plugin without importing baseline."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Example\n\nA project.\n", encoding="utf-8")

    op_dir = tmp_path / "operator"
    op_dir.mkdir(mode=0o700)
    op_cfg = op_dir / "config.toml"
    op_cfg.write_text('schema_version = 1\n[plugins]\nallowed = ["hello"]\n', encoding="utf-8")
    op_cfg.chmod(0o600)

    scratch = tmp_path / "scratch"
    env = dict(os.environ)
    for var, sub in (
        ("HOME", "home"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_CACHE_HOME", "cache"),
        ("TMPDIR", "tmp"),
    ):
        (scratch / sub).mkdir(parents=True, exist_ok=True)
        env[var] = str(scratch / sub)

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            _CLI_PROBE,
            "audit",
            str(repo),
            "--operator-config",
            str(op_cfg),
            "--output",
            "json",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=300,
        check=False,
    )
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    assert report["exit"] == 0, proc.stdout + proc.stderr
    assert report["modules"] == ["darnit_hello"], proc.stdout + proc.stderr
    assert "darnit_baseline" not in report["modules"], proc.stdout + proc.stderr
