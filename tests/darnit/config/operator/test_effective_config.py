"""Operator configuration applied to the effective configuration (T018, T019)."""

from __future__ import annotations

import pytest

from darnit.config.framework_schema import (
    ControlConfig,
    FrameworkConfig,
    FrameworkMetadata,
    HandlerInvocation,
    LocatorConfig,
    McpServerConfig,
    StoreBlock,
    StoresConfig,
)
from darnit.config.merger import merge_configs
from darnit.config.operator.schema import OperatorConfig


def _framework() -> FrameworkConfig:
    return FrameworkConfig(
        metadata=FrameworkMetadata(name="test-framework", display_name="Test", version="1.0.0"),
        controls={
            "TEST-01": ControlConfig(
                name="One",
                level=1,
                domain="AC",
                description="First",
                passes=[HandlerInvocation(handler="file_exists", files=["ONE.md"])],
            ),
            "TEST-02": ControlConfig(name="Two", level=1, domain="AC", description="Second"),
        },
        mcp_servers={
            "shared": McpServerConfig(command=["framework-shared"]),
            "framework-only": McpServerConfig(command=["framework-only"]),
        },
        stores=StoresConfig(report=StoreBlock(backend="filesystem"), cache=StoreBlock(backend="filesystem")),
    )


def _operator(**data) -> OperatorConfig:
    return OperatorConfig.model_validate({"schema_version": 1, **data})


@pytest.mark.unit
def test_without_operator_config_nothing_changes() -> None:
    effective = merge_configs(_framework())
    assert effective.controls["TEST-01"].passes_config[0]["files"] == ["ONE.md"]
    assert set(effective.mcp_servers) == {"shared", "framework-only"}


@pytest.mark.unit
def test_operator_passes_replace_control_passes() -> None:
    operator = _operator(controls={"TEST-01": {"passes": [{"handler": "file_exists", "files": ["OPERATOR.md"]}]}})
    effective = merge_configs(_framework(), operator=operator)

    passes = effective.controls["TEST-01"].passes_config
    assert [p["handler"] for p in passes] == ["file_exists"]
    assert passes[0]["files"] == ["OPERATOR.md"]
    assert effective.controls["TEST-02"].passes_config is None


@pytest.mark.unit
def test_operator_passes_resolve_use_locator_from_framework_control() -> None:
    framework = _framework()
    framework.controls["TEST-01"].locator = LocatorConfig(discover=["README.md"])
    operator = _operator(controls={"TEST-01": {"passes": [{"handler": "file_exists", "use_locator": True}]}})

    effective = merge_configs(framework, operator=operator)
    control = effective.controls["TEST-01"]
    assert control.steps_from_operator is True
    passes = control.passes_config
    assert passes is not None
    assert len(passes) == 1
    assert passes[0]["handler"] == "file_exists"
    assert passes[0]["files"] == ["README.md"]


@pytest.mark.unit
@pytest.mark.parametrize("files", [["EXPLICIT.md"], []])
def test_operator_passes_explicit_files_override_locator(files: list[str]) -> None:
    framework = _framework()
    framework.controls["TEST-01"].locator = LocatorConfig(discover=["README.md"])
    operator = _operator(
        controls={"TEST-01": {"passes": [{"handler": "file_exists", "use_locator": True, "files": files}]}}
    )

    control = merge_configs(framework, operator=operator).controls["TEST-01"]
    assert control.steps_from_operator is True
    passes = control.passes_config
    assert passes is not None
    assert len(passes) == 1
    assert passes[0]["handler"] == "file_exists"
    assert passes[0]["files"] == files


