"""Tests for darnit-hello reference plugin."""

from __future__ import annotations

from typing import Any

import pytest
from darnit_hello import HelloImplementation, get_framework_path, register

from darnit.core.plugin import ComplianceImplementation


def _framework_controls(impl: HelloImplementation) -> list[Any]:
    from darnit.config import load_controls_from_framework
    from darnit.config.merger import load_framework_config

    config_path = impl.get_framework_config_path()
    assert config_path is not None
    return load_controls_from_framework(load_framework_config(config_path))


class TestHelloImplementation:
    @pytest.fixture
    def impl(self) -> HelloImplementation:
        return HelloImplementation()

    @pytest.mark.unit
    def test_properties(self, impl: HelloImplementation) -> None:
        assert impl.name == "hello"
        assert impl.display_name == "Hello — Minimal Darnit Plugin"
        assert impl.version == "0.1.0"
        assert impl.spec_version == "hello v0.1"

    @pytest.mark.unit
    def test_is_compliance_implementation(self, impl: HelloImplementation) -> None:
        assert isinstance(impl, ComplianceImplementation)

    @pytest.mark.unit
    def test_get_framework_config_path(self, impl: HelloImplementation) -> None:
        path = impl.get_framework_config_path()
        assert path is not None
        assert path.is_file()
        assert path.name == "hello.toml"
        assert path.parent.name == "darnit_hello"

    @pytest.mark.unit
    def test_register_handlers_is_noop(self, impl: HelloImplementation) -> None:
        assert impl.register_handlers() is None

    @pytest.mark.unit
    def test_framework_toml_controls(self, impl: HelloImplementation) -> None:
        controls = {control.control_id: control for control in _framework_controls(impl)}
        assert set(controls) == {"HELLO-01.01", "HELLO-02.01"}

        readme = controls["HELLO-01.01"]
        assert readme.name == "ReadmeExists"
        assert readme.level == 1
        assert readme.domain == "HELLO"

        license_control = controls["HELLO-02.01"]
        assert license_control.name == "LicenseExists"
        assert license_control.level == 1
        assert license_control.domain == "HELLO"

    @pytest.mark.unit
    def test_license_control_allows_a_presence_step_to_conclude(self, impl: HelloImplementation) -> None:
        from darnit.sieve.handler_registry import effective_outcomes, get_sieve_handler_registry

        controls = {control.control_id: control for control in _framework_controls(impl)}
        invocations = controls["HELLO-02.01"].metadata["handler_invocations"]
        info = get_sieve_handler_registry().get(invocations[0].handler)
        assert info is not None
        assert "pass" in effective_outcomes(info, invocations[0])


class TestHelloDiscoveryEntryPoints:
    @pytest.mark.unit
    def test_register_returns_instance(self) -> None:
        instance = register()
        assert isinstance(instance, HelloImplementation)
        assert instance.name == "hello"

    @pytest.mark.unit
    def test_get_framework_path_returns_existing_file(self) -> None:
        path = get_framework_path()
        assert path.is_file()
        assert path.name == "hello.toml"
        assert path.parent.name == "darnit_hello"
