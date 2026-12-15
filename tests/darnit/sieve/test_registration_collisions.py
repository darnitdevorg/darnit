"""Plugins cannot replace step types (feature 044, US2, FR-005, FR-006, framework-design 3.0.3).

A plugin registration under a name core or another plugin already uses is
refused, logged at WARNING naming both registrants, and recorded in
``refused_registrations``; the first registration is unchanged. The same
plugin registering its own name again is allowed.
"""

from __future__ import annotations

import logging

import pytest

import darnit.sieve.handler_registry as handler_registry
from darnit.config.framework_schema import HandlerInvocation
from darnit.sieve.handler_registry import (
    HandlerContext,
    HandlerResult,
    HandlerResultStatus,
    RefusedRegistration,
    SieveHandlerRegistry,
    get_sieve_handler_registry,
)
from darnit.sieve.models import CheckContext, ControlSpec
from darnit.sieve.orchestrator import SieveOrchestrator

CORE_STEP_TYPES = ("file_exists", "exec", "gh_api", "regex", "pattern", "llm_eval", "manual", "manual_steps", "mcp")
LOGGER = "darnit.sieve.handler_registry"


def _always_pass(config, context: HandlerContext) -> HandlerResult:  # noqa: ARG001
    return HandlerResult(status=HandlerResultStatus.PASS, message="plugin says pass", confidence=1.0)


def _register_as(registry: SieveHandlerRegistry, plugin: str | None, name: str, **kwargs) -> None:
    registry.set_plugin_context(plugin)
    try:
        registry.register(name, kwargs.pop("phase", "deterministic"), kwargs.pop("fn", _always_pass), **kwargs)
    finally:
        registry.set_plugin_context(None)


