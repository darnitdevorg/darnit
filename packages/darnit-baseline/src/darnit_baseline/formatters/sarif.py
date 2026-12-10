"""SARIF 2.1.0 output generator for OpenSSF Baseline audits.

This module generates SARIF (Static Analysis Results Interchange Format)
output compatible with GitHub Code Scanning and other SARIF tools.

SARIF metadata is read from the framework TOML config (openssf-baseline.toml).

Specification: https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html
"""

import hashlib
import os
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from darnit.core.logging import get_logger
from darnit.core.models import AuditResult

logger = get_logger("formatters.sarif")


# =============================================================================
# Framework Config Loading (Primary source - TOML)
# =============================================================================


@lru_cache(maxsize=1)
def _load_framework_config():
    """Load framework config from TOML (cached).

    Returns:
        FrameworkConfig or None if loading fails
    """
    try:
        from darnit.config.merger import load_framework_by_name
        return load_framework_by_name("openssf-baseline")
    except Exception as e:
        logger.debug(f"Could not load framework config: {e}")
        return None


@lru_cache(maxsize=1)
def _baseline_spec_url(spec_version: str | None = None) -> str:
    """Return canonical specification URL from framework metadata."""
    from darnit.tools.audit import framework_metadata

    meta = framework_metadata("openssf-baseline")
    if meta.get("spec_url"):
        return meta["spec_url"]
    if not spec_version:
        spec_version = meta.get("spec_version")
        if not spec_version:
            raise ValueError("Framework 'openssf-baseline' metadata missing spec_version")
    v = spec_version.replace("OSPS", "").replace("v", "").strip()
    slug = v.replace(".", "-")
    return f"https://baseline.openssf.org/versions/{slug}"


def _baseline_rule_anchor(control_id: str) -> str:
    """Build anchor for baseline documentation URL (e.g. OSPS-AC-01.01 -> osps-ac-0101)."""
    parts = control_id.split("-", 2)
    if len(parts) == 3:
        prefix, domain, num = parts
        num_clean = num.replace(".", "").replace("-", "").lower()
        return f"{prefix.lower()}-{domain.lower()}-{num_clean}"
    return control_id.lower().replace(".", "").replace("-", "")


def _get_control_from_toml(control_id: str) -> dict[str, Any] | None:
    """Get control metadata from TOML framework config.

    Args:
        control_id: OSPS control ID

    Returns:
        Control metadata dict or None if not found
    """
    config = _load_framework_config()
    if not config:
        return None

    control = config.controls.get(control_id)
    if not control:
        return None

    # Build SARIF-compatible metadata dict from TOML control config
    # Extract level/domain/security_severity from tags if not top-level
    level = control.level
    if level is None and control.tags:
        level = control.tags.get("level", 1)

    domain = control.domain
    if domain is None and control.tags:
        domain = control.tags.get("domain", "")

    security_severity = control.security_severity
    if security_severity is None and control.tags:
        security_severity = control.tags.get("security_severity", 5.0)

    # Build tags list from tags dict keys that have truthy values
    tag_list = []
    if control.tags:
        for key, value in control.tags.items():
            if isinstance(value, bool) and value:
                tag_list.append(key)
            elif key not in ("level", "domain", "security_severity"):
                # Include non-metadata tags
                if isinstance(value, bool) and value:
                    tag_list.append(key)

    # Map severity to default_level
    if security_severity is not None:
        if security_severity >= 7.0:
            default_level = "error"
        elif security_severity >= 4.0:
            default_level = "warning"
        else:
            default_level = "note"
    else:
        default_level = "warning"

    spec_url = _baseline_spec_url()
    return {
        "name": control.name,
        "domain": domain or "",
        "level": level or 1,
        "short": control.description[:100] if control.description else control.name,
        "full": control.description or "",
        "help_md": control.help_md or "",
        "security_severity": security_severity or 5.0,
        "tags": tag_list,
        "location_hint": getattr(control, 'location_hint', '') or "",
        "default_level": default_level,
        "docs_url": control.docs_url or f"{spec_url}#{_baseline_rule_anchor(control_id)}",
    }


def get_rule(control_id: str) -> dict[str, Any] | None:
    """Get rule metadata for a control ID from TOML framework config.

    Args:
        control_id: OSPS control ID

    Returns:
        Rule metadata dict or None
    """
    return _get_control_from_toml(control_id)


