"""Cryptographic inventory collection and normalization for darnit-pqc (#840)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from darnit.core.repo_files import within_repository

from .catalog import CYCLONEDX_PRIMITIVES, lookup_algorithm
from .opengrep_runner import OpengrepResult, SourceCoverage, collect_source_coverage, run_opengrep

DEFAULT_CBOM_CANDIDATES: tuple[str, ...] = (
    "cbom.json",
    ".cbom.json",
    "sbom.cdx.json",
    "bom.cdx.json",
    ".project/cbom.json",
)


@dataclass(frozen=True)
class AssetOccurrence:
    """Single source location where a cryptographic asset was observed."""

    location: str
    line: int | None = None
    rule_id: str | None = None
    source: str = "opengrep"


@dataclass(frozen=True)
class CryptoAsset:
    """Normalized cryptographic asset entry carried in evidence and CBOM export."""

    name: str
    asset_type: str
    primitive: str
    oid: str | None = None
    parameter_set: str | None = None
    curve: str | None = None
    mode: str | None = None
    crypto_functions: tuple[str, ...] = ()
    quantum_status: str = "unknown"
    nist_quantum_security_level: int | None = None
    sources: tuple[str, ...] = ()
    occurrences: tuple[AssetOccurrence, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "asset_type": self.asset_type,
            "primitive": self.primitive,
            "oid": self.oid,
            "parameter_set": self.parameter_set,
            "curve": self.curve,
            "mode": self.mode,
            "crypto_functions": list(self.crypto_functions),
            "quantum_status": self.quantum_status,
            "nist_quantum_security_level": self.nist_quantum_security_level,
            "sources": list(self.sources),
            "occurrences": [
                {
                    "location": occ.location,
                    "line": occ.line,
                    "rule_id": occ.rule_id,
                    "source": occ.source,
                }
                for occ in self.occurrences
            ],
        }


@dataclass(frozen=True)
class InventoryResult:
    """Complete normalized inventory and scan coverage for a repository."""

    assets: tuple[CryptoAsset, ...] = ()
    coverage: dict[str, Any] = field(default_factory=dict)
    reason: str | None = None
    error_class: str | None = None
    summary_message: str = ""


def _rules_dir() -> Path:
    return Path(__file__).parent / "opengrep_rules"


def _rel_posix(repo_root: Path, raw_path: str) -> str:
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = repo_root / candidate
    try:
        rel = candidate.resolve().relative_to(repo_root.resolve())
        return rel.as_posix()
    except ValueError:
        return raw_path.replace("\\", "/")


def _discover_cbom_files(repo_root: Path, configured_paths: list[str] | None) -> list[Path]:
    candidates = list(configured_paths) if configured_paths else list(DEFAULT_CBOM_CANDIDATES)
    found: list[Path] = []
    seen: set[Path] = set()
    for rel in candidates:
        p = Path(rel)
        if not p.is_absolute():
            p = repo_root / rel
        if not p.is_file() or p.is_symlink():
            continue
        if not within_repository(repo_root, p):
            continue
        resolved = p.resolve()
        if resolved not in seen:
            seen.add(resolved)
            found.append(resolved)
    return found


def _read_external_cbom(
    cbom_path: Path, repo_root: Path
) -> list[tuple[tuple[Any, ...], dict[str, Any], AssetOccurrence | None]]:
    try:
        data = json.loads(cbom_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict) or data.get("bomFormat") != "CycloneDX":
        return []

    rel_cbom = _rel_posix(repo_root, str(cbom_path))
    parsed: list[tuple[tuple[Any, ...], dict[str, Any], AssetOccurrence | None]] = []
    for comp in data.get("components", []) or []:
        if not isinstance(comp, dict) or comp.get("type") != "cryptographic-asset":
            continue
        crypto_props = comp.get("cryptoProperties") or {}
        if not isinstance(crypto_props, dict):
            continue
        asset_type = str(crypto_props.get("assetType") or "algorithm")
        raw_algo_props = crypto_props.get("algorithmProperties")
        algo_props = raw_algo_props if isinstance(raw_algo_props, dict) else {}
        name = str(comp.get("name") or "unknown")
        raw_funcs = algo_props.get("cryptoFunctions")
        crypto_funcs = tuple(str(x) for x in raw_funcs) if isinstance(raw_funcs, list) else ()
        spec = lookup_algorithm(
            name,
            metadata={
                "oid": crypto_props.get("oid"),
                "primitive": algo_props.get("primitive", "unknown"),
                "crypto_functions": crypto_funcs,
            },
        )
        primitive = str(algo_props.get("primitive") or spec.primitive)
        if primitive not in CYCLONEDX_PRIMITIVES:
            primitive = "unknown"
        key = (
            spec.name if asset_type == "algorithm" else name,
            asset_type,
            primitive,
            crypto_props.get("oid") or spec.oid,
            algo_props.get("parameterSetIdentifier") or spec.parameter_set,
            algo_props.get("curve") or spec.curve,
        )
        meta_dict = {
            "name": spec.name if asset_type == "algorithm" else name,
            "asset_type": asset_type,
            "primitive": primitive,
            "oid": crypto_props.get("oid") or spec.oid,
            "parameter_set": algo_props.get("parameterSetIdentifier") or spec.parameter_set,
            "curve": algo_props.get("curve") or spec.curve,
            "mode": algo_props.get("mode") or spec.mode,
            "crypto_functions": crypto_funcs or spec.crypto_functions,
            "quantum_status": spec.quantum_status,
            "nist_quantum_security_level": (
                algo_props.get("nistQuantumSecurityLevel")
                if isinstance(algo_props.get("nistQuantumSecurityLevel"), int)
                else spec.nist_quantum_security_level
            ),
        }
        evidence_obj = comp.get("evidence")
        occ_list = evidence_obj.get("occurrences") if isinstance(evidence_obj, dict) else None
        added_occurrence = False
        if isinstance(occ_list, list):
            for item in occ_list:
                if isinstance(item, dict) and item.get("location"):
                    line_val = item.get("line")
                    parsed.append(
                        (
                            key,
                            meta_dict,
                            AssetOccurrence(
                                location=str(item["location"]),
                                line=line_val if isinstance(line_val, int) and line_val > 0 else None,
                                rule_id=None,
                                source=f"external_cbom:{rel_cbom}",
                            ),
                        )
                    )
                    added_occurrence = True
        if not added_occurrence:
            parsed.append(
                (
                    key,
                    meta_dict,
                    AssetOccurrence(location=rel_cbom, line=None, rule_id=None, source=f"external_cbom:{rel_cbom}"),
                )
            )
    return parsed


def _clean_rule_id(check_id: str) -> str:
    """Strip Opengrep's --config directory prefix so rule IDs are portable."""
    if not check_id:
        return check_id
    for marker in ("opengrep_rules.", "opengrep_rules/", "opengrep_rules\\"):
        if marker in check_id:
            remainder = check_id.rsplit(marker, 1)[1]
            if "darnit.pqc." in remainder:
                return "darnit.pqc." + remainder.split("darnit.pqc.", 1)[1]
            return remainder
    return check_id


