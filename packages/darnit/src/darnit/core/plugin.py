"""Plugin system for darnit compliance implementations.

This module defines the protocol that compliance implementations must follow
to be discovered and used by the darnit framework.

Implementations register via Python entry points under 'darnit.implementations'.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@dataclass
class ControlSpec:
    """Specification for a compliance control.

    This is a framework-level definition that implementations provide.

    Level and domain are regular fields for backward compatibility, but are
    also copied into the tags dict for uniform filtering. This allows frameworks
    to filter on any tag key (including level and domain) uniformly.

    The tags dict can hold additional key-value pairs beyond level/domain,
    enabling flexible filtering like --tags severity>=7.0 or --tags category=auth.
    """
    control_id: str
    name: str
    description: str
    level: int | None  # Maturity level (1, 2, 3) - None if framework doesn't use levels
    domain: str | None  # Domain code (e.g., "AC", "VM") - None if not applicable
    metadata: dict[str, Any]
    tags: dict[str, Any] = field(default_factory=dict)  # Additional tags for filtering

    def __post_init__(self):
        """Copy level/domain to tags for uniform filtering."""
        if self.level is not None:
            self.tags["level"] = self.level
        if self.domain is not None:
            self.tags["domain"] = self.domain


@runtime_checkable
class ComplianceImplementation(Protocol):
    """Protocol for compliance check implementations.

    Implementations must provide this interface to be discoverable
    by the darnit framework.

    Example:
        class OSPSBaselineImplementation:
            name = "openssf-baseline"
            display_name = "OpenSSF Baseline"
            version = "0.1.0"
            spec_version = "OSPS v2025.10.10"

            def get_framework_config_path(self) -> Path | None:
                ...
    """

    @property
    def name(self) -> str:
        """Unique identifier for this implementation (e.g., 'openssf-baseline')."""
        ...

    @property
    def display_name(self) -> str:
        """Human-readable name (e.g., 'OpenSSF Baseline')."""
        ...

    @property
    def version(self) -> str:
        """Implementation version (e.g., '0.1.0')."""
        ...

    @property
    def spec_version(self) -> str:
        """Specification version this implements (e.g., 'OSPS v2025.10.10')."""
        ...

    def get_framework_config_path(self) -> Path | None:
        """Get path to the framework configuration file (e.g., TOML).

        This method enables the framework to locate implementation-specific
        configuration files without hardcoding paths or importing implementation
        packages directly.

        Returns:
            Path to the framework config file, or None if not applicable.

        Example:
            # In openssf-baseline implementation:
            def get_framework_config_path(self) -> Path | None:
                from importlib.resources import files
                return Path(str(files(__package__) / "openssf-baseline.toml"))
        """
        ...

    # -------------------------------------------------------------------------
    # Optional action handlers (NOT part of the Protocol — checked via hasattr)
    #
    # Plugins may implement any of these to participate in the three main
    # actions. The framework calls hasattr() before invoking them, so a plugin
    # that only does checks does not need to implement the others.
    #
    # def register_handlers(self) -> None: ...
    #     The handler hook: registers sieve step types and MCP tool handlers
    #     (framework-design 6.4). register_sieve_handlers() is still called
    #     for compatibility, but is not a supported name for new plugins.
    # def get_check_handlers(self) -> dict[str, Any]: ...
    # def get_context_handlers(self) -> dict[str, Any]: ...
    # def get_remediation_handlers(self) -> dict[str, Any]: ...
    # def get_remediation_scan_values(self, local_path: str) -> dict[str, str]: ...
    # def get_audit_profiles(self) -> dict[str, Any] | None: ...
    # def format_sarif(
    #     self,
    #     owner: str,
    #     repo: str,
    #     local_path: str,
    #     level: int,
    #     default_branch: str,
    #     results: list[dict[str, Any]],
    #     summary: dict[str, int],
    #     compliance: dict[int, bool],
    # ) -> dict[str, Any]: ...
    # -------------------------------------------------------------------------


__all__ = [
    "ControlSpec",
    "ComplianceImplementation",
]