@pytest.mark.unit
def test_operator_passes_resolve_use_locator_from_custom_control() -> None:
    framework = _framework()
    framework.controls["TEST-01"].locator = LocatorConfig(discover=["FRAMEWORK.md"])
    operator = _operator(
        custom_controls={
            "TEST-01": {
                "name": "Custom",
                "description": "Replaces framework control",
                "level": 1,
                "domain": "OP",
                "locator": {"discover": ["CUSTOM.md"]},
                "passes": [{"handler": "manual"}],
            }
        },
        controls={"TEST-01": {"passes": [{"handler": "file_exists", "use_locator": True}]}},
    )

    control = merge_configs(framework, operator=operator).controls["TEST-01"]
    assert control.steps_from_operator is True
    passes = control.passes_config
    assert passes is not None
    assert len(passes) == 1
    assert passes[0]["handler"] == "file_exists"
    assert passes[0]["files"] == ["CUSTOM.md"]


@pytest.mark.unit
@pytest.mark.parametrize("locator", [None, {"discover": []}])
def test_operator_passes_use_custom_control_locator_without_framework_fallback(
    locator: dict[str, list[str]] | None,
) -> None:
    framework = _framework()
    framework.controls["TEST-01"].locator = LocatorConfig(discover=["FRAMEWORK.md"])
    custom_control: dict[str, object] = {
        "name": "Custom",
        "description": "Replaces framework control",
        "level": 1,
        "domain": "OP",
        "passes": [{"handler": "manual"}],
    }
    if locator is not None:
        custom_control["locator"] = locator
    operator = _operator(
        custom_controls={"TEST-01": custom_control},
        controls={"TEST-01": {"passes": [{"handler": "file_exists", "use_locator": True}]}},
    )

    control = merge_configs(framework, operator=operator).controls["TEST-01"]
    assert control.steps_from_operator is True
    passes = control.passes_config
    assert passes is not None
    assert len(passes) == 1
    assert passes[0]["handler"] == "file_exists"
    assert passes[0]["use_locator"] is True
    assert "files" not in passes[0]


@pytest.mark.unit
def test_operator_control_for_another_framework_is_ignored() -> None:
    operator = _operator(controls={"OTHER-01": {"passes": [{"handler": "manual"}]}})
    effective = merge_configs(_framework(), operator=operator)
    assert "OTHER-01" not in effective.controls


@pytest.mark.unit
def test_operator_custom_controls_are_added() -> None:
    operator = _operator(
        custom_controls={
            "OPS-01": {
                "name": "OperatorCheck",
                "description": "Operator-defined check",
                "level": 1,
                "domain": "OP",
                "passes": [{"handler": "file_exists", "files": ["OPS.md"]}],
            }
        }
    )
    effective = merge_configs(_framework(), operator=operator)

    custom = effective.controls["OPS-01"]
    assert custom.name == "OperatorCheck"
    assert custom.passes_config[0]["files"] == ["OPS.md"]


@pytest.mark.unit
def test_operator_mcp_servers_replace_by_name() -> None:
    operator = _operator(mcp_servers={"shared": {"command": ["operator-shared"]}, "extra": {"command": ["x"]}})
    effective = merge_configs(_framework(), operator=operator)

    assert effective.mcp_servers["shared"].command == ["operator-shared"]
    assert effective.mcp_servers["framework-only"].command == ["framework-only"]
    assert effective.mcp_servers["extra"].command == ["x"]


@pytest.mark.unit
def test_operator_stores_override_per_kind() -> None:
    operator = _operator(stores={"report": {"backend": "operator-backend"}})
    effective = merge_configs(_framework(), operator=operator)

    assert effective.stores.report.backend == "operator-backend"
    assert effective.stores.cache.backend == "filesystem"


@pytest.mark.unit
def test_plugins_allowed_refuses_other_frameworks() -> None:
    with pytest.raises(ValueError, match="plugins.allowed"):
        merge_configs(_framework(), operator=_operator(plugins={"allowed": ["openssf-baseline"]}))

    effective = merge_configs(_framework(), operator=_operator(plugins={"allowed": ["test-framework"]}))
    assert effective.framework_name == "test-framework"