def _parse_opengrep_finding(
    finding: dict[str, Any], repo_root: Path
) -> tuple[tuple[Any, ...], dict[str, Any], AssetOccurrence] | None:
    path_str = finding.get("path")
    if not path_str:
        return None
    check_id = str(finding.get("check_id") or "")
    extra = finding.get("extra") or {}
    metadata = extra.get("metadata") or {}
    lines_snippet = str(extra.get("lines") or "")
    raw_algo = str(metadata.get("algorithm") or check_id.rsplit(".", 1)[-1])
    spec = lookup_algorithm(raw_algo, snippet=lines_snippet, metadata=metadata)
    asset_type = str(metadata.get("asset_type") or "algorithm")

    rel = _rel_posix(repo_root, str(path_str))
    start_line = (finding.get("start") or {}).get("line")
    occ = AssetOccurrence(
        location=rel,
        line=int(start_line) if isinstance(start_line, int) else None,
        rule_id=_clean_rule_id(check_id) or None,
        source="opengrep",
    )
    key = (spec.name, asset_type, spec.primitive, spec.oid, spec.parameter_set, spec.curve)
    meta_dict = {
        "name": spec.name,
        "asset_type": asset_type,
        "primitive": spec.primitive,
        "oid": spec.oid,
        "parameter_set": spec.parameter_set,
        "curve": spec.curve,
        "mode": spec.mode,
        "crypto_functions": spec.crypto_functions,
        "quantum_status": spec.quantum_status,
        "nist_quantum_security_level": spec.nist_quantum_security_level,
    }
    return key, meta_dict, occ


