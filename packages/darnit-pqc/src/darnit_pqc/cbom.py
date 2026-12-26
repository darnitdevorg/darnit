"""CycloneDX 1.6 CBOM builder and merger for darnit-pqc (#840)."""

from __future__ import annotations

import hashlib
import importlib.metadata
import uuid
from datetime import UTC, datetime
from typing import Any

from .inventory import EXPORT_SOURCE_PROPERTY, CryptoAsset, InventoryResult, is_own_export

# Versions that stay valid when marked 1.6.
MERGEABLE_SPEC_VERSIONS = frozenset({"1.4", "1.5", "1.6"})
CYCLONEDX_SCHEMA_URL = "http://cyclonedx.org/schema/bom-1.6.schema.json"


def _package_version() -> str:
    try:
        return importlib.metadata.version("darnit-pqc")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0"


def _bom_ref(asset: CryptoAsset) -> str:
    parts = "|".join(
        [
            asset.asset_type,
            asset.name,
            asset.oid or "",
            asset.parameter_set or "",
            asset.curve or "",
        ]
    )
    digest = hashlib.sha256(parts.encode("utf-8")).hexdigest()[:12]
    slug = "".join(ch.lower() if ch.isalnum() else "-" for ch in asset.name).strip("-") or "asset"
    return f"crypto-{slug}-{digest}"


def asset_to_component(asset: CryptoAsset) -> dict[str, Any]:
    """Convert a normalized :class:`CryptoAsset` into a CycloneDX 1.6 component dict."""
    crypto_props: dict[str, Any] = {
        "assetType": asset.asset_type,
    }
    if asset.oid:
        crypto_props["oid"] = asset.oid

    if asset.asset_type == "algorithm":
        algo_props: dict[str, Any] = {"primitive": asset.primitive}
        if asset.parameter_set:
            algo_props["parameterSetIdentifier"] = asset.parameter_set
        if asset.curve:
            algo_props["curve"] = asset.curve
        if asset.mode:
            algo_props["mode"] = asset.mode
        if asset.crypto_functions:
            algo_props["cryptoFunctions"] = list(asset.crypto_functions)
        if asset.nist_quantum_security_level is not None:
            algo_props["nistQuantumSecurityLevel"] = asset.nist_quantum_security_level
        crypto_props["algorithmProperties"] = algo_props

    component: dict[str, Any] = {
        "type": "cryptographic-asset",
        "bom-ref": _bom_ref(asset),
        "name": asset.name,
        "cryptoProperties": crypto_props,
        "properties": [
            {"name": EXPORT_SOURCE_PROPERTY, "value": ",".join(asset.sources) or "unknown"},
            {"name": "darnit:pqc:quantum-status", "value": asset.quantum_status},
        ],
    }

    if asset.occurrences:
        occurrences: list[dict[str, Any]] = []
        for occ in asset.occurrences:
            item: dict[str, Any] = {"location": occ.location}
            if occ.line is not None and occ.line > 0:
                item["line"] = occ.line
            occurrences.append(item)
        component["evidence"] = {"occurrences": occurrences}

    return component


def build_cbom(inventory: InventoryResult, *, project_name: str | None = None) -> dict[str, Any]:
    """Build a schema-valid CycloneDX 1.6 JSON CBOM from ``inventory``."""
    cov = inventory.coverage
    metadata: dict[str, Any] = {
        "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "tools": {
            "components": [
                {
                    "type": "application",
                    "name": "darnit-pqc",
                    "version": _package_version(),
                }
            ]
        },
        "properties": [
            {"name": "darnit:pqc:coverage-ratio", "value": str(cov.get("coverage_ratio", 0.0))},
            {"name": "darnit:pqc:files-scanned", "value": str(cov.get("files_scanned", 0))},
            {"name": "darnit:pqc:total-source-files", "value": str(cov.get("total_source_files", 0))},
            {
                "name": "darnit:pqc:languages-detected",
                "value": ",".join(cov.get("languages_detected", ())),
            },
            {
                "name": "darnit:pqc:languages-supported",
                "value": ",".join(cov.get("languages_supported", ())),
            },
            {"name": "darnit:pqc:sources", "value": ",".join(cov.get("sources", ()))},
            {"name": "darnit:pqc:inventory-status", "value": inventory.reason or "threshold_met"},
        ],
    }
    if project_name:
        metadata["component"] = {
            "type": "application",
            "name": project_name,
        }

    return {
        "$schema": CYCLONEDX_SCHEMA_URL,
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": metadata,
        "components": [asset_to_component(asset) for asset in inventory.assets],
    }


def _component_identity(comp: dict[str, Any]) -> tuple[str, ...]:
    bom_ref = str(comp.get("bom-ref") or "")
    if bom_ref:
        return ("bom-ref", bom_ref)
    cp = comp.get("cryptoProperties") or {}
    ap = cp.get("algorithmProperties") or {}
    return (
        "comp",
        str(comp.get("type") or ""),
        str(comp.get("name") or ""),
        str(cp.get("assetType") or ""),
        str(cp.get("oid") or ""),
        str(ap.get("parameterSetIdentifier") or ""),
    )


def merge_cbom(existing_bom: dict[str, Any], new_cbom: dict[str, Any]) -> dict[str, Any]:
    """Merge ``new_cbom`` cryptographic components into ``existing_bom``.

    Components from an earlier export are replaced; every other component is kept.
    """
    merged = dict(existing_bom)
    merged["$schema"] = CYCLONEDX_SCHEMA_URL
    merged["bomFormat"] = "CycloneDX"
    merged["specVersion"] = "1.6"
    if isinstance(existing_bom.get("version"), int):
        merged["version"] = existing_bom["version"] + 1
    else:
        merged["version"] = 1
    merged.setdefault("serialNumber", new_cbom["serialNumber"])

    existing_components = [
        c for c in existing_bom.get("components") or [] if not (isinstance(c, dict) and is_own_export(c))
    ]
    by_id: dict[tuple[str, ...], int] = {}
    for idx, comp in enumerate(existing_components):
        if isinstance(comp, dict):
            by_id[_component_identity(comp)] = idx

    for comp in new_cbom.get("components", []):
        ident = _component_identity(comp)
        if ident in by_id:
            existing_components[by_id[ident]] = comp
        else:
            by_id[ident] = len(existing_components)
            existing_components.append(comp)

    merged["components"] = existing_components

    existing_meta = dict(existing_bom.get("metadata") or {})
    existing_props = [
        p
        for p in (existing_meta.get("properties") or [])
        if isinstance(p, dict) and not str(p.get("name", "")).startswith("darnit:pqc:")
    ]
    existing_props.extend(new_cbom["metadata"]["properties"])
    existing_meta["properties"] = existing_props
    existing_meta["timestamp"] = new_cbom["metadata"]["timestamp"]
    merged["metadata"] = existing_meta

    return merged