# Domain info - merged from both sources
DOMAIN_INFO = {
    "AC": {"name": "Access Control", "tags": ["access-control", "authentication", "authorization"]},
    "BR": {"name": "Build and Release", "tags": ["build", "release", "ci-cd", "supply-chain"]},
    "DO": {"name": "Documentation", "tags": ["documentation"]},
    "GV": {"name": "Governance", "tags": ["governance", "maintainership"]},
    "LE": {"name": "Legal", "tags": ["legal", "licensing"]},
    "QA": {"name": "Quality Assurance", "tags": ["quality", "testing"]},
    "SA": {"name": "Security Assessment", "tags": ["security-analysis", "architecture"]},
    "VM": {"name": "Vulnerability Management", "tags": ["vulnerability", "security"]},
}


# SARIF schema URL
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"

def _tool_version() -> str:
    from importlib.metadata import version as _pkg_version

    return _pkg_version("darnit-baseline")


# Tool information fallback
TOOL_INFO_URI = "https://baseline.openssf.org/"
TOOL_NAME = "openssf-baseline"


# Status to SARIF level mapping
STATUS_TO_LEVEL = {
    "FAIL": "error",
    "ERROR": "error",
    "WARN": "warning",
    "PASS": "note",
    "N/A": "none",
}


def generate_sarif_audit(
    audit_result: AuditResult,
    include_passing: bool = False,
    include_na: bool = False,
) -> dict[str, Any]:
    """Generate SARIF 2.1.0 output for baseline audit.

    Args:
        audit_result: Complete audit result from baseline checks
        include_passing: Include PASS results in output (default: False)
        include_na: Include N/A results in output (default: False)

    Returns:
        SARIF-formatted dictionary ready for JSON serialization
    """
    # Build rules array from all controls that have results
    result_control_ids = {r["id"] for r in audit_result.all_results}
    rules = build_sarif_rules(list(result_control_ids))

    # Create rule index mapping
    rule_index_map = {rule["id"]: idx for idx, rule in enumerate(rules)}

    # Convert results to SARIF format
    sarif_results = []
    for check_result in audit_result.all_results:
        status = check_result.get("status", "ERROR")

        # Filter based on status
        if status == "PASS" and not include_passing:
            continue
        if status == "N/A" and not include_na:
            continue

        control_id = check_result["id"]
        rule_index = rule_index_map.get(control_id, 0)

        sarif_result = result_to_sarif_result(
            check_result,
            rule_index,
            audit_result.local_path,
            audit_result.repo,
        )
        sarif_results.append(sarif_result)

    # Issue #350 / #494: read from captured AuditResult.provenance when present,
    # otherwise build provenance from framework and package metadata.
    from darnit.tools.audit import build_provenance

    prov = getattr(audit_result, "provenance", None) or build_provenance(
        "openssf-baseline", implementation_package="darnit-baseline"
    )
    driver: dict[str, Any] = {
        "name": prov.assessor_name or TOOL_NAME,
        "version": prov.implementation_version or _tool_version(),
        "informationUri": prov.assessor_uri or TOOL_INFO_URI,
        "rules": rules,
    }
    if prov.spec_version and prov.spec_version != "unknown":
        driver["semanticVersion"] = prov.spec_version

    # Build the complete SARIF document
    sarif = {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [{
            "tool": {
                "driver": driver,
            },
            "results": sarif_results,
            "invocations": [{
                "executionSuccessful": True,
                "endTimeUtc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            }],
            "properties": {
                "owner": audit_result.owner,
                "repo": audit_result.repo,
                "level": audit_result.level,
                "framework": prov.assessor_name,
                "framework_version": prov.implementation_version,
                "core_version": prov.core_version,
                "spec_version": prov.spec_version,
                "spec_url": prov.spec_url,
                "generated_at": prov.generated_at,
                "compliance": {
                    f"level{lvl}": compliant
                    for lvl, compliant in (audit_result.level_compliance or {}).items()
                },
                "summary": audit_result.summary or {},
                "commit": audit_result.commit,
                "ref": audit_result.ref,
            }
        }]
    }

    return sarif


def build_sarif_rules(
    control_ids: list[str] | None = None
) -> list[dict[str, Any]]:
    """Build SARIF rules array for OSPS controls.

    Args:
        control_ids: Specific control IDs to include (default: all)

    Returns:
        List of SARIF reportingDescriptor objects
    """
    rules = []

    # Use specified controls or get all from framework config
    if control_ids:
        ids_to_include = control_ids
    else:
        # Get all control IDs from framework config
        config = _load_framework_config()
        if config:
            ids_to_include = list(config.controls.keys())
        else:
            ids_to_include = []

    for control_id in sorted(ids_to_include):
        rule_meta = get_rule(control_id)
        if not rule_meta:
            # Create minimal rule for unknown control
            rule_meta = {
                "name": control_id.replace("-", "").replace(".", ""),
                "domain": control_id.split("-")[1] if "-" in control_id else "XX",
                "level": 1,
                "short": control_id,
                "full": f"OSPS Control {control_id}",
                "help_md": f"See https://baseline.openssf.org for details on {control_id}",
                "security_severity": 5.0,
                "tags": [],
                "default_level": "warning",
            }

        # Get domain info for tags
        domain = rule_meta.get("domain", "")
        domain_info = DOMAIN_INFO.get(domain, {})
        domain_tags = domain_info.get("tags", [])

        # Build tags list
        tags = ["security"] + domain_tags + rule_meta.get("tags", [])
        tags.append(f"OSPS-Level-{rule_meta.get('level', 1)}")
        # Deduplicate while preserving order
        seen = set()
        unique_tags = []
        for tag in tags:
            if tag not in seen:
                seen.add(tag)
                unique_tags.append(tag)

        rule = {
            "id": control_id,
            "name": rule_meta.get("name", control_id),
            "shortDescription": {
                "text": rule_meta.get("short", control_id)[:1024]
            },
            "fullDescription": {
                "text": rule_meta.get("full", "")[:1024]
            },
            "helpUri": f"{_baseline_spec_url()}#{_baseline_rule_anchor(control_id)}",
            "help": {
                "text": _strip_markdown(rule_meta.get("help_md", "")),
                "markdown": rule_meta.get("help_md", ""),
            },
            "defaultConfiguration": {
                "level": rule_meta.get("default_level", "warning")
            },
            "properties": {
                "tags": unique_tags[:20],  # GitHub limits to 20 tags
                "precision": "high",
                "problem.severity": rule_meta.get("default_level", "warning"),
                "security-severity": str(rule_meta.get("security_severity", 5.0)),
            }
        }
        rules.append(rule)

    return rules


def result_to_sarif_result(
    result: dict[str, Any],
    rule_index: int,
    local_path: str,
    repo: str,
) -> dict[str, Any]:
    """Convert a check result to SARIF result format.

    Args:
        result: Check result dictionary from baseline audit
        rule_index: Index of the rule in the rules array
        local_path: Repository path for location resolution
        repo: Repository name for fingerprinting

    Returns:
        SARIF result object
    """
    control_id = result["id"]
    status = result.get("status", "ERROR")
    details = result.get("details", "")
    level = result.get("level", 1)

    # Map status to SARIF level
    sarif_level = STATUS_TO_LEVEL.get(status, "warning")

    # Get location for this control
    location = get_location_for_control(control_id, local_path)

    # Generate fingerprint for alert deduplication
    fingerprint = _generate_fingerprint(control_id, repo, status)

    sarif_result = {
        "ruleId": control_id,
        "ruleIndex": rule_index,
        "level": sarif_level,
        "message": {
            "text": details or f"{control_id}: {status}"
        },
        "locations": [location],
        "partialFingerprints": {
            "primaryLocationLineHash": fingerprint
        },
        "properties": {
            "ospsLevel": level,
            "status": status,
        }
    }

    # Add pass transparency metadata to SARIF properties
    resolving_handler = result.get("resolving_pass_handler")
    if resolving_handler is not None:
        sarif_result["properties"]["resolvingPassHandler"] = resolving_handler
    resolving_index = result.get("resolving_pass_index")
    if resolving_index is not None:
        sarif_result["properties"]["resolvingPassIndex"] = resolving_index
    pass_history = result.get("pass_history")
    if pass_history:
        sarif_result["properties"]["passHistory"] = pass_history

    # Feature 036: environmental failure cause, when the resolving pass could
    # not run to completion. Lets a code-scanning consumer separate "fix the
    # runner" from "fix the repo".
    error_class = result.get("error_class")
    if error_class is not None:
        sarif_result["properties"]["errorClass"] = error_class

    return sarif_result


def get_location_for_control(
    control_id: str,
    local_path: str,
) -> dict[str, Any]:
    """Determine file location for a control result.

    Maps controls to their most relevant file locations for
    code linking in GitHub and IDEs.

    Args:
        control_id: OSPS control ID
        local_path: Repository path

    Returns:
        SARIF physicalLocation object
    """
    # Get location hint from TOML control metadata
    rule_meta = get_rule(control_id)
    location_hint = rule_meta.get("location_hint", "") if rule_meta else ""

    # Default location (repository root)
    uri = "README.md"
    start_line = 1

    # Try to find the actual file
    if location_hint:
        # Handle directory hints
        if location_hint.endswith("/") or location_hint == ".github/workflows":
            # Look for files in the directory
            hint_path = os.path.join(local_path, location_hint.rstrip("/"))
            if os.path.isdir(hint_path):
                files = os.listdir(hint_path)
                if files:
                    # Use first YAML or first file
                    yaml_files = [f for f in files if f.endswith((".yml", ".yaml"))]
                    uri = f"{location_hint.rstrip('/')}/{yaml_files[0] if yaml_files else files[0]}"
        else:
            # Direct file hint
            hint_path = os.path.join(local_path, location_hint)
            if os.path.isfile(hint_path):
                uri = location_hint
            else:
                # Try common variations
                variations = [
                    location_hint,
                    f".github/{location_hint}",
                    f"docs/{location_hint}",
                ]
                for var in variations:
                    var_path = os.path.join(local_path, var)
                    if os.path.isfile(var_path):
                        uri = var
                        break

    # Ensure the file exists, fall back to README.md
    if not os.path.isfile(os.path.join(local_path, uri)):
        # Try common fallbacks based on domain
        domain = control_id.split("-")[1] if "-" in control_id else ""
        fallbacks = {
            "AC": [".github/settings.yml", "README.md"],
            "BR": [".github/workflows/ci.yml", ".github/workflows/build.yml", "README.md"],
            "DO": ["README.md", "docs/README.md"],
            "GV": ["GOVERNANCE.md", "CONTRIBUTING.md", "README.md"],
            "LE": ["LICENSE", "LICENSE.md", "README.md"],
            "QA": [".github/workflows/test.yml", "README.md"],
            "SA": ["SECURITY.md", "docs/ARCHITECTURE.md", "README.md"],
            "VM": ["SECURITY.md", "README.md"],
        }
        for fallback in fallbacks.get(domain, ["README.md"]):
            if os.path.isfile(os.path.join(local_path, fallback)):
                uri = fallback
                break
        else:
            # Last resort - just use the hint even if file doesn't exist
            uri = location_hint if location_hint else "README.md"

    return {
        "physicalLocation": {
            "artifactLocation": {
                "uri": uri,
                "uriBaseId": "%SRCROOT%"
            },
            "region": {
                "startLine": start_line,
                "startColumn": 1
            }
        }
    }


def _generate_fingerprint(control_id: str, repo: str, status: str) -> str:
    """Generate stable fingerprint for alert deduplication.

    Args:
        control_id: OSPS control ID
        repo: Repository name
        status: Check status

    Returns:
        16-character hex fingerprint
    """
    content = f"{control_id}:{repo}:{status}"
    return hashlib.sha256(content.encode()).hexdigest()[:16]


def _strip_markdown(text: str) -> str:
    """Strip markdown formatting for plain text help.

    Args:
        text: Markdown text

    Returns:
        Plain text version
    """
    # Simple markdown stripping
    import re

    # Remove code blocks
    text = re.sub(r"```[\s\S]*?```", "", text)
    # Remove inline code
    text = re.sub(r"`([^`]+)`", r"\1", text)
    # Remove bold/italic
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"\*([^*]+)\*", r"\1", text)
    # Remove links but keep text
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    # Remove headers
    text = re.sub(r"^#+\s*", "", text, flags=re.MULTILINE)
    # Clean up extra whitespace
    text = re.sub(r"\n\s*\n", "\n\n", text)

    return text.strip()


__all__ = [
    "generate_sarif_audit",
    "build_sarif_rules",
    "result_to_sarif_result",
    "get_location_for_control",
    "SARIF_SCHEMA",
    "SARIF_VERSION",
    "TOOL_NAME",
    "TOOL_VERSION",
]