def build_inventory(
    local_path: str | Path,
    *,
    cbom_paths: list[str] | None = None,
    coverage_threshold: float = 0.5,
    timeout_s: int = 120,
) -> InventoryResult:
    """Collect and normalize cryptographic assets and coverage for ``local_path``."""
    if not 0.0 <= coverage_threshold <= 1.0:
        raise ValueError(f"coverage_threshold must be between 0.0 and 1.0; got {coverage_threshold}")

    repo_root = Path(local_path).resolve()
    if not repo_root.is_dir():
        return InventoryResult(
            assets=(),
            coverage={
                "sources": [],
                "languages_detected": [],
                "languages_supported": [],
                "files_by_language": {},
                "files_scanned": 0,
                "total_source_files": 0,
                "coverage_ratio": 0.0,
                "coverage_threshold": coverage_threshold,
                "opengrep_available": False,
                "opengrep_binary": None,
                "opengrep_version": None,
                "external_cboms_read": [],
                "rule_errors": 0,
                "degraded_reason": f"repository directory not found: {repo_root}",
            },
            reason="repository_not_found",
            error_class="not_found",
            summary_message=f"Repository directory not found: {repo_root}",
        )

    source_cov: SourceCoverage = collect_source_coverage(repo_root)
    external_files = _discover_cbom_files(repo_root, cbom_paths)

    og_result: OpengrepResult
    if source_cov.supported_files > 0:
        og_result = run_opengrep(repo_root, _rules_dir(), timeout_s=timeout_s)
    else:
        # Still check tool availability so a repo with unsupported-only code reports honestly.
        og_result = (
            run_opengrep(repo_root, _rules_dir(), timeout_s=timeout_s)
            if not external_files
            else OpengrepResult(available=True)
        )

    grouped: dict[tuple[Any, ...], dict[str, Any]] = {}
    sources_used: list[str] = []

    if og_result.available and og_result.degraded_reason is None:
        if source_cov.supported_files > 0 or og_result.findings:
            sources_used.append(og_result.binary_used or "opengrep")
        for finding in og_result.findings:
            parsed = _parse_opengrep_finding(finding, repo_root)
            if parsed is None:
                continue
            key, meta, occ = parsed
            entry = grouped.setdefault(key, {**meta, "sources": set(), "occurrences": []})
            entry["sources"].add("opengrep")
            entry["occurrences"].append(occ)

    external_read: list[str] = []
    for cbom_file in external_files:
        items = _read_external_cbom(cbom_file, repo_root)
        rel_cbom = _rel_posix(repo_root, str(cbom_file))
        external_read.append(rel_cbom)
        sources_used.append(f"external_cbom:{rel_cbom}")
        for key, meta, cbom_occ in items:
            entry = grouped.setdefault(key, {**meta, "sources": set(), "occurrences": []})
            entry["sources"].add("external_cbom")
            if cbom_occ is not None:
                entry["occurrences"].append(cbom_occ)

    assets: list[CryptoAsset] = []
    for key in sorted(grouped, key=lambda k: (str(k[0]), str(k[2]), str(k[4] or ""))):
        entry = grouped[key]
        dedup_occs = sorted(
            {(o.location, o.line, o.rule_id, o.source): o for o in entry["occurrences"]}.values(),
            key=lambda o: (o.location, o.line or 0, o.rule_id or "", o.source),
        )
        assets.append(
            CryptoAsset(
                name=entry["name"],
                asset_type=entry["asset_type"],
                primitive=entry["primitive"],
                oid=entry["oid"],
                parameter_set=entry["parameter_set"],
                curve=entry["curve"],
                mode=entry["mode"],
                crypto_functions=tuple(entry["crypto_functions"]),
                quantum_status=entry["quantum_status"],
                nist_quantum_security_level=entry["nist_quantum_security_level"],
                sources=tuple(sorted(entry["sources"])),
                occurrences=tuple(dedup_occs),
            )
        )

    if og_result.available and og_result.degraded_reason is None:
        if og_result.paths_scanned:
            files_scanned = len(og_result.paths_scanned)
        else:
            files_scanned = source_cov.supported_files
    else:
        files_scanned = 0
    total_files = max(source_cov.total_source_files, files_scanned)
    if total_files > 0:
        coverage_ratio = round(min(files_scanned, total_files) / total_files, 4)
    else:
        coverage_ratio = 1.0 if external_read else 0.0

    coverage: dict[str, Any] = {
        "sources": sources_used,
        "languages_detected": list(source_cov.languages_detected),
        "languages_supported": list(source_cov.languages_supported),
        "files_by_language": source_cov.files_by_language,
        "files_scanned": files_scanned,
        "total_source_files": total_files,
        "coverage_ratio": coverage_ratio,
        "coverage_threshold": coverage_threshold,
        "opengrep_available": og_result.available,
        "opengrep_binary": og_result.binary_used,
        "opengrep_version": og_result.version,
        "external_cboms_read": external_read,
        "rule_errors": len(og_result.rule_errors),
        "degraded_reason": og_result.degraded_reason,
    }

    if not og_result.available and not external_read:
        return InventoryResult(
            assets=tuple(assets),
            coverage=coverage,
            reason="no_scanner_available",
            error_class="missing_tool",
            summary_message="No cryptographic inventory collected: neither opengrep/semgrep nor an external CycloneDX CBOM was available.",
        )

    if og_result.available and og_result.degraded_reason and not external_read and not assets:
        return InventoryResult(
            assets=tuple(assets),
            coverage=coverage,
            reason="scanner_error",
            error_class="crashed" if "malformed" in og_result.degraded_reason else "unexpected_exit",
            summary_message=f"Cryptographic scan failed: {og_result.degraded_reason}",
        )

    if not external_read and total_files == 0:
        return InventoryResult(
            assets=tuple(assets),
            coverage=coverage,
            reason="incomplete_evidence",
            summary_message="No recognized source files or external CBOMs found to inventory (0/0 source files).",
        )

    if not external_read and (og_result.degraded_reason is not None or coverage_ratio < coverage_threshold):
        return InventoryResult(
            assets=tuple(assets),
            coverage=coverage,
            reason="incomplete_evidence",
            summary_message=(
                f"Collected {len(assets)} cryptographic asset(s) with partial coverage "
                f"({files_scanned}/{total_files} source files, ratio {coverage_ratio:.2f})."
            ),
        )

    return InventoryResult(
        assets=tuple(assets),
        coverage=coverage,
        reason=None,
        summary_message=(
            f"Collected {len(assets)} cryptographic asset(s) across "
            f"{files_scanned}/{total_files} supported source file(s)"
            + (f" and {len(external_read)} external CBOM(s)." if external_read else ".")
        ),
    )
