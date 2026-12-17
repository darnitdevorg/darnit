"""Sieve handlers for darnit-pqc (#840).

``pqc_inventory`` registers with ``ceiling=set()`` (evidence only) so PQ-01 never
concludes PASS or claims that a cryptographic inventory is complete.
"""

from __future__ import annotations

from typing import Any

from darnit.sieve.handler_registry import (
    HandlerContext,
    HandlerResult,
    HandlerResultStatus,
    get_sieve_handler_registry,
)

from .inventory import build_inventory


def pqc_inventory_handler(config: dict[str, Any], context: HandlerContext) -> HandlerResult:
    """Gather normalized cryptographic assets and scan coverage as evidence."""
    cbom_paths = config.get("cbom_paths")
    if isinstance(cbom_paths, str):
        cbom_paths = [cbom_paths]
    coverage_threshold = float(config.get("coverage_threshold", 0.5))
    timeout_s = int(config.get("timeout_s", 120))

    inv = build_inventory(
        context.local_path,
        cbom_paths=cbom_paths,
        coverage_threshold=coverage_threshold,
        timeout_s=timeout_s,
    )

    evidence: dict[str, Any] = {
        "assets": [asset.to_dict() for asset in inv.assets],
        "asset_count": len(inv.assets),
        "coverage": inv.coverage,
        "sources": inv.coverage.get("sources", []),
    }
    if inv.reason:
        evidence["reason"] = inv.reason

    if inv.error_class:
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message=inv.summary_message,
            evidence=evidence,
            error_class=inv.error_class,
        )

    # Evidence-only handler (ceiling=set()): always returns INCONCLUSIVE rather than
    # PASS or WARN so incomplete_evidence is never misreported as WARN and PQ-01
    # never implies an inventory is complete.
    return HandlerResult(
        status=HandlerResultStatus.INCONCLUSIVE,
        message=inv.summary_message,
        evidence=evidence,
    )


def register_handlers() -> None:
    """Register ``pqc_inventory`` under the ``pqc`` plugin context."""
    registry = get_sieve_handler_registry()
    registry.set_plugin_context("pqc")
    try:
        registry.register(
            "pqc_inventory",
            phase="deterministic",
            handler_fn=pqc_inventory_handler,
            description=(
                "Collect cryptographic algorithm inventory and scan coverage from "
                "opengrep/semgrep rules and external CycloneDX CBOMs (evidence only)."
            ),
            ceiling=set(),
            settings={"cbom_paths", "coverage_threshold", "timeout_s"},
        )
    finally:
        registry.set_plugin_context(None)
