"""Explicit MCP tools exposed by darnit-pqc (#840)."""

from __future__ import annotations

import json
from pathlib import Path

from darnit.core.repo_files import within_repository

from .cbom import build_cbom, merge_cbom
from .inventory import build_inventory


def export_pqc_cbom(
    output_path: str,
    local_path: str = ".",
    merge: bool = False,
    cbom_paths: list[str] | None = None,
    coverage_threshold: float = 0.5,
) -> str:
    """Collect the cryptographic inventory for ``local_path`` and write a CycloneDX 1.6 CBOM.

    Unlike audits (which are always read-only), this tool writes only to the
    explicit ``output_path`` given by the caller.
    """
    if not output_path or not output_path.strip():
        return "Error: output_path is required; nothing was written."

    repo_root = Path(local_path).resolve()
    if not repo_root.is_dir():
        return f"Error: repository directory not found: {repo_root}"

    raw_target = Path(output_path)
    if not raw_target.is_absolute():
        candidate = repo_root / raw_target
        if candidate.is_symlink():
            return f"Error: output_path is a symlink: {output_path}"
        target = candidate.resolve()
        if not within_repository(repo_root, target):
            return f"Error: relative output_path resolves outside the repository: {output_path}"
    else:
        if raw_target.is_symlink():
            return f"Error: output_path is a symlink: {output_path}"
        target = raw_target.resolve()

    if target.exists() and target.is_dir():
        return f"Error: output_path points to a directory: {output_path}"

    inventory = build_inventory(
        repo_root,
        cbom_paths=cbom_paths,
        coverage_threshold=coverage_threshold,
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
    merged_from_existing = False
    if merge and target.exists():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return f"Error: could not read existing BOM at {target}: {exc}"
        if not isinstance(existing, dict) or existing.get("bomFormat") != "CycloneDX":
            return f"Error: existing file at {target} is not a CycloneDX JSON BOM; nothing was written."
        bom = merge_cbom(existing, bom)
        merged_from_existing = True

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((json.dumps(bom, indent=2) + "\n").encode("utf-8"))

    return json.dumps(
        {
            "written": True,
            "output_path": str(target),
            "merged": merged_from_existing,
            "component_count": len(bom.get("components", [])),
            "cryptographic_asset_count": len(inventory.assets),
            "coverage": inventory.coverage,
        },
        indent=2,
    )
