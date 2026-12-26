"""Cryptographic inventory collection and normalization for darnit-pqc (#840)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from darnit.core.repo_files import read_repository_text, within_repository

from .catalog import CYCLONEDX_PRIMITIVES, lookup_algorithm
from .opengrep_runner import OpengrepResult, SourceCoverage, collect_source_coverage, run_opengrep

DEFAULT_CBOM_CANDIDATES: tuple[str, ...] = (
    "cbom.json",
    ".cbom.json",
    "sbom.cdx.json",
    "bom.cdx.json",
    ".project/cbom.json",
)

# Marks the components export_pqc_cbom writes.
EXPORT_SOURCE_PROPERTY = "darnit:pqc:source"

# CycloneDX 1.6 enums. Other values in an external CBOM are dropped, so an export stays valid.
_ASSET_TYPES = frozenset({"algorithm", "certificate", "protocol", "related-crypto-material"})
_MODES = frozenset({"cbc", "ecb", "ccm", "gcm", "cfb", "ofb", "ctr", "other", "unknown"})
_CRYPTO_FUNCTIONS = frozenset(
    {
        "generate",
        "keygen",
        "encrypt",
        "decrypt",
        "digest",
        "tag",
        "keyderive",
        "sign",
        "verify",
        "encapsulate",
        "decapsulate",
        "other",
        "unknown",
    }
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


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _components(bom: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Every component of ``bom``, including those nested in other components."""
    pending = [bom.get("components")]
    while pending:
        items = pending.pop()
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                yield item
                pending.append(item.get("components"))


def is_own_export(component: dict[str, Any]) -> bool:
    """Whether ``component`` was written by ``export_pqc_cbom``."""
    properties = component.get("properties")
    return isinstance(properties, list) and any(
        isinstance(p, dict) and p.get("name") == EXPORT_SOURCE_PROPERTY for p in properties
    )


def _read_external_cbom(
    cbom_path: Path, repo_root: Path
) -> tuple[list[tuple[tuple[Any, ...], dict[str, Any], AssetOccurrence]], str | None]:
    """Parse the cryptographic assets of a CycloneDX BOM.

    Returns the assets and, when there are none, why the file is not a source.
    Components from an earlier export are left out, since the code may have changed.
    """
    try:
        data = json.loads(read_repository_text(repo_root, cbom_path))
    except (OSError, ValueError, RecursionError):
        return [], "unreadable"
    if not isinstance(data, dict) or data.get("bomFormat") != "CycloneDX":
        return [], "not_cyclonedx"

    rel_cbom = _rel_posix(repo_root, str(cbom_path))
    source = f"external_cbom:{rel_cbom}"
    parsed: list[tuple[tuple[Any, ...], dict[str, Any], AssetOccurrence]] = []
    own_export = False
    for comp in _components(data):
        if comp.get("type") != "cryptographic-asset":
            continue
        if is_own_export(comp):
            own_export = True
            continue
        name = _text(comp.get("name"))
        crypto_props = _dict(comp.get("cryptoProperties"))
        asset_type = crypto_props.get("assetType")
        if name is None or not isinstance(asset_type, str) or asset_type not in _ASSET_TYPES:
            continue
        algo_props = _dict(crypto_props.get("algorithmProperties"))
        oid = _text(crypto_props.get("oid"))
        raw_funcs = algo_props.get("cryptoFunctions")
        crypto_funcs = (
            tuple(f for f in raw_funcs if isinstance(f, str) and f in _CRYPTO_FUNCTIONS)
            if isinstance(raw_funcs, list)
            else ()
        )
        spec = lookup_algorithm(name, metadata={"oid": oid, "crypto_functions": crypto_funcs})
        primitive = _text(algo_props.get("primitive")) or spec.primitive
        if primitive not in CYCLONEDX_PRIMITIVES:
            primitive = "unknown"
        mode = _text(algo_props.get("mode")) or spec.mode
        level = algo_props.get("nistQuantumSecurityLevel")
        if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 6:
            level = spec.nist_quantum_security_level
        meta_dict = {
            "name": spec.name if asset_type == "algorithm" else name,
            "asset_type": asset_type,
            "primitive": primitive,
            "oid": oid or spec.oid,
            "parameter_set": _text(algo_props.get("parameterSetIdentifier")) or spec.parameter_set,
            "curve": _text(algo_props.get("curve")) or spec.curve,
            "mode": mode if mode in _MODES else None,
            "crypto_functions": crypto_funcs or spec.crypto_functions,
            "quantum_status": spec.quantum_status,
            "nist_quantum_security_level": level,
        }
        key = _asset_key(meta_dict)
        occurrences = _dict(comp.get("evidence")).get("occurrences")
        located = [
            AssetOccurrence(
                location=item["location"],
                line=item["line"] if type(item.get("line")) is int and item["line"] > 0 else None,
                source=source,
            )
            for item in (occurrences if isinstance(occurrences, list) else [])
            if isinstance(item, dict) and _text(item.get("location"))
        ]
        for occ in located or [AssetOccurrence(location=rel_cbom, source=source)]:
            parsed.append((key, meta_dict, occ))
    if parsed:
        return parsed, None
    return [], "own_export" if own_export else "no_cryptographic_assets"


