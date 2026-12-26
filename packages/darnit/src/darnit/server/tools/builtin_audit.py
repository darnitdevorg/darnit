"""Built-in audit tool for any framework.

Provides a generic audit tool that works with any TOML-defined framework.
Implementations can use this instead of writing their own audit tool.

Usage in TOML:
    [mcp.tools.audit]
    builtin = "audit"
    description = "Run compliance audit"
"""

from __future__ import annotations

from pathlib import Path

from darnit.core.logging import get_logger

logger = get_logger("server.tools.builtin_audit")


async def builtin_audit(
    local_path: str = ".",
    level: int = 3,
    output_format: str = "markdown",
    tags: str | list[str] | None = None,
    owner: str | None = None,
    repo: str | None = None,
    host: str | None = None,
    *,
    _framework_name: str = "",
    _framework_path: Path | None = None,
) -> str:
    """Run a compliance audit on a repository.

    Loads controls from the framework TOML, runs each through the sieve
    verification pipeline via run_sieve_audit(), and returns a formatted report.

    Args:
        local_path: Path to the repository to audit.
        level: Maximum maturity level to check (default: 3).
        output_format: Output format - "markdown", "json", or "sarif".
        tags: Filter controls by tags (e.g., "domain=AC", "level=1").
        owner: Repository owner or namespace (auto-detected from git if not provided).
        repo: Repository name (auto-detected from git if not provided).
        host: Git host of owner/repo (default github.com). owner, repo, and host
            name the repository whose trust is decided from operator configuration.
        _framework_name: Internal - set by the factory at registration time.

    Returns:
        Formatted audit report.
    """
    import json as json_mod

    from darnit.config import (
        load_controls_from_effective,
        load_effective_config,
        load_effective_config_by_name,
        refuse_framework_inside_checkout,
    )
    from darnit.config.operator.loader import OperatorConfigError, resolve_operator_config
    from darnit.server.factory import registration_scope_warning
    from darnit.sieve.registry import get_control_registry
    from darnit.tools.audit import (
        audit_report_metadata,
        calculate_compliance,
        count_controls_per_level,
        describe_audit_filter,
        format_results_markdown,
        format_results_sarif,
        framework_metadata,
        run_sieve_audit,
    )

    repo_path = Path(local_path).resolve()
    if not repo_path.exists():
        return f"Error: Repository path not found: {repo_path}"

    if not _framework_name:
        return "Error: No framework name configured for this audit tool."

    try:
        operator_config = resolve_operator_config(repo_path)
    except OperatorConfigError as e:
        return f"Error: {e}"

    # Load effective config (framework TOML merged with operator configuration)
    try:
        if _framework_path is not None:
            refuse_framework_inside_checkout(_framework_path, repo_path)
            config = load_effective_config(_framework_path, operator=operator_config.config)
        else:
            config = load_effective_config_by_name(_framework_name, operator=operator_config.config)
    except Exception as e:
        return f"Error loading framework config '{_framework_name}': {e}"

    # Load TOML-defined controls
    try:
        toml_controls = load_controls_from_effective(config)
    except Exception as e:
        return f"Error loading controls: {e}"

    # Merge Python-defined controls that aren't in TOML
    registry = get_control_registry()
    toml_ids = {c.control_id for c in toml_controls}
    python_controls = [
        spec
        for spec in registry.get_all_specs()
        if spec.control_id not in toml_ids
    ]

    all_controls = toml_controls + python_controls
    all_controls.sort(key=lambda c: c.control_id)

    if not all_controls:
        return "No controls found for the requested level and filters."

    # Detect owner/repo for context
    from darnit.core.utils import detect_owner_repo
    from darnit.trust.decision import target_from_owner_repo

    target = target_from_owner_repo(owner, repo, host)
    detected_owner, detected_repo = detect_owner_repo(str(repo_path))
    owner = owner or detected_owner
    repo = repo or detected_repo

    # Normalize tags
    tags_list: list[str] | None = None
    if tags:
        if isinstance(tags, str):
            tags_list = [tags]
        else:
            tags_list = list(tags)

    # Delegate to canonical audit pipeline
    results, summary = run_sieve_audit(
        owner=owner,
        repo=repo,
        local_path=str(repo_path),
        default_branch="main",
        level=level,
        controls=all_controls,
        tags=tags_list,
        # Issue #542: all_controls is the framework's full set. Tags are
        # recorded by run_sieve_audit itself.
        cache_filtered=False,
        stop_on_llm=True,
        framework_name=_framework_name,
        operator_config=operator_config,
        target=target,
    )

    metadata = audit_report_metadata(operator_config, str(repo_path), target, _framework_name)
    warning = registration_scope_warning(repo_path)
    if warning:
        metadata.setdefault("warnings", []).append(warning)

    framework_info = framework_metadata(
        _framework_name, source=config._framework_config.metadata if config._framework_config else None
    )
    if output_format == "json":
        return json_mod.dumps(
            {
                "metadata": framework_info,
                **metadata,
                "summary": summary,
                "results": results,
            },
            indent=2,
            default=str,
        )

    audited_levels = sorted({r.get("level") for r in results if r.get("level") in (1, 2, 3)})
    audit_level = audited_levels[-1] if audited_levels else level
    # Issue #981: a tag-filtered audit assesses no level.
    audit_filter = describe_audit_filter(tags_list)
    compliance = calculate_compliance(results, audit_level, filtered=audit_filter is not None)
    if audited_levels:
        compliance = {lvl: v for lvl, v in compliance.items() if lvl in audited_levels}

    if output_format == "sarif":
        return format_results_sarif(
            owner=owner or "",
            repo=repo or "",
            results=results,
            summary=summary,
            compliance=compliance,
            level=audit_level,
            local_path=str(repo_path),
            framework_name=_framework_name,
            framework_info=framework_info,
        )

    display_name = framework_info["display_name"]
    report_title = f"{display_name} Audit Report" if display_name else "Compliance Audit Report"

    return format_results_markdown(
        owner=owner,
        repo=repo,
        results=results,
        summary=summary,
        compliance=compliance,
        level=level,
        local_path=str(repo_path),
        report_title=report_title,
        framework_name=_framework_name,
        framework_info=framework_info,
        audit_metadata=metadata,
        target=target,
        audit_filter=audit_filter,
        controls_per_level=count_controls_per_level(all_controls),
    )


__all__ = ["builtin_audit"]