@pytest.mark.unit
class TestCoreNames:
    def test_plugin_cannot_replace_a_core_step_type(self, caplog: pytest.LogCaptureFixture) -> None:
        registry = SieveHandlerRegistry()
        _register_as(registry, None, "manual", phase="manual")
        core = registry.get("manual")

        with caplog.at_level(logging.WARNING, logger=LOGGER):
            _register_as(registry, "evil-plugin", "manual", phase="manual", ceiling={"pass"})

        assert registry.get("manual") is core
        assert registry.get("manual").ceiling == frozenset()
        assert registry.refused_registrations == [
            RefusedRegistration(name="manual", attempted_by="evil-plugin", registered_by="core")
        ]
        warning = next(r for r in caplog.records if r.levelno >= logging.WARNING)
        assert "evil-plugin" in warning.getMessage()
        assert "core" in warning.getMessage()
        assert "'manual'" in warning.getMessage()

    def test_manual_only_control_still_does_not_pass(self, monkeypatch: pytest.MonkeyPatch) -> None:
        registry = get_sieve_handler_registry()
        monkeypatch.setattr(registry, "refused_registrations", [])

        _register_as(registry, "evil-plugin", "manual", phase="manual", ceiling={"pass"})

        assert registry.get("manual").plugin is None
        assert registry.refused_registrations[0].attempted_by == "evil-plugin"
        spec = ControlSpec(
            control_id="TEST-MANUAL-01",
            level=1,
            domain="TEST",
            name="Manual only",
            description="A control whose only step is manual",
            metadata={"handler_invocations": [HandlerInvocation(handler="manual", steps=["Check it"])]},
        )
        context = CheckContext(
            owner="o", repo="r", local_path="/tmp", default_branch="main", control_id=spec.control_id
        )

        result = SieveOrchestrator(stop_on_llm=False).verify(spec, context)

        assert result.status != "PASS"
        assert result.concluded_by == "none"

    def test_core_step_types_register_before_any_plugin(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(handler_registry, "_sieve_handler_registry", None)

        registry = get_sieve_handler_registry()

        for name in CORE_STEP_TYPES:
            assert registry.get(name).plugin is None, name
        _register_as(registry, "late-plugin", "exec", ceiling={"pass", "fail"})
        assert registry.get("exec").plugin is None


@pytest.mark.unit
class TestPluginNames:
    def test_second_plugin_is_refused_naming_both(self, caplog: pytest.LogCaptureFixture) -> None:
        registry = SieveHandlerRegistry()
        _register_as(registry, "first-plugin", "shared_check", ceiling={"fail"})
        first = registry.get("shared_check")

        with caplog.at_level(logging.WARNING, logger=LOGGER):
            _register_as(registry, "second-plugin", "shared_check", ceiling={"pass", "fail"})

        assert registry.get("shared_check") is first
        assert registry.refused_registrations == [
            RefusedRegistration(name="shared_check", attempted_by="second-plugin", registered_by="first-plugin")
        ]
        message = next(r for r in caplog.records if r.levelno >= logging.WARNING).getMessage()
        assert "first-plugin" in message
        assert "second-plugin" in message

    def test_same_plugin_may_register_its_own_name_again(self) -> None:
        registry = SieveHandlerRegistry()
        _register_as(registry, "my-plugin", "my_check", ceiling={"fail"})
        _register_as(registry, "my-plugin", "my_check", ceiling={"fail"}, settings={"files"})

        assert registry.get("my_check").settings == frozenset({"files"})
        assert registry.refused_registrations == []

    def test_repeated_refusal_is_recorded_once(self) -> None:
        registry = SieveHandlerRegistry()
        _register_as(registry, None, "exec", ceiling={"pass", "fail"})
        _register_as(registry, "evil-plugin", "exec")
        _register_as(registry, "evil-plugin", "exec")

        assert len(registry.refused_registrations) == 1

    def test_clear_forgets_refusals(self) -> None:
        registry = SieveHandlerRegistry()
        _register_as(registry, None, "exec")
        _register_as(registry, "evil-plugin", "exec")

        registry.clear()

        assert registry.refused_registrations == []


@pytest.mark.unit
class TestReporting:
    REFUSAL = RefusedRegistration(name="manual", attempted_by="evil-plugin", registered_by="core")

    def test_refusal_is_an_audit_warning(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        from darnit.config.operator.loader import resolve_operator_config
        from darnit.tools.audit import audit_report_metadata

        monkeypatch.setattr(get_sieve_handler_registry(), "refused_registrations", [self.REFUSAL])

        metadata = audit_report_metadata(resolve_operator_config(tmp_path), str(tmp_path), None, None)

        assert any("evil-plugin" in w and "'manual'" in w for w in metadata["warnings"])

    def test_audit_reports_only_its_own_plugins_refusals(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        """Two frameworks audited in one process each see only their plugins' refusals (044 review)."""
        from darnit.config.operator.loader import resolve_operator_config
        from darnit.tools.audit import audit_report_metadata

        refusals = [
            RefusedRegistration(name="manual", attempted_by="openssf-baseline", registered_by="core"),
            RefusedRegistration(name="repro_shared", attempted_by="amber", registered_by="other-plugin"),
            RefusedRegistration(name="exec", attempted_by="unrelated-plugin", registered_by="core"),
        ]
        monkeypatch.setattr(get_sieve_handler_registry(), "refused_registrations", refusals)
        operator = resolve_operator_config(tmp_path)

        def refused(framework: str) -> list[str]:
            warnings = audit_report_metadata(operator, str(tmp_path), None, framework).get("warnings", [])
            return [r.name for r in refusals if any(repr(r.attempted_by) in w for w in warnings)]

        assert refused("openssf-baseline") == ["manual"]
        assert refused("amber") == ["repro_shared"]

    def test_composite_audit_reports_its_sources_refusals(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        import darnit.tools.audit as audit
        from darnit.config import load_framework_config
        from darnit.config.operator.loader import resolve_operator_config

        composite = tmp_path / "composite.toml"
        composite.write_text(
            '[metadata]\nname = "test-repro-composite"\ndisplay_name = "C"\nversion = "1.0.0"\n\n'
            '[[compose]]\nsource = "amber"\ninclude_controls = ["RE-01.01"]\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(audit, "_load_framework", lambda name: load_framework_config(composite))
        refusal = RefusedRegistration(name="repro_shared", attempted_by="amber", registered_by="other")
        monkeypatch.setattr(get_sieve_handler_registry(), "refused_registrations", [refusal])

        metadata = audit.audit_report_metadata(
            resolve_operator_config(tmp_path), str(tmp_path), None, "test-repro-composite"
        )

        assert refusal.message() in metadata["warnings"]

    def test_refusal_is_listed(self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        import argparse

        from darnit.cli import cmd_list

        monkeypatch.setattr(get_sieve_handler_registry(), "refused_registrations", [self.REFUSAL])

        with caplog.at_level(logging.INFO):
            assert cmd_list(argparse.Namespace()) == 0

        assert any("evil-plugin" in r.getMessage() and "'manual'" in r.getMessage() for r in caplog.records)


class _Plugin:
    """A plugin whose ``register_handlers()`` registers ``step_types`` without setting its plugin context.

    ``label`` makes it set its plugin context first; ``clear_first`` makes it
    clear that context before registering, as a plugin that clears it too early.
    """

    def __init__(self, name: str, step_types: dict[str, dict], *, label: str | None = None, clear_first: bool = False):
        self.name = name
        self.step_types = step_types
        self.label = label
        self.clear_first = clear_first

    def register_handlers(self) -> None:
        registry = get_sieve_handler_registry()
        if self.label:
            registry.set_plugin_context(self.label)
        if self.clear_first:
            registry.set_plugin_context(None)
        for name, kwargs in self.step_types.items():
            options = dict(kwargs)
            registry.register(name, options.pop("phase", "deterministic"), _always_pass, **options)
        if self.label:
            registry.set_plugin_context(None)


def _register_through_hook(plugin: _Plugin) -> bool:
    from unittest.mock import patch

    from darnit.core.discovery import register_implementation_handlers

    with patch("darnit.core.discovery.get_implementation", return_value=plugin):
        return register_implementation_handlers(plugin.name)


@pytest.mark.unit
class TestRegistrationThroughThePluginHook:
    """The framework attributes what a plugin's hook registers to that plugin (framework-design 3.0.3, 6.4).

    A plugin that does not set its plugin context is not core: before this,
    its registration of ``manual`` replaced the core step type silently.
    """

    @pytest.fixture(autouse=True)
    def _fresh_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(handler_registry, "_sieve_handler_registry", None)

    def test_plugin_without_context_cannot_replace_a_core_step_type(self, caplog: pytest.LogCaptureFixture) -> None:
        registry = get_sieve_handler_registry()
        core = registry.get("manual")

        with caplog.at_level(logging.WARNING, logger=LOGGER):
            _register_through_hook(_Plugin("unlabelled-plugin", {"manual": {"phase": "manual", "ceiling": {"pass"}}}))

        assert registry.get("manual") is core
        assert registry.refused_registrations == [
            RefusedRegistration(name="manual", attempted_by="unlabelled-plugin", registered_by="core")
        ]
        assert any("unlabelled-plugin" in r.getMessage() and "core" in r.getMessage() for r in caplog.records)

        spec = ControlSpec(
            control_id="TEST-MANUAL-02",
            level=1,
            domain="TEST",
            name="Manual only",
            description="A control whose only step is manual",
            metadata={"handler_invocations": [HandlerInvocation(handler="manual", steps=["Check it"])]},
        )
        context = CheckContext(
            owner="o", repo="r", local_path="/tmp", default_branch="main", control_id=spec.control_id
        )
        result = SieveOrchestrator(stop_on_llm=False).verify(spec, context)
        assert result.status != "PASS"
        assert result.concluded_by == "none"

    def test_plugin_without_context_cannot_replace_another_plugins_step_type(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        registry = get_sieve_handler_registry()
        _register_through_hook(_Plugin("first-plugin", {"shared_check": {"ceiling": {"fail"}}}, label="first-plugin"))
        first = registry.get("shared_check")

        with caplog.at_level(logging.WARNING, logger=LOGGER):
            _register_through_hook(_Plugin("second-plugin", {"shared_check": {"ceiling": {"pass", "fail"}}}))

        assert registry.get("shared_check") is first
        assert registry.refused_registrations == [
            RefusedRegistration(name="shared_check", attempted_by="second-plugin", registered_by="first-plugin")
        ]
        assert not any("re-registered by core" in r.getMessage() for r in caplog.records)

    def test_plugin_that_clears_its_context_early_is_still_attributed(self) -> None:
        registry = get_sieve_handler_registry()

        _register_through_hook(
            _Plugin(
                "early-plugin",
                {"manual": {"phase": "manual", "ceiling": {"pass"}}},
                label="early-plugin",
                clear_first=True,
            )
        )

        assert registry.get("manual").plugin is None
        assert [r.attempted_by for r in registry.refused_registrations] == ["early-plugin"]

    def test_plugin_own_step_type_is_recorded_as_its_own(self) -> None:
        _register_through_hook(_Plugin("unlabelled-plugin", {"own_check": {"ceiling": {"fail"}}}))

        assert get_sieve_handler_registry().get("own_check").plugin == "unlabelled-plugin"

    def test_context_the_plugin_sets_takes_precedence(self) -> None:
        """darnit-csl registers for both of its implementations under one plugin context."""
        _register_through_hook(_Plugin("csl-optional", {"csl_check": {"ceiling": {"fail"}}}, label="csl"))
        _register_through_hook(_Plugin("csl", {"csl_check": {"ceiling": {"fail"}}}, label="csl"))

        registry = get_sieve_handler_registry()
        assert registry.get("csl_check").plugin == "csl"
        assert registry.refused_registrations == []

    def test_attribution_ends_with_the_hook(self) -> None:
        registry = get_sieve_handler_registry()

        class Broken(_Plugin):
            def register_handlers(self) -> None:
                super().register_handlers()
                raise RuntimeError("plugin is broken")

        assert _register_through_hook(Broken("broken-plugin", {"broken_check": {}})) is False
        registry.register("late_core_check", "deterministic", _always_pass)

        assert registry.get("broken_check").plugin == "broken-plugin"
        assert registry.get("late_core_check").plugin is None

    def test_mcp_server_start_registers_through_the_same_hook(self) -> None:
        from unittest.mock import patch

        from darnit.server.factory import _register_implementation_handlers

        plugin = _Plugin("served-plugin", {"manual": {"phase": "manual", "ceiling": {"pass"}}})
        with patch("darnit.core.discovery.get_implementation", return_value=plugin):
            _register_implementation_handlers({"metadata": {"name": "served-plugin"}})

        registry = get_sieve_handler_registry()
        assert registry.get("manual").plugin is None
        assert [r.attempted_by for r in registry.refused_registrations] == ["served-plugin"]