def _asset_key(meta: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(meta[k] for k in ("name", "asset_type", "primitive", "oid", "parameter_set", "curve"))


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


def _source_lines(repo_root: Path, rel: str, finding: dict[str, Any]) -> str:
    start = (finding.get("start") or {}).get("line")
    end = (finding.get("end") or {}).get("line") or start
    if not isinstance(start, int) or not isinstance(end, int):
        return ""
    try:
        text = read_repository_text(repo_root, rel, encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return ""
    return "\n".join(text.splitlines()[start - 1 : end])


def _parse_opengrep_finding(
    finding: dict[str, Any], repo_root: Path
) -> tuple[tuple[Any, ...], dict[str, Any], AssetOccurrence] | None:
    path_str = finding.get("path")
    if not path_str:
        return None
    check_id = str(finding.get("check_id") or "")
    extra = finding.get("extra") or {}
    metadata = extra.get("metadata") or {}
    rel = _rel_posix(repo_root, str(path_str))
    lines_snippet = str(extra.get("lines") or "")
    if lines_snippet in ("", "requires login"):  # what semgrep prints without an account
        lines_snippet = _source_lines(repo_root, rel, finding)
    raw_algo = str(metadata.get("algorithm") or check_id.rsplit(".", 1)[-1])
    spec = lookup_algorithm(raw_algo, snippet=lines_snippet, metadata=metadata)
    asset_type = str(metadata.get("asset_type") or "algorithm")

    start_line = (finding.get("start") or {}).get("line")
    occ = AssetOccurrence(
        location=rel,
        line=int(start_line) if isinstance(start_line, int) else None,
        rule_id=_clean_rule_id(check_id) or None,
        source="opengrep",
    )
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
    return _asset_key(meta_dict), meta_dict, occ


def build_inventory(
    local_path: str | Path,
    *,
    cbom_paths: list[str] | None = None,
    coverage_threshold: float = 0.5,
    timeout_s: int = 120,
    exclude_cbom: Path | None = None,
) -> InventoryResult:
    """Collect and normalize cryptographic assets and coverage for ``local_path``.

    ``exclude_cbom`` is a BOM that is not read as a source: the file an export
    is about to write to.
    """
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
                "external_cboms_skipped": {},
                "rule_errors": 0,
                "files_with_errors": [],
                "degraded_reason": f"repository directory not found: {repo_root}",
            },
            reason="repository_not_found",
            error_class="not_found",
            summary_message=f"Repository directory not found: {repo_root}",
        )

    source_cov: SourceCoverage = collect_source_coverage(repo_root)
    external_files = [p for p in _discover_cbom_files(repo_root, cbom_paths) if p != exclude_cbom]
    og_result: OpengrepResult = run_opengrep(repo_root, _rules_dir(), timeout_s=timeout_s)
    scan_ok = og_result.available and og_result.degraded_reason is None

    grouped: dict[tuple[Any, ...], dict[str, Any]] = {}
    sources_used: list[str] = []

    if scan_ok:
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
    external_skipped: dict[str, str] = {}
    for cbom_file in external_files:
        items, skipped = _read_external_cbom(cbom_file, repo_root)
        rel_cbom = _rel_posix(repo_root, str(cbom_file))
        if skipped is not None:
            external_skipped[rel_cbom] = skipped
            continue
        external_read.append(rel_cbom)
        sources_used.append(f"external_cbom:{rel_cbom}")
        for key, meta, cbom_occ in items:
            entry = grouped.setdefault(key, {**meta, "sources": set(), "occurrences": []})
            entry["sources"].add("external_cbom")
            entry["occurrences"].append(cbom_occ)

    assets: list[CryptoAsset] = []
    for key in sorted(grouped, key=lambda k: tuple(str(part or "") for part in k)):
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

    # Only first-party files the scanner read in full count as covered.
    files_with_errors = sorted({_rel_posix(repo_root, p) for p in og_result.files_with_errors})
    scanned = {_rel_posix(repo_root, p) for p in og_result.paths_scanned} if scan_ok else set()
    files_scanned = len((scanned & source_cov.supported_paths) - set(files_with_errors))
    total_files = source_cov.total_source_files
    coverage_ratio = round(files_scanned / total_files, 4) if total_files else 0.0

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
        "external_cboms_skipped": external_skipped,
        "rule_errors": len(og_result.rule_errors),
        "files_with_errors": files_with_errors,
        "degraded_reason": og_result.degraded_reason,
    }

    result = partial(InventoryResult, assets=tuple(assets), coverage=coverage)

    if not scan_ok and not external_read:
        if not og_result.available:
            return result(
                reason="no_scanner_available",
                error_class="missing_tool",
                summary_message=(
                    "No cryptographic inventory collected: neither opengrep/semgrep nor an external "
                    "CycloneDX CBOM with cryptographic assets was available."
                ),
            )
        return result(
            reason="scanner_error",
            error_class=og_result.error_class or "crashed",
            summary_message=f"Cryptographic scan failed: {og_result.degraded_reason}",
        )

    if total_files == 0 and not external_read:
        return result(
            reason="incomplete_evidence",
            summary_message="No recognized source files or external CBOMs found to inventory (0/0 source files).",
        )

    summary = (
        f"Collected {len(assets)} cryptographic asset(s) from {files_scanned}/{total_files} source file(s) scanned"
    )
    if external_read:
        summary += f" and {len(external_read)} external CBOM(s)"
    if files_with_errors:
        summary += f"; {len(files_with_errors)} file(s) could not be fully parsed"

    # An external CBOM adds assets, not coverage: it does not say what it scanned.
    if not scan_ok or og_result.rule_errors or total_files == 0 or coverage_ratio < coverage_threshold:
        return result(reason="incomplete_evidence", summary_message=f"{summary} (coverage {coverage_ratio:.2f}).")
    return result(summary_message=f"{summary}.")
