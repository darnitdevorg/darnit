"""Tests for AmberImplementation plugin protocol compliance."""

import importlib.metadata

from darnit_amber.implementation import AmberImplementation


def _framework_controls(impl):
    """Controls as the audit loads them, from the implementation's framework TOML."""
    from darnit.config import load_controls_from_framework
    from darnit.config.merger import load_framework_config

    return load_controls_from_framework(load_framework_config(impl.get_framework_config_path()))


class TestAmberImplementation:
    """Tests that AmberImplementation satisfies the plugin protocol."""

    def setup_method(self):
        self.impl = AmberImplementation()

    def test_name(self) -> None:
        assert self.impl.name == "amber"

    def test_display_name(self) -> None:
        assert len(self.impl.display_name) > 0

    def test_version_matches_package_metadata(self) -> None:
        assert self.impl.version == importlib.metadata.version("darnit-amber")

    def test_framework_toml_defines_seven_controls(self) -> None:
        assert len(_framework_controls(self.impl)) == 7

    def test_control_ids(self) -> None:
        ids = {c.control_id for c in _framework_controls(self.impl)}
        assert ids == {"RE-01.01", "RE-01.02", "RE-02.01", "RE-02.02", "RE-02.03", "RE-02.04", "RE-03.01"}

    def test_control_levels(self) -> None:
        levels = {c.control_id: c.level for c in _framework_controls(self.impl)}
        assert levels == {
            "RE-01.01": 1,
            "RE-01.02": 1,
            "RE-02.01": 2,
            "RE-02.02": 2,
            "RE-02.03": 2,
            "RE-02.04": 2,
            "RE-03.01": 3,
        }

    def test_framework_config_path_exists(self) -> None:
        path = self.impl.get_framework_config_path()
        assert path is not None
        assert path.exists()

    def test_check_handlers_covers_all_controls(self) -> None:
        from darnit.sieve.handler_registry import (
            get_sieve_handler_registry,
            reset_sieve_handler_registry,
        )

        reset_sieve_handler_registry()
        self.impl.register_handlers()
        registry = get_sieve_handler_registry()
        expected = {
            "repro_deps_pinned",
            "repro_build_env_declared",
            "repro_hermetic_build",
            "repro_provenance_exists",
            "repro_bit_for_bit",
            "repro_witness_attestation",
            "repro_run_verified",
        }
        for name in expected:
            assert registry.get(name) is not None, f"{name} not registered"

    def test_verify_is_registered_as_an_mcp_tool(self) -> None:
        import tomllib

        from darnit_amber.tools import verify_amber_run

        from darnit.core.handlers import get_handler_registry

        self.impl.register_handlers()
        self.impl.register_handlers()  # safe to call again
        assert get_handler_registry().get_handler("verify_amber_run") is verify_amber_run

        config = tomllib.loads(self.impl.get_framework_config_path().read_text())
        assert config["mcp"]["tools"]["verify_amber_run"]["handler"] == "verify_amber_run"

    def test_all_check_handlers_are_callable(self) -> None:
        from darnit.sieve.handler_registry import (
            get_sieve_handler_registry,
            reset_sieve_handler_registry,
        )

        reset_sieve_handler_registry()
        self.impl.register_handlers()
        registry = get_sieve_handler_registry()
        for name in [
            "repro_deps_pinned",
            "repro_build_env_declared",
            "repro_hermetic_build",
            "repro_provenance_exists",
            "repro_bit_for_bit",
            "repro_witness_attestation",
        ]:
            info = registry.get(name)
            assert info is not None and callable(info.fn), f"{name} not callable"
