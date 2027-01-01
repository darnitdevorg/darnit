"""Explicit MCP tools exposed by darnit-pqc (#840)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from darnit.core.repo_files import OutsideRepositoryError, resolve_in_repository

from .cbom import MERGEABLE_SPEC_VERSIONS, build_cbom, merge_cbom
from .inventory import build_inventory


def export_pqc_cbom(
    local_path: str = ".",
    output_path: str | None = None,
    merge: bool = False,
    cbom_paths: list[str] | None = None,
    coverage_threshold: float = 0.5,
) -> str:
    """Collect the cryptographic inventory for ``local_path`` as a CycloneDX 1.6 CBOM.

    Without ``output_path`` the CBOM is returned and nothing is written. With it,
    the tool writes only to that path, and replaces an existing file
    only when it is a CycloneDX JSON BOM. With ``merge``, that BOM's other
    components are kept.
    """
    if output_path is not None and not output_path.strip():
        return "Error: output_path is empty; nothing was written."
    if merge and output_path is None:
        return "Error: merge needs output_path, the BOM to merge into; nothing was written."

    repo_root = Path(local_path).resolve()
    if not repo_root.is_dir():
        return f"Error: repository directory not found: {repo_root}"

    target: Path | None = None
    if output_path is not None:
        candidate = Path(output_path)
        in_repository = not candidate.is_absolute()
        if in_repository:
            candidate = repo_root / candidate
        if candidate.is_symlink():
            return f"Error: output_path is a symlink: {output_path}"
        try:
            target = Path(resolve_in_repository(repo_root, candidate)) if in_repository else candidate.resolve()
        except OutsideRepositoryError as exc:
            return f"Error: CBOM not written: {exc}"
        if target.is_dir():
            return f"Error: output_path points to a directory: {output_path}"

    if not 0.0 <= coverage_threshold <= 1.0:
        return f"Error: coverage_threshold must be between 0.0 and 1.0; got {coverage_threshold}"

    existing: dict[str, Any] | None = None
    if target is not None and target.exists():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            return f"Error: could not read existing file at {target} as a JSON BOM; nothing was written: {exc}"
        if not isinstance(existing, dict) or existing.get("bomFormat") != "CycloneDX":
            return f"Error: existing file at {target} is not a CycloneDX JSON BOM; nothing was written."
        if merge and not (
            isinstance(existing.get("components", []), list) and isinstance(existing.get("metadata", {}), dict)
        ):
            return f"Error: existing BOM at {target} is malformed; nothing was written."
        if merge and str(existing.get("specVersion")) not in MERGEABLE_SPEC_VERSIONS:
            return (
                f"Error: existing BOM at {target} has specVersion {existing.get('specVersion')!r}, which cannot be "
                f"merged as CycloneDX 1.6; nothing was written."
            )

    inventory = build_inventory(
        repo_root,
        cbom_paths=cbom_paths,
        coverage_threshold=coverage_threshold,
        exclude_cbom=target if merge else None,
    )
    if inventory.error_class:
        return json.dumps(
            {
                "written": False,
                "error_class": inventory.error_class,
                "reason": inventory.reason,
                "message": inventory.summary_message,
                "coverage": inventory.coverage,
            },
            indent=2,
        )

    bom = build_cbom(inventory, project_name=repo_root.name)
    merged_from_existing = merge and existing is not None
    if merge and existing is not None:
        bom = merge_cbom(existing, bom)

    if target is None:
        return json.dumps(bom, indent=2)

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((json.dumps(bom, indent=2) + "\n").encode("utf-8"))

    return json.dumps(
        {
            "written": True,
            "output_path": str(target),
            "merged": merged_from_existing,
            "component_count": len(bom.get("components", [])),
            "cryptographic_asset_count": len(inventory.assets),
            "reason": inventory.reason,
            "coverage": inventory.coverage,
        },
        indent=2,
    )
