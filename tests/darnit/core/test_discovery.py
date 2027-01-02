"""Tests for darnit.core.discovery module."""

import logging
from pathlib import Path

import pytest

from darnit.core.discovery import (
    clear_cache,
    discover_implementations,
    get_implementation,
)


class TestDiscoverImplementations:
    """Tests for discover_implementations function."""

    @pytest.fixture(autouse=True)
    def clear_discovery_cache(self):
        """Clear cache before each test."""
        clear_cache()
        yield
        clear_cache()

    @pytest.mark.unit
    def test_discovers_openssf_baseline(self):
        """Test that openssf-baseline implementation is discovered."""
        implementations = discover_implementations()
        assert "openssf-baseline" in implementations

    @pytest.mark.unit
    def test_clear_cache_works(self):
        """Test that clear_cache resets the cache."""
        impl1 = discover_implementations()
        clear_cache()
        impl2 = discover_implementations()
        # Should be different dict objects after cache clear
        assert impl1 is not impl2


class TestGetImplementation:
    """Tests for get_implementation function."""

    @pytest.fixture(autouse=True)
    def clear_discovery_cache(self):
        """Clear cache before each test."""
        clear_cache()
        yield
        clear_cache()

    @pytest.mark.unit
    def test_get_existing_implementation(self):
        """Test getting an existing implementation by name."""
        impl = get_implementation("openssf-baseline")
        assert impl is not None
        assert impl.name == "openssf-baseline"

    @pytest.mark.unit
    def test_get_nonexistent_implementation(self):
        """Test getting a nonexistent implementation returns None."""
        impl = get_implementation("nonexistent-implementation")
        assert impl is None


class TestNoPluginVerification:
    """darnit does not verify plugin signatures (framework-design 6.6, Appendix C)."""

    @pytest.fixture(autouse=True)
    def clear_discovery_cache(self):
        clear_cache()
        yield
        clear_cache()

    @pytest.mark.unit
    def test_discovery_logs_no_verification_warning(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.DEBUG, logger="darnit"):
            implementations = discover_implementations()

        assert "openssf-baseline" in implementations
        assert [r.getMessage() for r in caplog.records if "verif" in r.getMessage().lower()] == []
        assert [r.getMessage() for r in caplog.records if r.name == "darnit.core.discovery" and r.levelno >= logging.WARNING] == []

    @pytest.mark.unit
    def test_discovery_writes_nothing_under_home(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))

        assert discover_implementations()
        assert get_implementation("openssf-baseline") is not None

        assert sorted(home.rglob("*")) == []


class _Named:
    """The five required protocol members, with a chosen implementation name."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.display_name = name
        self.version = "0.0.1"
        self.spec_version = "test"

    def get_framework_config_path(self) -> Path | None:
        return None


def _register_acme() -> _Named:
    return _Named("acme")


class TestEntryPointNames:
    """An implementation's name should equal its entry point name (framework-design 6.2)."""

    @pytest.fixture(autouse=True)
    def clear_discovery_cache(self):
        clear_cache()
        yield
        clear_cache()

    def _discover(self, monkeypatch: pytest.MonkeyPatch, *names: str) -> dict:
        from importlib.metadata import EntryPoint, EntryPoints

        eps = EntryPoints(
            EntryPoint(name=name, value=f"{__name__}:_register_acme", group="darnit.implementations") for name in names
        )
        monkeypatch.setattr("importlib.metadata.entry_points", lambda **kw: eps)
        return discover_implementations()

    @staticmethod
    def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
        return [
            r.getMessage() for r in caplog.records if r.name == "darnit.core.discovery" and r.levelno >= logging.WARNING
        ]

    @pytest.mark.unit
    def test_matching_names_log_no_warning(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="darnit"):
            implementations = self._discover(monkeypatch, "acme")

        assert list(implementations) == ["acme"]
        assert self._warnings(caplog) == []

    @pytest.mark.unit
    def test_mismatched_name_is_named_in_a_warning(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="darnit"):
            implementations = self._discover(monkeypatch, "acme-plugin")

        assert list(implementations) == ["acme"]
        (warning,) = self._warnings(caplog)
        assert "acme-plugin" in warning and "'acme'" in warning

    @pytest.mark.unit
    def test_second_implementation_with_the_same_name_is_named_in_a_warning(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="darnit"):
            self._discover(monkeypatch, "acme", "acme")

        assert self._warnings(caplog) == ["Entry point acme replaces the implementation already named 'acme'"]
