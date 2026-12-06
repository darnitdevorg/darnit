"""Tests for darnit_baseline implementation."""

import importlib

import pytest

from darnit.core.plugin import ComplianceImplementation
from darnit_baseline import register
from darnit_baseline.implementation import OSPSBaselineImplementation


def _framework_controls(impl):
    """Controls as the audit loads them, from the implementation's framework TOML."""
    from darnit.config import load_controls_from_framework
    from darnit.config.merger import load_framework_config

    return load_controls_from_framework(load_framework_config(impl.get_framework_config_path()))


class TestOSPSBaselineImplementation:
    """Tests for OSPSBaselineImplementation class."""

    @pytest.fixture
    def impl(self):
        """Create an implementation instance."""
        return OSPSBaselineImplementation()

    @pytest.mark.unit
    def test_properties(self, impl):
        """Test implementation properties."""
        from importlib.metadata import version as get_package_version

        assert impl.name == "openssf-baseline"
        assert impl.display_name == "OpenSSF Baseline"
        assert impl.version == get_package_version("darnit-baseline")
        assert impl.spec_version == "OSPS v2026.02.19"

    @pytest.mark.unit
    def test_is_compliance_implementation(self, impl):
        """Test implementation satisfies protocol."""
        assert isinstance(impl, ComplianceImplementation)

    @pytest.mark.unit
    def test_framework_toml_has_controls_at_every_level(self, impl):
        """The framework TOML defines controls at all three levels."""
        controls = _framework_controls(impl)
        assert len(controls) > 0
        levels = {c.level for c in controls}
        assert {1, 2, 3} <= levels

    @pytest.mark.unit
    def test_control_ids_are_osps_format(self, impl):
        """Every control in the OpenSSF Baseline framework is an OSPS control.

        A non-OSPS control would be evaluated, counted, and attested as part
        of every Baseline audit (#466: STAGE1-REF-SECURITY-01 did this).
        Test-only controls belong in test fixture frameworks.
        """
        controls = _framework_controls(impl)
        for control in controls:
            # Format: OSPS-XX-NN.NN
            assert control.control_id.startswith("OSPS-"), f"Non-OSPS control id {control.control_id!r}"
            parts = control.control_id.split("-")
            assert len(parts) >= 3  # OSPS, domain, number

    @pytest.mark.unit
    def test_control_domains(self, impl):
        """Test controls have valid domains."""
        controls = _framework_controls(impl)
        valid_domains = {"AC", "BR", "DO", "GV", "LE", "QA", "SA", "VM"}
        for control in controls:
            assert control.domain in valid_domains, f"Invalid domain: {control.domain}"


class TestHandlerRegistration:
    """Tests for auto-registration of handlers."""

    @pytest.fixture(autouse=True)
    def clear_registry(self):
        """Clear handler registry before each test."""
        from darnit.core.handlers import get_handler_registry

        registry = get_handler_registry()
        registry.clear()
        yield
        registry.clear()

    @pytest.mark.skipif(
        importlib.util.find_spec("tree_sitter_language_pack") is None,
        reason="tree-sitter-language-pack not installed",
    )
    @pytest.mark.unit
    def test_register_handlers_adds_tools(self):
        """Test register_handlers adds tool handlers to registry."""
        from darnit.core.handlers import get_handler_registry

        impl = OSPSBaselineImplementation()
        impl.register_handlers()

        registry = get_handler_registry()

        # Check some specific handlers exist
        for name in ("audit_openssf_baseline", "create_security_policy", "enable_branch_protection"):
            assert registry.get_handler_info(name) is not None, name

    @pytest.mark.skipif(
        importlib.util.find_spec("tree_sitter_language_pack") is None,
        reason="tree-sitter-language-pack not installed",
    )
    @pytest.mark.unit
    def test_handlers_have_plugin_context(self):
        """Test registered handlers have correct plugin context."""
        from darnit.core.handlers import get_handler_registry

        impl = OSPSBaselineImplementation()
        impl.register_handlers()

        registry = get_handler_registry()
        handler_info = registry.get_handler_info("audit_openssf_baseline")

        assert handler_info is not None
        assert handler_info.plugin == "openssf-baseline"

    @pytest.mark.unit
    def test_register_handlers_succeeds_even_when_language_pack_download_fails(self, monkeypatch):
        """#716: language pack download failure must not crash baseline handler registration."""
        import sys

        class BrokenLanguagePack:
            def __getattr__(self, name):
                raise RuntimeError("504 Gateway Timeout: failed to download parsers")

        monkeypatch.setitem(sys.modules, "tree_sitter_language_pack", BrokenLanguagePack())
        impl = OSPSBaselineImplementation()
        # Must not raise
        impl.register_handlers()

        from darnit.sieve.handler_registry import get_sieve_handler_registry

        sieve_registry = get_sieve_handler_registry()
        assert sieve_registry.get("github_branch_protection") is not None
        assert sieve_registry.get("generate_threat_model") is not None

    @pytest.mark.unit
    def test_generate_threat_model_accepts_extra_excludes_step_key(self):
        """TOML validation must allow extra_excludes on generate_threat_model steps."""
        from darnit.config.control_loader import validate_remediation_steps
        from darnit.config.framework_schema import HandlerInvocation
        from darnit.sieve.handler_registry import get_sieve_handler_registry

        impl = OSPSBaselineImplementation()
        impl.register_handlers()

        info = get_sieve_handler_registry().get("generate_threat_model")
        assert info is not None
        assert info.settings is not None
        assert "extra_excludes" in info.settings

        inv = HandlerInvocation(
            handler="generate_threat_model",
            path="docs/threatmodel/SUMMARY.md",
            extra_excludes=["generated", "vendor_custom"],
        )
        validate_remediation_steps("openssf-baseline", "OSPS-SA-03.02", [inv])


class TestRegisterFunction:
    """Tests for the register() entry point function."""

    @pytest.mark.unit
    def test_register_returns_implementation(self):
        """Test register() returns an OSPSBaselineImplementation."""
        impl = register()
        assert isinstance(impl, OSPSBaselineImplementation)
