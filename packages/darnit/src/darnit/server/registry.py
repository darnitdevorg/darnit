"""Tool registry for MCP server configuration.

This module provides data classes for representing MCP tools and a registry
that can load tool definitions from TOML configuration files.

Supports three handler resolution modes:
1. builtin = "audit" — uses framework-provided generic tool
2. handler = "short_name" — looks up in handler registry
3. handler = "module.path:function_name" — imported under the module
   resolution policy (darnit or an installed implementation's package)
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_ANNOTATION_KEYS = frozenset({"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"})
_BUILTIN_ANNOTATIONS: dict[str, dict[str, bool]] = {
    "audit": {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
    "list_controls": {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
}


@dataclass
class ToolSpec:
    """Specification for an MCP tool.

    Attributes:
        name: The tool name as it will appear in MCP
        handler: Import path in format "module.path:function_name" (or empty for builtins)
        description: Human-readable description of what the tool does
        parameters: Optional parameter overrides or metadata
        builtin: Built-in tool name ("audit" or "list_controls")
        annotations: Optional MCP ToolAnnotations hints
    """

    name: str
    handler: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)
    builtin: str | None = None
    annotations: dict[str, bool] | None = None


@dataclass
class ToolRegistry:
    """Registry of discovered MCP tools.

    The registry can be populated from TOML configuration files and provides
    methods for loading tool handlers dynamically.
    """

    tools: dict[str, ToolSpec] = field(default_factory=dict)

    @classmethod
    def from_toml(cls, config: dict[str, Any]) -> ToolRegistry:
        """Load tools from a parsed TOML config dict.

        Expects config to have an [mcp.tools] section where each key
        is a tool name and the value contains handler or builtin.

        Example TOML:
            [mcp]
            name = "my-server"

            # Custom handler tool
            [mcp.tools.my_tool]
            handler = "mypackage.tools:my_function"
            description = "Does something useful"

            # Built-in tool (no Python code needed)
            [mcp.tools.audit]
            builtin = "audit"
            description = "Run compliance audit"

        Args:
            config: Parsed TOML configuration dictionary

        Returns:
            ToolRegistry populated with discovered tools
        """
        registry = cls()
        mcp_config = config.get("mcp", {})
        tools_config = mcp_config.get("tools", {})

        for name, spec in tools_config.items():
            if not isinstance(spec, dict):
                continue

            builtin = spec.get("builtin")
            handler = spec.get("handler", "")

            # Must have either builtin or handler
            if not builtin and not handler:
                continue

            # Capture extra TOML keys as tool config (beyond reserved keys)
            reserved_keys = {"handler", "description", "builtin", "parameters", "annotations"}
            extra_config = {k: v for k, v in spec.items() if k not in reserved_keys}
            # Merge explicit [parameters] sub-table with top-level extras
            parameters = spec.get("parameters", {})
            parameters.update(extra_config)

            raw_annotations = spec.get("annotations")
            annotations: dict[str, bool] | None = None
            if raw_annotations is not None:
                if not isinstance(raw_annotations, dict):
                    raise ValueError(
                        f"Tool '{name}' annotations must be a table, got {type(raw_annotations).__name__}"
                    )
                unknown = sorted(set(raw_annotations) - _ANNOTATION_KEYS)
                if unknown:
                    raise ValueError(
                        f"Tool '{name}' has unknown annotation key(s): {', '.join(unknown)}"
                    )
                for k, v in raw_annotations.items():
                    if not isinstance(v, bool):
                        raise ValueError(
                            f"Tool '{name}' annotation '{k}' must be a boolean, got {type(v).__name__}"
                        )
                if raw_annotations:
                    annotations = dict(raw_annotations)
            elif builtin and builtin in _BUILTIN_ANNOTATIONS:
                annotations = dict(_BUILTIN_ANNOTATIONS[builtin])

            registry.tools[name] = ToolSpec(
                name=name,
                handler=handler,
                description=spec.get("description", ""),
                parameters=parameters,
                builtin=builtin,
                annotations=annotations,
            )

        return registry

    def load_handler(
        self,
        spec: ToolSpec,
        framework_name: str | None = None,
        framework_path: Path | None = None,
    ) -> Callable[..., Any]:
        """Dynamically import and return the handler function.

        Supports three formats:
        1. Built-in: builtin = "audit" - uses framework-provided generic tool
        2. Short name: "audit_openssf_baseline" - looks up in handler registry
        3. Module path: "module.path:function_name" - imported under the
           module resolution policy

        Args:
            spec: Tool specification containing the handler name or import path
            framework_name: Framework name for built-in tool binding

        Returns:
            The imported function

        Raises:
            HandlerImportRefused: If the module path is outside the module
                resolution policy (``darnit.core.handlers.resolve_module_path``)
            ValueError: If handler cannot be resolved
            ImportError: If module cannot be imported
            AttributeError: If function doesn't exist in module
        """
        # Built-in tool resolution
        if spec.builtin:
            return self._load_builtin(spec, framework_name, framework_path=framework_path)

        # If no colon, try to resolve from handler registry
        if ":" not in spec.handler:
            from darnit.core.handlers import get_handler_registry

            registry = get_handler_registry()
            handler = registry.get_handler(spec.handler)
            if handler is not None:
                return handler

            raise ValueError(
                f"Handler '{spec.handler}' not found in registry. "
                "Either register it via register_handlers() or use "
                "full module path 'module.path:function_name'"
            )

        from darnit.core.handlers import resolve_module_path

        return resolve_module_path(spec.handler)

    def _load_builtin(
        self,
        spec: ToolSpec,
        framework_name: str | None,
        framework_path: Path | None = None,
    ) -> Callable[..., Any]:
        """Load a built-in tool and bind it to a framework.

        Built-in tools receive the framework name (and optional TOML path) as
        bound parameters so they know which TOML config to load.

        Args:
            spec: Tool specification with builtin field
            framework_name: Framework name to bind
            framework_path: Optional path to the server's framework TOML

        Returns:
            Callable with framework_name pre-bound

        Raises:
            ValueError: If builtin name is not recognized
        """
        import functools
        import inspect

        from darnit.server.tools import BUILTIN_TOOLS

        builtin_name = spec.builtin
        if builtin_name not in BUILTIN_TOOLS:
            available = ", ".join(sorted(BUILTIN_TOOLS.keys()))
            raise ValueError(
                f"Unknown builtin tool '{builtin_name}'. "
                f"Available builtins: {available}"
            )

        base_fn = BUILTIN_TOOLS[builtin_name]

        if not framework_name:
            raise ValueError(
                f"Built-in tool '{builtin_name}' requires a framework name. "
                "Ensure [metadata] name is set in the TOML config."
            )

        sig = inspect.signature(base_fn)
        accepts_path = "_framework_path" in sig.parameters

        # Create a wrapper that injects _framework_name (and _framework_path when supported)
        @functools.wraps(base_fn)
        async def bound_handler(**kwargs):
            kwargs["_framework_name"] = framework_name
            if accepts_path and framework_path is not None:
                kwargs["_framework_path"] = framework_path
            return await base_fn(**kwargs)

        # functools.wraps makes inspect.signature follow __wrapped__ back to
        # base_fn, which still lists internal bound parameters. Newer FastMCP
        # rejects any tool parameter starting with '_', so strip them from the
        # exposed signature (same approach as _bind_tool_config).
        hidden = {"_framework_name", "_framework_path"}
        bound_handler.__signature__ = sig.replace(
            parameters=[
                p
                for name, p in sig.parameters.items()
                if name not in hidden
            ]
        )

        return bound_handler

    def get_tool(self, name: str) -> ToolSpec | None:
        """Get a tool spec by name.

        Args:
            name: Tool name to look up

        Returns:
            ToolSpec if found, None otherwise
        """
        return self.tools.get(name)

    def list_tools(self) -> list[str]:
        """Get list of all registered tool names.

        Returns:
            List of tool names
        """
        return list(self.tools.keys())
