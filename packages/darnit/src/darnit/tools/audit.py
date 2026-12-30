"""Audit tool implementations.

This module provides the core audit functionality that can be used
either directly or through MCP tool registration.

Note: The full audit_openssf_baseline implementation remains in main.py
as the main MCP entry point. This module provides supporting functions
and can be used for programmatic access.
"""

import hashlib
from collections.abc import Collection
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from darnit.core.executables import distrust_repository
from darnit.core.logging import get_logger
from darnit.core.utils import (
    detect_repo_from_git,
    validate_local_path,
)
from darnit.sieve.models import CheckResult

if TYPE_CHECKING:
    from darnit.config.framework_schema import FrameworkMetadata
    from darnit.config.operator.loader import LoadedOperatorConfig
    from darnit.config.operator.schema import OperatorConfig

logger = get_logger("tools.audit")

# Sieve system imports - lazy loaded
_sieve_components = None
_toml_controls_registered: set[Path] = set()


def _get_sieve_components():
    """Lazily load sieve components."""
    global _sieve_components
    if _sieve_components is None:
        try:
            from darnit.sieve import (
                CheckContext,
                SieveOrchestrator,
                get_control_registry,
            )

            _sieve_components = {
                "SieveOrchestrator": SieveOrchestrator,
                "get_control_registry": get_control_registry,
                "CheckContext": CheckContext,
            }
        except ImportError:
            logger.warning("Sieve components not available")
            _sieve_components = {}
    return _sieve_components


def _register_toml_controls(framework_name: str | None = None) -> int:
    """Load and register controls from the framework TOML file.

    This enables declarative control definitions from openssf-baseline.toml
    to be used alongside (or instead of) Python-defined controls.

    Args:
        framework_name: Explicit framework name for TOML resolution.

    Returns:
        Number of controls registered from TOML
    """
    framework_path = _get_framework_config_path(framework_name)
    if not framework_path:
        logger.debug("No framework TOML found, skipping TOML control registration")
        return 0

    resolved_path = framework_path.resolve()
    if resolved_path in _toml_controls_registered:
        return 0

    try:
        from darnit.config import (
            load_controls_from_framework,
            load_framework_config,
        )
        from darnit.sieve.registry import register_control

        framework = load_framework_config(framework_path)
        controls = load_controls_from_framework(framework)

        registered = 0
        for control in controls:
            # TOML is the primary source of truth — overwrite Python-defined controls
            if register_control(control, overwrite=True):
                registered += 1
                logger.debug(f"Registered TOML control: {control.control_id}")

        _toml_controls_registered.add(resolved_path)
        if registered > 0:
            logger.info(f"Registered {registered} controls from {framework_path.name}")
        return registered

    except ImportError as e:
        logger.debug(f"Config loader not available: {e}")
        return 0
    except Exception as e:
        logger.warning(f"Error loading TOML controls: {e}")
        return 0


# =============================================================================
# User Configuration Loading
# =============================================================================


def _get_framework_config_path(framework_name: str | None = None) -> Path | None:
    """Get path to the framework TOML file via plugin discovery.

    Uses the PluginRegistry to resolve the framework TOML path by name.
    Falls back to the ComplianceImplementation protocol if a name is given.

    Args:
        framework_name: Explicit framework name (e.g., "openssf-baseline").
            If None, attempts auto-resolution via resolve_framework_path.

    Returns:
        Path to framework TOML file or None if not found
    """
    # Try PluginRegistry resolution first (works with or without a name)
    if framework_name:
        try:
            from darnit.config.merger import resolve_framework_path

            path = resolve_framework_path(framework_name)
            if path and path.exists():
                return path
        except Exception as e:
            logger.debug(f"Framework path resolution failed for '{framework_name}': {e}")

        # Fall back to ComplianceImplementation protocol
        try:
            from darnit.core.discovery import get_implementation

            impl = get_implementation(framework_name)
            if impl and hasattr(impl, "get_framework_config_path"):
                path = impl.get_framework_config_path()
                if path and path.exists():
                    return path
        except Exception as e:
            logger.debug(f"Implementation lookup failed for '{framework_name}': {e}")

    logger.debug("No framework config path resolved (framework_name=%s)", framework_name)
    return None


def _load_merged_stores(framework_name: str | None, operator: "OperatorConfig | None" = None) -> Any:
    """Return the merged ``StoresConfig`` for this audit run.

    Feature 033. Composes the framework TOML's ``[stores]`` block with
    operator configuration via the per-kind replacement rule baked into
    :func:`merge_configs`. Returns ``None`` when neither surface declares
    any stores; the caller treats None as "instantiate all filesystem
    defaults."
    """
    from darnit.config import load_framework_config, merge_configs

    framework_path = _get_framework_config_path(framework_name)
    if not framework_path:
        return operator.stores if operator is not None else None
    effective = merge_configs(load_framework_config(framework_path), operator)
    return getattr(effective, "stores", None)


def audit_cache_key(local_path: str, stores_config: Any) -> str:
    """Return the key the full audit of ``local_path`` is cached under.

    The one derivation for the writer (:func:`run_sieve_audit`), the reader
    and the invalidation. The default store's root already encodes the repository, so the
    key is fixed; a configured store may be shared across repositories, so the
    key encodes the path. Only unfiltered audits are cached (issue #542), so
    there is one entry per repository.
    """
    if stores_config is None or stores_config.cache is None:
        return "audit-cache"
    return hashlib.sha256(str(Path(local_path).resolve()).encode()).hexdigest()[:16]


def _is_filtered(tags: list[str] | None, controls: list | None, cache_filtered: bool | None) -> bool:
    """Return whether this audit covers less than the full control set (issue #542).

    Tags always mean filtered. Otherwise the caller's word decides. A caller
    that passed its own ``controls`` and did not say is treated as filtered:
    this function cannot tell a narrowed list from the full set, and a subset
    read back as a full audit makes remediation act on results that were never
    produced.
    """
    if tags:
        return True
    if cache_filtered is None:
        return controls is not None
    return cache_filtered


def _full_audit_cache_location(
    local_path: str,
    framework_name: str,
    operator_config: "LoadedOperatorConfig | None",
) -> tuple[Any, str]:
    """Return the (stores bundle, key) the full audit of ``local_path`` is cached at.

    The store and key :func:`run_sieve_audit` writes to, so an operator's
    ``[stores.cache]`` is honoured by the read and by the invalidation alike.
    The caller closes the bundle.
    """
    from darnit.stores.selection import resolve_stores

    if operator_config is None:
        from darnit.config.operator.loader import resolve_operator_config

        operator_config = resolve_operator_config(local_path)
    stores_config = _load_merged_stores(framework_name, operator_config.config)
    stores_bundle = resolve_stores(stores_config, repo_path=Path(local_path))
    return stores_bundle, audit_cache_key(local_path, stores_config)


def read_full_audit_cache(
    local_path: str,
    framework_name: str,
    level: int,
    operator_config: "LoadedOperatorConfig | None" = None,
    target: str | None = None,
) -> dict[str, Any] | None:
    """Return the cached full audit of ``framework_name`` at ``level``, or None.

    A cache from another framework, another level or another trust target is
    a miss (issue #542, issue #659). A filtered audit is never cached, so it
    cannot be returned here.
    """
    from darnit.core.audit_cache import read_audit_cache

    if operator_config is None:
        from darnit.config.operator.loader import resolve_operator_config

        operator_config = resolve_operator_config(local_path)
    stores_bundle, cache_key = _full_audit_cache_location(local_path, framework_name, operator_config)
    try:
        return read_audit_cache(
            local_path,
            ttl_seconds=operator_config.config.cache.ttl_seconds,
            expected_framework=framework_name,
            expected_level=level,
            expected_target=target,
            store=stores_bundle.cache,
            cache_key=cache_key,
        )
    finally:
        stores_bundle.close_all()


def invalidate_full_audit_cache(
    local_path: str,
    framework_name: str,
    operator_config: "LoadedOperatorConfig | None" = None,
) -> None:
    """Expire the cached full audit, in the place :func:`read_full_audit_cache` reads it.

    Remediation calls this after it changed something. With a configured
    ``[stores.cache]``, expiring the default store's entry would leave the
    configured one in place, and the next remediation would act on the audit
    from before the change.
    """
    from darnit.core.audit_cache import invalidate_audit_cache

    stores_bundle, cache_key = _full_audit_cache_location(local_path, framework_name, operator_config)
    try:
        invalidate_audit_cache(local_path, store=stores_bundle.cache, cache_key=cache_key)
    finally:
        stores_bundle.close_all()


def _load_merged_mcp_servers(framework_name: str | None, operator: "OperatorConfig | None" = None) -> dict[str, Any]:
    """Return the merged ``mcp_servers`` allowlist for this audit run.

    Composes the framework TOML's block with operator configuration via
    the standard :func:`merge_configs` rule (per-name replacement, spec
    FR-016). Returns an empty dict when neither surface declares any
    servers.
    """
    from darnit.config import load_framework_config, merge_configs

    framework_path = _get_framework_config_path(framework_name)
    if not framework_path:
        return dict(operator.mcp_servers) if operator is not None else {}
    effective = merge_configs(load_framework_config(framework_path), operator)
    return dict(effective.mcp_servers)


def _apply_operator_controls(controls: list[Any], framework_name: str | None, operator: "OperatorConfig") -> list[Any]:
    """Replace passes the operator overrides and add operator custom controls."""
    if not (operator.controls or operator.custom_controls):
        return controls
    framework_path = _get_framework_config_path(framework_name)
    if not framework_path:
        return controls

    from darnit.config import load_framework_config, merge_configs
    from darnit.config.control_loader import control_from_effective

    effective = merge_configs(load_framework_config(framework_path), operator)
    replaced = {cid for cid, o in operator.controls.items() if o.passes is not None} | set(operator.custom_controls)
    result = [
        control_from_effective(c.control_id, effective.controls[c.control_id])
        if c.control_id in replaced and c.control_id in effective.controls
        else c
        for c in controls
    ]
    present = {c.control_id for c in result}
    result.extend(
        control_from_effective(cid, effective.controls[cid]) for cid in operator.custom_controls if cid not in present
    )
    return result


def _load_framework(framework_name: str | None) -> Any | None:
    framework_path = _get_framework_config_path(framework_name)
    if not framework_path:
        return None
    from darnit.config import load_framework_config

    return load_framework_config(framework_path)


def _claim_controls(framework: Any | None, operator: "OperatorConfig") -> dict[str, Any]:
    """Control definitions claims are assessed against: the framework's plus the operator's custom controls.

    A custom control replaces a framework control with the same id, as in
    :func:`merge_configs` (framework-design 14.3).
    """
    controls = dict(framework.controls) if framework is not None else {}
    controls.update(operator.custom_controls)
    return controls


def _known_control_ids(controls: list[Any], framework: Any | None, operator: "OperatorConfig") -> set[str]:
    """Control ids the framework (and operator configuration) define, for validating claims."""
    known = {c.control_id for c in controls} | set(operator.custom_controls)
    if framework is not None:
        known |= set(framework.controls)
    return known


def _framework_plugins(framework_name: str | None, framework: Any | None) -> set[str] | None:
    """The plugins an audit of the framework registers step types for: its own and its composed sources'."""
    from darnit.core.composition import _TAG_COMPOSED_FROM

    plugins = {framework_name} if framework_name else set()
    if framework is not None:
        plugins.add(framework.metadata.name)
        plugins |= {c.tags[_TAG_COMPOSED_FROM] for c in framework.controls.values() if c.tags.get(_TAG_COMPOSED_FROM)}
    return plugins or None


def audit_report_metadata(
    operator_config: "LoadedOperatorConfig",
    local_path: str,
    target: str | None = None,
    framework_name: str | None = None,
) -> dict[str, Any]:
    """Report fields every driver adds to an audit's output (feature 040).

    ``operator_config`` names the operator configuration the run used,
    ``trust`` records whether the audited repository is trusted and why
    (``target`` is the repository identity the operator named, if any),
    ``ignored_repository_settings`` lists tool settings the audited
    repository tried to supply, each with the place it now belongs,
    ``unknown_assertions`` lists not-applicable claims about controls
    ``framework_name`` does not define (they have no effect), and
    ``warnings`` (present only when non-empty) carries the notice that a
    ``.baseline.toml`` in the repository was ignored, the errors of a
    ``.project/`` file that is present but invalid (not read, and never
    written; feature 042, FR-019),
    and the plugin step type registrations that were refused (feature 044),
    which are also logged. Only refusals attempted by the audited framework's
    plugins (including the frameworks it composes) are reported: the registry
    is process-wide, and another framework's refusals change nothing this
    audit runs. With no framework named, every refusal is reported.
    """
    from darnit.config.loader import load_project_config_checked
    from darnit.config.merger import baseline_toml_warnings, find_ignored_repository_settings
    from darnit.sieve.handler_registry import get_sieve_handler_registry
    from darnit.trust.assertions import unknown_assertions
    from darnit.trust.decision import decide_trust

    framework = _load_framework(framework_name)
    unknown = (
        unknown_assertions(local_path, _known_control_ids([], framework, operator_config.config))
        if framework is not None
        else []
    )
    metadata: dict[str, Any] = {
        "operator_config": operator_config.report(),
        "trust": decide_trust(target, operator_config.config, local_path).report(),
        "ignored_repository_settings": [
            asdict(setting) for setting in find_ignored_repository_settings(Path(local_path))
        ],
        "unknown_assertions": [
            {"control_id": a.control_id, "location": a.location, "asserted_by": a.asserted_by, "reason": a.reason}
            for a in unknown
        ],
    }
    warnings = baseline_toml_warnings(Path(local_path))
    warnings += [
        f"Invalid project file, not read and not written: {error}"
        for error in load_project_config_checked(local_path).errors
    ]
    plugins = _framework_plugins(framework_name, framework)
    warnings += [
        refusal.message()
        for refusal in get_sieve_handler_registry().refused_registrations
        if plugins is None or refusal.attempted_by in plugins
    ]
    for warning in warnings:
        logger.warning(warning)
    if warnings:
        metadata["warnings"] = warnings
    return metadata


def _resolve_audit_context(
    local_path: str,
    *,
    target: str | None = None,
    operator: "OperatorConfig | None" = None,
    definitions: dict[str, Any] | None = None,
    owner: str | None = None,
    repo: str | None = None,
    detect_keys: set[str] | None = None,
) -> Any:
    """The context resolver's view for an audit, or None when it cannot be read (non-fatal)."""
    try:
        from darnit.config.context_resolve import resolve_context

        return resolve_context(
            local_path,
            definitions,
            target=target,
            operator=operator,
            owner=owner,
            repo=repo,
            detect=bool(detect_keys),
            detect_keys=detect_keys,
        )
    except Exception as e:  # noqa: BLE001 - context must not break an audit
        logger.debug("Context resolution failed (non-fatal): %s", e)
        return None


def _applicability_context(
    local_path: str,
    owner: str | None,
    project_store: Any = None,
    *,
    target: str | None = None,
    operator: "OperatorConfig | None" = None,
    definitions: dict[str, Any] | None = None,
    resolved: Any = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    """Context for ``when``-clause evaluation, as an audit sees it.

    Returns the project context, the values darnit detected itself in this
    run, and the keys of the project context whose value came from the
    audited repository, mapped to where each was read (feature 040, FR-013a).

    Context values come only from the resolver's usable mapping (feature
    042, FR-006): a stored value without a matching confirmation is a
    candidate and is not used. A value confirmed in the repository is the
    repository's own statement, so a not-applicable claim it implies is
    assessed like any other; a value the operator confirmed operator-side is
    the operator's decision and is not a repository claim.

    This is the when-clause context, not what a step expression's
    ``project`` reads: that is ``resolved.usable()`` alone (framework-design
    3.7). ``resolved`` is the resolver's view when the caller already has it.
    """
    project_context: dict[str, Any] = {}
    detected_context: dict[str, Any] = {}
    repository_values: dict[str, str] = {}
    if resolved is None:
        resolved = _resolve_audit_context(local_path, target=target, operator=operator, definitions=definitions)

    try:
        from darnit.context.auto_detect import collect_auto_context

        detected_context = collect_auto_context(
            local_path,
            include_stored=False,
            definitions=resolved.definitions if resolved else definitions,
            target=target,
        )
        project_context.update(detected_context)
    except Exception as e:
        logger.debug("Auto-detect context failed (non-fatal): %s", e)

    # Merge order: detected < .project/ mapper < usable context values.
    try:
        from darnit.context.dot_project_mapper import DotProjectMapper

        mapper = DotProjectMapper(
            local_path,
            owner=owner or "",
            project_store=project_store,
        )
        mapper_context = mapper.get_context()
        if mapper_context:
            project_context.update(mapper_context)
            repository_values.update(dict.fromkeys(mapper_context, ".project/project.yaml"))
            logger.debug(
                "Injected %d .project/ mapper context variables",
                len(mapper_context),
            )
    except Exception as e:
        logger.debug(".project/ mapper context failed (non-fatal): %s", e)

    if resolved is not None:
        usable = resolved.usable()
        project_context.update(usable)
        for key in usable:
            value = resolved.values[key]
            if value.location and value.confirmation is not None and value.confirmation.location == "repository":
                repository_values[key] = value.location

    return project_context, detected_context, repository_values


def prepare_claim_confirmations(
    local_path: str,
    control_ids: list[str],
    framework_name: str,
    operator: "OperatorConfig",
    owner: str | None,
    repo: str | None,
    target: str | None = None,
) -> dict[str, tuple[Any, str, dict[str, Any] | None]]:
    """The current claim, evidence digest, and any contradiction for each claimed control.

    Used to record an operator-side confirmation bound to what the claim and
    its evidence say now (feature 040, FR-019). Controls without a
    not-applicable claim are absent from the result.

    Raises:
        ValueError: ``framework_name`` cannot be resolved.
    """
    distrust_repository(local_path)
    from darnit.trust.assertions import (
        collect_assertions,
        context_value_assertions,
        evidence_digest,
        find_contradiction,
        observe_context_evidence,
    )

    framework = _load_framework(framework_name)
    if framework is None:
        raise ValueError(f"framework {framework_name!r} could not be loaded")
    wanted = set(control_ids)
    claims = {
        a.control_id: a
        for a in collect_assertions(local_path, _known_control_ids([], framework, operator))
        if a.control_id in wanted
    }
    from darnit.config.context_storage import framework_definitions

    context, detected, repository_values = _applicability_context(
        local_path, owner, target=target, operator=operator, definitions=framework_definitions(framework)
    )
    claim_controls = _claim_controls(framework, operator)
    controls_when = {
        cid: claim_controls[cid].when for cid in wanted if cid in claim_controls and claim_controls[cid].when
    }
    for claim in context_value_assertions(controls_when, context, detected, repository_values):
        claims.setdefault(claim.control_id, claim)

    prepared = {}
    for control_id, claim in claims.items():
        control = claim_controls.get(control_id)
        contradicted_by = getattr(control, "contradicted_by", None)
        evidence = None
        contradiction = None
        if contradicted_by is not None:
            definition = framework.context.definitions.get(contradicted_by.context)
            pipeline = definition.detect if definition is not None else None
            evidence = observe_context_evidence(contradicted_by, pipeline, local_path, owner, repo)
            contradiction = find_contradiction(contradicted_by, evidence) if evidence.obtained else None
        prepared[control_id] = (claim, evidence_digest(claim, evidence), contradiction)
    return prepared


def _assess_assertions(
    local_path: str,
    controls: list[Any],
    known_control_ids: set[str],
    framework: Any | None,
    trust: Any,
    owner: str | None,
    repo: str | None,
    context: dict[str, Any],
    detected: dict[str, Any],
    repository_values: dict[str, str],
    operator: "OperatorConfig",
) -> dict[str, Any]:
    """Outcome of every not-applicable claim about the audited controls (feature 040, FR-013a to FR-019)."""
    from darnit.trust.assertions import (
        assess_assertion,
        collect_assertions,
        context_value_assertions,
        observe_context_evidence,
    )
    from darnit.trust.confirmations import load_confirmations

    audited = {c.control_id for c in controls}
    claims = {a.control_id: a for a in collect_assertions(local_path, known_control_ids) if a.control_id in audited}
    controls_when = {c.control_id: c.metadata.get("when") for c in controls if c.metadata.get("when")}
    for claim in context_value_assertions(controls_when, context, detected, repository_values):
        claims.setdefault(claim.control_id, claim)
    if not claims:
        return {}

    identity = trust.repository
    repository = identity.canonical if identity is not None and identity.trusted_eligible else None
    confirmations = load_confirmations(repository, checkout=local_path) if repository else []
    definitions = framework.context.definitions if framework is not None else {}
    evidence: dict[str, Any] = {}

    def observer(contradicted_by: Any) -> Any:
        def observe() -> Any:
            key = contradicted_by.context
            if key not in evidence:
                definition = definitions.get(key)
                pipeline = definition.detect if definition is not None else None
                evidence[key] = observe_context_evidence(contradicted_by, pipeline, local_path, owner, repo)
            return evidence[key]

        return observe

    claim_controls = _claim_controls(framework, operator)
    assessments = {}
    for control_id, claim in claims.items():
        control = claim_controls.get(control_id)
        contradicted_by = getattr(control, "contradicted_by", None)
        assessments[control_id] = assess_assertion(
            claim,
            trusted=trust.trusted and framework is not None,
            contradicted_by=contradicted_by,
            observe=observer(contradicted_by) if contradicted_by is not None else None,
            repository=repository,
            confirmations=confirmations,
        )
    return assessments


def judgment_consultations(
    local_path: str,
    control_ids: list[str],
    framework_name: str,
    operator_config: "LoadedOperatorConfig",
    owner: str | None,
    repo: str | None,
    target: str | None,
) -> dict[str, dict[str, Any] | None]:
    """The model step's consultation for each control, as an audit of ``local_path`` produces it now.

    Used to check a submitted judgment's citations and to confirm a PASS
    candidate against the current evidence (feature 041). Only the requested
    controls are evaluated (#653); a control's judged content does not depend
    on any other control. A control whose audit does not reach its model step
    maps to None.

    Raises:
        ValueError: the repository cannot be audited.
    """
    by_id = {
        r["id"]: r
        for r in judgment_audit(
            local_path, framework_name, operator_config, owner, repo, target, control_ids=control_ids
        )
    }
    return {
        control_id: ((by_id.get(control_id) or {}).get("evidence") or {}).get("llm_consultation") or None
        for control_id in control_ids
    }


def judgment_audit(
    local_path: str,
    framework_name: str,
    operator_config: "LoadedOperatorConfig",
    owner: str | None,
    repo: str | None,
    target: str | None,
    *,
    control_ids: Collection[str] | None = None,
) -> list[CheckResult]:
    """The audit of ``local_path`` that judgment requests and judgment checks are built from.

    With ``control_ids``, only those controls are evaluated (#653).

    Raises:
        ValueError: the repository cannot be audited.
    """
    owner, repo, resolved_path, default_branch, error = prepare_audit(owner, repo, local_path)
    if error:
        raise ValueError(error)
    results, _summary = run_sieve_audit(
        owner or "",
        repo or "",
        resolved_path,
        default_branch,
        control_ids=control_ids,
        framework_name=framework_name,
        operator_config=operator_config,
        target=target,
        write_cache=False,
    )
    return results


def framework_metadata(framework_name: str | None, *, source: "FrameworkMetadata | None" = None) -> dict[str, str]:
    """Return the framework metadata block for the audit output header (issue #350).

    Every audit output format (markdown, JSON, SARIF, summary) includes
    this block so a reader knows what implementation + upstream spec
    version the audit was evaluated against. Without it, a report from
    ``OSPS v2025.10.10`` is indistinguishable from ``OSPS v2026.02.19``.

    Args:
        framework_name: Implementation identifier (e.g., "openssf-baseline").
            When None or the implementation is not installed, returns a
            best-effort block with the name (or "unknown") and an ISO
            timestamp -- never raises.
        source: Metadata from the loaded TOML, when available, takes
            precedence over an installed implementation with the same name.

    Returns:
        Dict with keys:
        - ``name``: implementation identifier (or "unknown")
        - ``display_name``: human-readable name
        - ``version``: implementation version (e.g., "0.1.0")
        - ``spec_version``: upstream standard version (e.g., "OSPS v2026.02.19")
        - ``generated_at``: ISO-8601 UTC timestamp
    """
    from datetime import UTC, datetime

    generated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    fallback: dict[str, str] = {
        "name": framework_name or "unknown",
        "display_name": "",
        "version": "",
        "spec_version": "",
        "generated_at": generated_at,
    }
    if not framework_name:
        return fallback
    try:
        from darnit.core.discovery import get_implementation

        impl = source or get_implementation(framework_name)
    except Exception:  # noqa: BLE001
        return fallback
    if impl is None:
        return fallback
    return {
        "name": getattr(impl, "name", framework_name) or framework_name,
        "display_name": getattr(impl, "display_name", "") or "",
        "version": getattr(impl, "version", "") or "",
        "spec_version": getattr(impl, "spec_version", "") or "",
        "generated_at": generated_at,
    }


def prepare_audit(
    owner: str | None, repo: str | None, local_path: str
) -> tuple[str | None, str | None, str, str, str | None]:
    """Prepare for running an audit by validating and resolving inputs.

    Args:
        owner: GitHub org/user (optional, auto-detected if not provided)
        repo: Repository name (optional, auto-detected if not provided)
        local_path: Path to repository

    Returns:
        Tuple of (owner, repo, resolved_path, default_branch, error_message)
        If error_message is not None, preparation failed.
    """
    # Validate local path
    resolved_path, error = validate_local_path(local_path, owner, repo)
    if error:
        return None, None, resolved_path, "main", error

    default_branch = "main"

    # If both owner and repo provided, use them directly
    if owner and repo:
        # Try to get default branch from git, but don't fail if we can't
        detected = detect_repo_from_git(resolved_path)
        if detected:
            default_branch = detected.get("default_branch", "main")
        return owner, repo, resolved_path, default_branch, None

    # Auto-detect owner/repo if not provided
    detected = detect_repo_from_git(resolved_path)
    if detected:
        owner = owner or detected["owner"]
        repo = repo or detected["repo"]
        default_branch = detected.get("default_branch", "main")
        return owner, repo, resolved_path, default_branch, None
    else:
        return (
            None,
            None,
            resolved_path,
            default_branch,
            ("Could not auto-detect owner/repo. Please provide owner and repo parameters."),
        )


def run_checks(
    owner: str,
    repo: str,
    local_path: str,
    default_branch: str,
    level: int = 3,
    stop_on_llm: bool = True,
    evaluate_claims: bool = True,
    framework_name: str | None = None,
    operator_config: "LoadedOperatorConfig | None" = None,
    target: str | None = None,
) -> tuple[list[CheckResult], dict[str, str]]:
    """Run OSPS baseline checks at the specified level.

    Thin wrapper around run_sieve_audit() that returns the
    (results, skipped_controls) tuple expected by CLI and
    remediation orchestrator callers.

    Args:
        owner: GitHub org/user
        repo: Repository name
        local_path: Path to repository
        default_branch: Default branch name
        level: Maximum level to check (1, 2, or 3)
        stop_on_llm: Return PENDING (llm_judgment) for LLM consultation
        evaluate_claims: Evaluate the repository's not-applicable claims
            (see :func:`run_sieve_audit`).
        framework_name: Explicit framework name (e.g., "openssf-baseline").
        operator_config: Operator configuration for this run. If None,
            resolved from the launch options for ``local_path``.
        target: Repository identity the operator named, for the trust decision.

    Returns:
        Tuple of (check_results, skipped_controls)
        where skipped_controls maps each control whose not-applicable claim
        was honored to the claim's reason
    """
    results, _summary = run_sieve_audit(
        owner,
        repo,
        local_path,
        default_branch,
        level,
        evaluate_claims=evaluate_claims,
        stop_on_llm=stop_on_llm,
        framework_name=framework_name,
        operator_config=operator_config,
        target=target,
    )

    skipped_controls = {
        r["id"]: r["assertion"].get("reason") or "asserted not applicable"
        for r in results
        if (r.get("assertion") or {}).get("outcome") == "honored"
    }
    return results, skipped_controls


def run_sieve_audit(
    owner: str,
    repo: str,
    local_path: str,
    default_branch: str,
    level: int = 3,
    *,
    controls: list | None = None,
    tags: list[str] | None = None,
    control_ids: Collection[str] | None = None,
    cache_filtered: bool | None = None,
    evaluate_claims: bool = True,
    stop_on_llm: bool = True,
    framework_name: str | None = None,
    operator_config: "LoadedOperatorConfig | None" = None,
    target: str | None = None,
    write_cache: bool = True,
) -> tuple[list[CheckResult], dict[str, int]]:
    """Run a sieve-based compliance audit -- the canonical audit pipeline.

    All code paths that run audits MUST delegate to this function.
    No other module SHALL reimplement the sieve verification loop.

    This implements the 4-phase verification model:
    1. DETERMINISTIC - File existence, API checks, config lookups, external commands
    2. PATTERN - Regex matching, content analysis
    3. LLM - LLM-assisted analysis (returns PENDING for consultation)
    4. MANUAL - Always returns WARN with verification steps

    Args:
        owner: GitHub org/user
        repo: Repository name
        local_path: Path to repository
        default_branch: Default branch name
        level: Maximum level to check (1, 2, or 3)
        controls: Pre-loaded ControlSpec objects. If None, loads from
            TOML/registry automatically.
        tags: Tag filters to apply to controls (e.g., ["domain=AC"]).
        control_ids: Evaluate only these controls. They are selected after the
            framework's and the operator's controls are loaded and the level and
            tag filters applied, so each is evaluated exactly as in a full audit.
            Such a run is filtered and never cached.
        evaluate_claims: Evaluate the repository's not-applicable claims
            (``.project/darnit.yaml`` and applicability-changing
            ``.project/`` context values) and report each with the
            claimed control's result. When False, claims are ignored and
            every control is evaluated normally.
        stop_on_llm: Return PENDING (llm_judgment) for LLM consultation.
        framework_name: Explicit framework name (e.g., "openssf-baseline").
            Required when controls is None and multiple implementations are
            installed.
        operator_config: Operator configuration for this run. If None,
            resolved from the launch options for ``local_path``; an
            unusable operator configuration raises ``OperatorConfigError``.
        target: Repository identity the operator named. It decides whether
            the repository is trusted, and so whether claims can be honored.
        write_cache: Write the results to the audit cache. A subset run, such
            as remediation's re-check (feature 043), passes False so it does
            not replace the full-audit cache.
        cache_filtered: Whether ``controls`` is narrower than the framework's
            full set. A filtered audit is not cached (issue #542). When unset,
            a caller that passes ``controls`` is treated as filtered.

    Returns:
        Tuple of (results, summary) where results is a list of check result
        dicts and summary contains status counts (PASS, FAIL, WARN, etc.).
    """
    # Every audit comes through here, whichever tool or plugin starts it.
    distrust_repository(local_path)
    sieve = _get_sieve_components()
    if not sieve:
        raise RuntimeError("Sieve components not available. Ensure darnit is properly installed with all dependencies.")

    get_control_registry = sieve["get_control_registry"]
    SieveOrchestrator = sieve["SieveOrchestrator"]
    CheckContext = sieve["CheckContext"]

    if operator_config is None:
        from darnit.config.operator.loader import resolve_operator_config

        operator_config = resolve_operator_config(local_path)
    operator = operator_config.config

    # A plugin the operator's plugins.allowed leaves out is not loaded
    # (framework-design 6.6), including for a configuration passed in.
    from darnit.core.discovery import set_allowed_plugins

    set_allowed_plugins(operator.plugins.allowed)

    resolved_fw = framework_name

    if resolved_fw:
        from darnit.config.merger import ensure_framework_allowed, require_framework_name

        require_framework_name(resolved_fw)
        ensure_framework_allowed(resolved_fw, operator)

    # Register the framework's custom sieve handlers (issue #427). This runs
    # regardless of whether `controls` was supplied: a caller passing
    # pre-loaded ControlSpecs still needs the handlers those specs reference
    # to exist in the registry. Previously this happened only in the MCP
    # server factory, so plugin-provided handlers were missing from every
    # other entry point and their controls silently fell through to `manual`.
    from darnit.core.discovery import register_implementation_handlers

    register_implementation_handlers(resolved_fw)

    # Resolve controls: use provided list or load from TOML/registry
    if controls is not None:
        all_controls = list(controls)
    else:
        # Register controls from TOML framework definition (primary source of truth)
        _register_toml_controls(resolved_fw)

    framework = _load_framework(resolved_fw)

    if controls is None:
        if framework is not None:
            # The audit's controls come from its own framework definition, not
            # from the process-wide registry, which also holds every control an
            # earlier audit in this process registered (#442).
            from darnit.config import load_controls_from_framework

            all_controls = [c for c in load_controls_from_framework(framework) if (c.level or 0) <= level]
        else:
            registry = get_control_registry()
            all_controls = []
            for lvl in range(1, level + 1):
                all_controls.extend(registry.get_specs_by_level(lvl))
        all_controls = _apply_operator_controls(all_controls, resolved_fw, operator)

    known_control_ids = _known_control_ids(all_controls, framework, operator)

    # Filter by level (applies to both provided and loaded controls)
    all_controls = [c for c in all_controls if (c.level or 0) <= level]

    # Filter by tags if specified
    if tags:
        try:
            from darnit.filtering import filter_controls, parse_tags_arg

            tag_filters = parse_tags_arg(tags) if isinstance(tags, (str, list)) else tags
            if isinstance(tag_filters, str):
                tag_filters = [tag_filters]
            all_controls = filter_controls(all_controls, tag_filters)
        except ImportError:
            logger.debug("Filtering module not available, skipping tag filter")

    if control_ids is not None:
        wanted = set(control_ids)
        all_controls = [c for c in all_controls if c.control_id in wanted]
        cache_filtered = True

    orchestrator = SieveOrchestrator(stop_on_llm=stop_on_llm)
    from darnit.core.models import ExecutionContext

    execution_context = ExecutionContext(
        owner=owner,
        repo=repo,
        local_path=local_path,
    )

    # Feature 031: populate the MCP-server allowlist on the execution
    # context so the sieve orchestrator can lazy-construct the pool when
    # a control's pass references `handler = "mcp"`. Failure to load
    # merged config here is non-fatal -- audits that don't use MCP
    # simply see an empty allowlist and any mcp handler pass resolves
    # ERROR ("unknown MCP server: ...") at dispatch time.
    try:
        execution_context.mcp_servers = _load_merged_mcp_servers(resolved_fw, operator)
    except Exception as err:  # noqa: BLE001 - config load must not break audit
        logger.debug("MCP allowlist load failed (non-fatal): %s", err)
    all_results: list[CheckResult] = []

    # Feature 033: resolve the pluggable-stores bundle for this audit
    # run. Zero-config produces filesystem defaults (constitution I).
    from darnit.stores.selection import resolve_stores

    stores_config = _load_merged_stores(resolved_fw, operator)
    stores_bundle = resolve_stores(stores_config, repo_path=Path(local_path))
    execution_context.stores = stores_bundle

    from darnit.config.context_storage import framework_definitions

    definitions = framework_definitions(framework) if framework is not None else None
    # Resolve auto-detectable keys used by selected verification steps.
    detect_keys = {
        key
        for spec in all_controls
        for step in spec.metadata.get("handler_invocations", [])
        for key in (step.when or {})
        if definitions and key in definitions and definitions[key].auto_detect and definitions[key].detect
    }
    resolved_context = _resolve_audit_context(
        local_path,
        target=target,
        operator=operator,
        definitions=definitions,
        owner=owner,
        repo=repo,
        detect_keys=detect_keys,
    )
    usable_project = resolved_context.usable() if resolved_context is not None else {}
    project_context, detected_context, repository_values = _applicability_context(
        local_path,
        owner,
        stores_bundle.project,
        target=target,
        operator=operator,
        definitions=definitions,
        resolved=resolved_context,
    )

    if project_context:
        logger.info("Project context for when-clause evaluation: %s", project_context)

    from darnit.trust.decision import decide_trust
    from darnit.trust.judgments import apply_stored_judgment, load_judgment_records

    trust = decide_trust(target, operator, local_path)

    # Feature 041: PASS candidates and their confirmations, stored operator-side
    # under the repository identity the operator (or CI metadata) named.
    identity = trust.repository
    judgment_repository = identity.canonical if identity is not None and identity.trusted_eligible else None
    stored_candidates, candidate_confirmations = load_judgment_records(judgment_repository, checkout=local_path)

    # Feature 040: not-applicable claims -- explicit ones and context values
    # read from the repository that make a control not applicable -- count
    # only when honored (trusted, reasoned, uncontradicted, or confirmed).
    assessments: dict[str, Any] = {}
    if evaluate_claims:
        assessments = _assess_assertions(
            local_path,
            all_controls,
            known_control_ids,
            framework,
            trust,
            owner,
            repo,
            project_context,
            detected_context,
            repository_values,
            operator,
        )

    from darnit.sieve.models import SieveResult
    from darnit.trust.assertions import neutral_context

    # Feature 040: a value read from the repository excludes a control or a
    # step only when an honored claim backs it (framework-design 5.1.1).
    unhonored_neutral = (
        neutral_context(repository_values, project_context, detected_context, repository_values)
        if repository_values
        else None
    )

    # Run sieve verification for each control
    for spec in all_controls:
        control_id = spec.control_id
        assessment = assessments.get(control_id)
        honored = assessment is not None and assessment.outcome == "honored"
        when_clause = spec.metadata.get("when")

        if honored and assessment.assertion.origin == "explicit_claim":
            result_dict = SieveResult(
                control_id=control_id,
                status="N/A",
                message=f"Not applicable (asserted by {assessment.assertion.asserted_by})",
                level=spec.level,
                source="assertion",
                authority="asserted",
            ).to_legacy_dict()
            if when_clause:
                result_dict["when"] = when_clause
            result_dict["assertion"] = assessment.report()
            all_results.append(result_dict)
            continue

        # Create check context
        context = CheckContext(
            owner=owner,
            repo=repo,
            local_path=local_path,
            default_branch=default_branch,
            control_id=control_id,
            control_metadata={
                "name": spec.name,
                "description": spec.description,
                "full": spec.metadata.get("full", ""),
            },
            locator_config=spec.locator_config,
            project_context=dict(project_context),
            usable_project=dict(usable_project),
            neutral_context=None if honored or unhonored_neutral is None else dict(unhonored_neutral),
            execution_context=execution_context,
        )

        # Run sieve verification
        sieve_result = orchestrator.verify(spec, context)
        stored_result = apply_stored_judgment(
            sieve_result,
            judgment_repository,
            candidates=stored_candidates,
            confirmations=candidate_confirmations,
        )
        if stored_result is not sieve_result:
            sieve_result = stored_result
            orchestrator.record_result(sieve_result)

        # Convert to legacy dict format
        result_dict = sieve_result.to_legacy_dict()

        # Attach when clause metadata so the formatter can hint about
        # controls that may become N/A once project context is confirmed.
        if when_clause:
            result_dict["when"] = when_clause

        if assessment is not None:
            if honored and result_dict.get("status") == "N/A":
                result_dict["authority"] = "asserted"
            result_dict["assertion"] = assessment.report()

        all_results.append(result_dict)

    summary = summarize_results(all_results)

    # Write results to cache so remediate can skip re-running the audit.
    # Feature 035: route through stores_bundle.cache so [stores.cache] TOML
    # config actually redirects the on-disk location. Pick the cache_key
    # by whether the operator configured a store: default store's root
    # already encodes repo identity (uses fixed "audit-cache"); configured
    # store's root is operator-picked and may be shared across repos, so
    # the key must encode repo identity.
    # Issue #542: only an unfiltered audit is cached. A subset stored here
    # would be read back by remediation as if it were the full audit.
    cache_filtered = _is_filtered(tags, controls, cache_filtered)
    cache_key = audit_cache_key(local_path, stores_config)

    from darnit.core.audit_cache import write_audit_cache

    # write_audit_cache is best-effort per FR-007 -- it swallows and logs
    # internally. The enclosing try/except is defensive belt-and-braces
    # against any unexpected exception path (e.g. TypeError from a
    # future signature change).
    if write_cache and not cache_filtered:
        try:
            write_audit_cache(
                local_path,
                all_results,
                summary,
                level,
                resolved_fw or "",
                target=target,
                store=stores_bundle.cache,
                cache_key=cache_key,
            )
        except Exception as exc:
            logger.warning("Failed to write audit cache (non-fatal): %s", exc)

    # Feature 033: release backend resources at audit-boundary teardown.
    # close() implementations are required to be idempotent (FR-019); any
    # per-store failure is logged and swallowed by close_all() itself.
    stores_bundle.close_all()

    return all_results, summary


def describe_audit_filter(tags: list[str] | None = None, profile: str | None = None) -> str | None:
    """Describe the filter that narrowed an audit, or None for a full audit (#981)."""
    parts = []
    if profile:
        parts.append(f"profile {profile}")
    if tags:
        parts.append("tags " + ", ".join(tags))
    return "; ".join(parts) or None


def count_controls_per_level(controls: list[Any]) -> dict[int, int]:
    """Count controls by level, for reporting how much of a level a filtered audit ran."""
    counts: dict[int, int] = {}
    for control in controls:
        lvl = getattr(control, "level", None) or 1
        counts[lvl] = counts.get(lvl, 0) + 1
    return counts


def calculate_compliance(
    results: list[dict[str, Any]], level: int = 3, *, filtered: bool = False
) -> dict[int, bool]:
    """Calculate level compliance from check results.

    A level is compliant only when every applicable control at that level
    has explicitly PASSED.  Controls that are WARN (needs verification),
    FAIL, ERROR, or PENDING (including a PASS candidate awaiting
    confirmation) are all treated as non-compliant because
    we cannot confirm the control is satisfied.  Only N/A controls are
    excluded from the calculation; a not-applicable claim is N/A only when
    honored.  A level with a pending claim is not compliant until the claim
    is confirmed (feature 040); a contradicted claim has no effect.

    A filtered audit (tags or a profile) assesses no level: the results
    cannot show that the controls left out passed, so every level is
    non-compliant (#981).

    Args:
        results: List of check results
        level: Maximum level to calculate
        filtered: Whether tags or a profile narrowed the audit

    Returns:
        Dict mapping level number to compliance status
    """
    if filtered:
        return dict.fromkeys(range(1, level + 1), False)

    compliance = {}

    for lvl in range(1, level + 1):
        at_level = [r for r in results if (r.get("level") or 1) == lvl]
        pending = any((r.get("assertion") or {}).get("outcome") == "pending" for r in at_level)
        level_results = [r for r in at_level if r.get("status") != "N/A"]
        all_pass = all(r.get("status") == "PASS" for r in level_results)
        compliance[lvl] = all_pass and len(level_results) > 0 and not pending

    return compliance


def summarize_results(results: list[CheckResult]) -> dict[str, int]:
    """Summarize check results by status.

    Args:
        results: List of check results

    Returns:
        Dict with status counts
    """
    summary = {
        "PASS": 0,
        "FAIL": 0,
        "WARN": 0,
        "N/A": 0,
        "ERROR": 0,
        "PENDING": 0,  # Sieve: awaiting a model judgment or a confirmation
        "total": len(results),
    }

    for r in results:
        status = r.get("status", "ERROR")
        if status in summary:
            summary[status] += 1
        else:
            summary["ERROR"] += 1

    return summary


def _get_control_help(control_id: str, framework_name: str | None = None) -> str | None:
    """Get help_md for a control from the framework config.

    Args:
        control_id: Control identifier (e.g., "OSPS-BR-04.01")
        framework_name: Framework name for config resolution.

    Returns:
        Help markdown string or None if not found
    """
    try:
        framework_path = _get_framework_config_path(framework_name)
        if not framework_path:
            return None

        from darnit.config import load_framework_config

        framework = load_framework_config(framework_path)

        if framework.controls and control_id in framework.controls:
            return framework.controls[control_id].help_md
    except Exception:
        pass
    return None


def format_results_markdown(
    owner: str,
    repo: str,
    results: list[dict[str, Any]],
    summary: dict[str, int],
    compliance: dict[int, bool],
    level: int,
    local_path: str | None = None,
    report_title: str = "Compliance Audit Report",
    remediation_map: dict[str, Any] | None = None,
    framework_name: str | None = None,
    audit_metadata: dict[str, Any] | None = None,
    target: str | None = None,
    framework_info: dict[str, str] | None = None,
    run_mode: str | None = None,
    audit_filter: str | None = None,
    controls_per_level: dict[int, int] | None = None,
) -> str:
    """Format audit results as Markdown.

    Args:
        owner: Repository owner
        repo: Repository name
        results: List of check results
        summary: Status summary
        compliance: Level compliance
        level: Maximum level checked
        local_path: Path to the repository (for pending context)
        target: Repository identity the caller named, so pending context
            reads operator-side confirmations for an untrusted repository
        report_title: Title for the report H1 heading.
        framework_name: Framework name used to resolve the framework TOML
            for per-control help text on failures.
        remediation_map: Implementation-provided mapping of control IDs to
            remediation tools. Structure:
            {
                "groups": [{"name": str, "tool": str, "description": str,
                            "control_ids": set[str]}],
                "bulk_tool": str,
                "bulk_description": str,
                "branch_name": str,
                "framework_name": str,
                "pending_data_tool": str,  # optional
            }
            It is how the implementation says which tools its server has.
            Without it the report names no remediation, git workflow, or
            pending-data tools, because a server built from another
            framework's TOML may have none of them (#932).
        audit_metadata: Output of :func:`audit_report_metadata`, plus an
            optional ``warnings`` list.
        framework_info: Output of :func:`framework_metadata` for the loaded framework.
        audit_filter: Description of the tags or profile that narrowed the
            audit (:func:`describe_audit_filter`); a filtered audit assesses
            no level (#981).
        controls_per_level: Number of controls at each level before the
            filter, so a filtered report can say how many of them ran.

    Returns:
        Markdown-formatted report
    """
    meta = framework_info or framework_metadata(framework_name)
    header_lines = [f"# {report_title}", ""]
    if meta.get("display_name") or meta.get("name"):
        header_lines.append(
            f"**Framework:** {meta.get('display_name') or meta['name']}"
            + (f" v{meta['version']}" if meta.get("version") else "")
        )
    if meta.get("spec_version"):
        header_lines.append(f"**Spec Version:** {meta['spec_version']}")
    mode_lines: list[str] = []
    if run_mode == "deterministic-test":
        mode_lines = [
            f"**Run Mode:** `{run_mode}` (development/test run, not a compliance result)",
            "Checks that need a judgment stay pending. To evaluate a project, use `darnit serve` or `darnit harness`.",
        ]
    counts = (
        summary
        if summary and all(k in summary for k in ("PASS", "FAIL", "WARN", "N/A", "ERROR", "total"))
        else summarize_results(results)
    )
    # No wall-clock time in the report: the same results must render to the
    # same bytes (#436). The JSON and SARIF metadata still carry generated_at.
    lines = [
        *header_lines,
        f"**Repository:** {owner}/{repo}",
        f"**Level Assessed:** {level}",
        *mode_lines,
        *([f"**Filter:** {audit_filter} (a filtered audit assesses no level)"] if audit_filter else []),
        *_format_audit_metadata_markdown(audit_metadata),
        "",
        "## Summary",
        "",
        "| Status | Count | Meaning |",
        "|--------|-------|---------|",
        f"| ✅ Pass | {counts['PASS']} | Control satisfied |",
        f"| ❌ Fail | {counts['FAIL']} | **Control NOT satisfied - action required** |",
        f"| ⚠️ Needs Verification | {counts['WARN']} | **Could not verify automatically - manual review required** |",
        f"| 🤖 Pending | {counts.get('PENDING', 0)} | {_pending_meaning(results)} |",
        f"| ➖ N/A | {counts['N/A']} | Not applicable to this project |",
        f"| 🔴 Error | {counts['ERROR']} | Check could not run |",
        f"| **Total** | {counts['total']} | |",
        "",
        "> **Important:** Items marked ⚠️ Needs Verification are NOT informational warnings.",
        "> They represent controls that could not be automatically verified and **require manual review**",
        "> to determine compliance. Treat these as potential failures until verified.",
        "",
    ]
    if remediation_map:
        lines += [
            "> **🔧 Remediation:** To fix failures, use the MCP tools provided by this server:",
            "> - `remediate_audit_findings()` - Auto-fix multiple issues",
            "> - `enable_branch_protection()` - Configure branch protection",
            "> - `create_security_policy()` - Generate SECURITY.md",
            "> ",
            "> **🔀 Git Workflow:** Use MCP tools for version control:",
            "> - `create_remediation_branch()` → `commit_remediation_changes()` → `create_remediation_pr()`",
            "> ",
            "> **Do NOT run `gh` or `git` commands directly.** Always use the MCP tools for remediation.",
            "",
        ]
    if run_mode != "deterministic-test":
        lines += [
            "## Level Compliance",
            "",
        ]

        for lvl in range(1, level + 1):
            if audit_filter:
                ran = sum(1 for r in results if (r.get("level") or 1) == lvl)
                total = (controls_per_level or {}).get(lvl)
                count = f"{ran} of {total}" if total is not None else str(ran)
                lines.append(f"- **Level {lvl}:** ➖ Not assessed (filtered audit: {count} controls ran)")
            elif compliance.get(lvl, False):
                lines.append(f"- **Level {lvl}:** ✅ Compliant")
            else:
                # Show breakdown of what's blocking compliance
                lvl_results = [r for r in results if r.get("level", 1) == lvl and r.get("status") != "N/A"]
                n_pass = sum(1 for r in lvl_results if r.get("status") == "PASS")
                n_fail = sum(1 for r in lvl_results if r.get("status") == "FAIL")
                n_warn = sum(1 for r in lvl_results if r.get("status") == "WARN")
                n_error = sum(1 for r in lvl_results if r.get("status") == "ERROR")
                n_judgment = sum(1 for r in lvl_results if _pending_kind(r) == "llm_judgment")
                n_candidate = sum(1 for r in lvl_results if _pending_kind(r) == "confirmation")
                n_other = len(lvl_results) - n_pass - n_fail - n_warn - n_error - n_judgment - n_candidate
                n_pending_claims = sum(
                    1
                    for r in results
                    if r.get("level", 1) == lvl and (r.get("assertion") or {}).get("outcome") == "pending"
                )
                parts = []
                if n_fail:
                    parts.append(f"{n_fail} failed")
                if n_warn:
                    parts.append(f"{n_warn} unverified")
                if n_error:
                    parts.append(f"{n_error} could not be measured")
                if n_judgment:
                    parts.append(f"{n_judgment} awaiting a model judgment")
                if n_candidate:
                    parts.append(f"{n_candidate} PASS candidate(s) awaiting confirmation")
                if n_other:
                    parts.append(f"{n_other} other")
                if n_pending_claims:
                    parts.append(f"{n_pending_claims} not-applicable claim(s) pending confirmation")
                detail = ", ".join(parts) if parts else "no controls passed"
                lines.append(f"- **Level {lvl}:** ❌ Not Compliant ({detail})")

    lines.append("")
    lines.append("## Detailed Results")
    lines.append("")

    # Status display configuration with clear action-oriented labels
    status_config = {
        "FAIL": {
            "icon": "❌",
            "label": "FAIL - Action Required",
            "description": "These controls are NOT satisfied and must be addressed:",
        },
        "PENDING": {
            "icon": "🤖",
            "label": "PENDING - Judgment or Confirmation Required",
            "description": "These controls await a model judgment or an operator confirmation; they are not compliant until resolved:",
        },
        "WARN": {
            "icon": "⚠️",
            "label": "NEEDS VERIFICATION - Manual Review Required",
            "description": "These controls could not be automatically verified. They may be failing and require manual inspection:",
        },
        "ERROR": {
            "icon": "🔴",
            "label": "ERROR - Check Failed",
            "description": "These checks encountered errors and need investigation:",
        },
        "PASS": {"icon": "✅", "label": "PASS", "description": "These controls are satisfied:"},
        "N/A": {"icon": "➖", "label": "N/A", "description": "These controls don't apply to this project:"},
    }

    # Group by status
    for status in ["FAIL", "PENDING", "WARN", "ERROR", "PASS", "N/A"]:
        status_results = [r for r in results if r.get("status") == status]
        if status_results:
            config = status_config.get(status, {"icon": "", "label": status, "description": ""})
            lines.append(f"### {config['icon']} {config['label']} ({len(status_results)})")
            lines.append("")
            if config["description"]:
                lines.append(f"*{config['description']}*")
                lines.append("")
            for r in status_results:
                control_id = r.get("id", "")
                details = r.get("details", "No details")

                # Feature 036: annotate environmental failures so an operator
                # can tell "we could not verify" from "we verified and it
                # failed". The two demand different responses -- fix the
                # runner vs fix the repo.
                error_class = r.get("error_class")
                ec_tag = f" `[{error_class}]`" if error_class else ""

                # Task 8.2: Annotate inferred PASSes with source control
                if status == "PASS" and "Inferred from" in details:
                    lines.append(f"- **{control_id}** (L{r.get('level', 1)}): {details} *(inferred)*")
                else:
                    lines.append(f"- **{control_id}**{ec_tag} (L{r.get('level', 1)}): {details}")

                # Show resolving pass transparency (which handler produced this result)
                resolving_handler = r.get("resolving_pass_handler")
                resolving_index = r.get("resolving_pass_index")
                if resolving_handler is not None:
                    lines.append(f"  - *Resolved by:* `{resolving_handler}` (pass #{resolving_index})")

                lines.extend(format_result_contract_markdown(r))

                assertion = r.get("assertion")
                if assertion:
                    lines.extend(_format_assertion_markdown(assertion))

                # Show pass history (tier progression through the cascade)
                pass_history = r.get("pass_history")
                if pass_history and len(pass_history) > 1:
                    history_parts = []
                    for attempt in pass_history:
                        phase = attempt.get("phase", "?")
                        attempt_status = attempt.get("result", {}).get("outcome", "?")
                        history_parts.append(f"{phase}:{attempt_status}")
                    lines.append(f"  - *Pass history:* {' → '.join(history_parts)}")

                # Include help_md for failed controls to explain remediation options
                if status == "FAIL":
                    help_md = _get_control_help(control_id, framework_name)
                    if help_md:
                        # Indent help text and add as a sub-item
                        help_lines = help_md.strip().split("\n")
                        lines.append("")
                        lines.append(f"  > **ℹ️ Note for {control_id}:**")
                        for help_line in help_lines[:10]:  # Limit to first 10 lines
                            lines.append(f"  > {help_line}")
                        if len(help_lines) > 10:
                            lines.append("  > *(truncated)*")
                        lines.append("")

                # Hint when FAIL/WARN controls have when clauses with boolean
                # conditions (e.g. has_releases=true) that might make the
                # control N/A once the user confirms project context.
                if status in ("FAIL", "WARN"):
                    when_clause = r.get("when")
                    if when_clause and isinstance(when_clause, dict):
                        # Only surface boolean-true conditions — these are the
                        # ones where the user answering "no" would flip the
                        # control to N/A.  Keys like platform="github" are
                        # auto-detected and not actionable here.
                        actionable_keys = [k for k, v in when_clause.items() if v is True]
                        if actionable_keys:
                            keys_str = ", ".join(f"`{k}`" for k in actionable_keys)
                            lines.append(
                                f"  - *💡 This control requires {keys_str}. "
                                "It may become N/A after confirming project context.*"
                            )

                # Task 8.1: Show unmet when conditions for N/A controls
                if status == "N/A":
                    sieve_evidence = r.get("evidence") if isinstance(r.get("evidence"), dict) else None
                    when_clause = sieve_evidence.get("when") if sieve_evidence else None
                    if when_clause and isinstance(when_clause, dict):
                        conditions = ", ".join(f"`{k}={v}`" for k, v in when_clause.items())
                        lines.append(f"  - Requires: {conditions}")

            lines.append("")

    # Add remediation section if there are failures. Tools are named only
    # when the implementation's remediation_map gives them (#932).
    fail_results = [r for r in results if r.get("status") == "FAIL"]
    if fail_results and not remediation_map:
        lines.append("---")
        lines.append("")
        lines.append("## 🔧 Recommended Remediation")
        lines.append("")
        lines.append("Each ❌ item above says what was checked and what is missing.")
        lines.append("")
    elif fail_results:
        lines.append("---")
        lines.append("")
        lines.append("## 🔧 Recommended Remediation")
        lines.append("")
        lines.append("**IMPORTANT: Use the MCP tools below to fix issues. Do NOT run shell commands directly.**")
        lines.append("")

        # Determine which remediation categories apply
        control_ids = {r.get("id", "") for r in fail_results}

        # Build remediation suggestions from implementation-provided map
        remediation_suggestions = []
        if remediation_map:
            for group in remediation_map.get("groups", []):
                matched = control_ids & set(group.get("control_ids", set()))
                if matched:
                    remediation_suggestions.append(
                        {
                            "tool": group["tool"],
                            "description": group["description"],
                            "controls": sorted(matched),
                        }
                    )

            # General bulk remediation for multiple issues
            bulk_tool = remediation_map.get("bulk_tool")
            if bulk_tool and len(fail_results) > 2:
                remediation_suggestions.insert(
                    0,
                    {
                        "tool": bulk_tool,
                        "description": remediation_map.get("bulk_description", "Auto-fix multiple issues"),
                        "controls": ["multiple"],
                    },
                )

        # Extract shared values from remediation_map
        bulk_tool_name = (
            remediation_map.get("bulk_tool", "remediate_audit_findings")
            if remediation_map
            else "remediate_audit_findings"
        )
        branch_name = remediation_map.get("branch_name", "fix/compliance") if remediation_map else "fix/compliance"
        framework_name = remediation_map.get("framework_name", "Compliance") if remediation_map else "Compliance"

        if remediation_suggestions:
            lines.append("### Available MCP Tools")
            lines.append("")
            for suggestion in remediation_suggestions:
                lines.append(f"**`{suggestion['tool']}()`** - {suggestion['description']}")
                if suggestion["controls"] != ["multiple"]:
                    lines.append(f"  - Fixes: {', '.join(suggestion['controls'])}")
                lines.append("")

            lines.append("### Example Usage")
            lines.append("")
            lines.append("```python")
            lines.append("# Fix all applicable issues automatically")
            lines.append(f'{bulk_tool_name}(local_path="/path/to/repo", dry_run=False)')
            lines.append("```")
            lines.append("")

        lines.append("### 🔀 Git Workflow for Remediations")
        lines.append("")
        lines.append("Use these MCP tools to manage remediation changes through Git:")
        lines.append("")
        lines.append("| Step | Tool | Description |")
        lines.append("|------|------|-------------|")
        lines.append("| 1 | `create_remediation_branch()` | Create a dedicated branch for fixes |")
        lines.append("| 2 | *remediation tools above* | Apply the fixes |")
        lines.append("| 3 | `commit_remediation_changes()` | Commit with auto-generated message |")
        lines.append("| 4 | `create_remediation_pr()` | Open PR with compliance summary |")
        lines.append("")
        lines.append("**Recommended workflow:**")
        lines.append("```python")
        lines.append("# 1. Create a branch for remediation work")
        lines.append(f'create_remediation_branch(branch_name="{branch_name}", local_path="/path/to/repo")')
        lines.append("")
        lines.append("# 2. Apply remediations (files will be created/modified)")
        lines.append(f'{bulk_tool_name}(local_path="/path/to/repo")')
        lines.append("")
        lines.append("# 3. Commit the changes")
        lines.append(
            f'commit_remediation_changes(message="Add {framework_name} compliance files", local_path="/path/to/repo")'
        )
        lines.append("")
        lines.append("# 4. Open a pull request")
        lines.append(f'create_remediation_pr(title="{framework_name} Compliance", local_path="/path/to/repo")')
        lines.append("```")
        lines.append("")
        lines.append("Use `get_remediation_status()` at any time to check current git state and next steps.")
        lines.append("")

        lines.append("> ⚠️ **Never run `gh api`, `git`, or other shell commands directly for remediation.**")
        lines.append("> Always use the MCP tools provided by this server to ensure proper error handling")
        lines.append("> and consistent implementation.")
        lines.append("")

    # Add "Next Steps" section with ordered agent directives
    next_steps_lines = _get_next_steps_section(
        local_path, counts, target=target, owner=owner, repo=repo, remediation_map=remediation_map
    )
    if next_steps_lines:
        lines.extend(next_steps_lines)

    return "\n".join(lines)


def _format_audit_metadata_markdown(audit_metadata: dict[str, Any] | None) -> list[str]:
    if not audit_metadata:
        return []
    lines: list[str] = []
    operator = audit_metadata.get("operator_config")
    if operator:
        digest = f", sha256 `{operator['digest']}`" if operator.get("digest") else ""
        lines.append(
            f"**Operator Configuration:** `{operator['source']}`{digest} "
            f"(permission check: {operator['permission_check']})"
        )
    trust = audit_metadata.get("trust")
    if trust:
        from darnit.trust.decision import format_trust

        lines.append(f"**Trust:** {format_trust(trust)}")
        for warning in trust.get("warnings", []):
            lines.extend(["", f"> **Warning:** {warning}"])
    for warning in audit_metadata.get("warnings", []):
        lines.extend(["", f"> **Warning:** {warning}"])
    ignored = audit_metadata.get("ignored_repository_settings") or []
    if ignored:
        lines.extend(["", "## Ignored Repository Settings", ""])
        lines.append("*The audited repository cannot configure darnit. These settings were not applied:*")
        lines.append("")
        lines.extend(f"- `{s['file']}`: `{s['key']}` (belongs in {s['new_home']})" for s in ignored)
    unknown = audit_metadata.get("unknown_assertions") or []
    if unknown:
        lines.extend(["", "## Claims About Unknown Controls", ""])
        lines.append("*These not-applicable claims name controls this framework does not define and have no effect:*")
        lines.append("")
        lines.extend(f"- `{a['control_id']}` in `{a['location']}` (asserted by {a['asserted_by']})" for a in unknown)
    return lines


def _pending_kind(result: dict[str, Any]) -> str | None:
    if result.get("status") != "PENDING":
        return None
    return (result.get("pending") or {}).get("kind", "llm_judgment")


def _pending_meaning(results: list[dict[str, Any]]) -> str:
    judgments = sum(1 for r in results if _pending_kind(r) == "llm_judgment")
    candidates = sum(1 for r in results if _pending_kind(r) == "confirmation")
    return (
        f"Awaiting a model judgment ({judgments}) or an operator confirmation of a PASS candidate "
        f"({candidates}); not compliant until resolved"
    )


def format_result_contract_markdown(result: dict[str, Any]) -> list[str]:
    """Lines naming an ERROR's cause, a PENDING result's kind, and a PASS candidate (feature 041)."""
    status = result.get("status")
    if status == "ERROR":
        error = result.get("error") or {}
        error_class = error.get("class") or result.get("error_class") or "evaluation"
        cause = error.get("cause") or ""
        detail = f": {cause}" if cause and cause != result.get("details") else ""
        return [f"  - *Could not measure* (`{error_class}`); this is not a finding about the project{detail}"]
    kind = _pending_kind(result)
    if kind == "llm_judgment":
        return [
            "  - *Awaiting a model judgment*: a positive judgment can at most make this a PASS candidate, "
            "which an operator must confirm"
        ]
    if kind == "confirmation":
        candidate = result.get("candidate") or {}
        cited = len(candidate.get("cited_evidence") or [])
        model = " ".join(str(v) for v in (candidate.get("model"), candidate.get("model_version")) if v) or "unknown"
        return [
            "  - *PASS candidate, not compliant until confirmed*: model judgment by "
            f"`{model}` ({candidate.get('source', 'unknown')}), {cited} cited excerpt(s)",
            "  - *Confirmation*: only on the operator's explicit instruction; lapses if the judged content changes",
        ]
    if status == "FAIL" and result.get("concluded_by") == "llm_judgment":
        return ["  - *Model finding*: a model judged the gathered evidence does not satisfy the control"]
    if status == "PASS" and result.get("concluded_by") == "confirmation":
        confirmation = result.get("confirmation") or {}
        return [
            f"  - *Asserted*: PASS candidate confirmed by {confirmation.get('confirmed_by')} at "
            f"{confirmation.get('confirmed_at')} (expires {confirmation.get('expires_at')})"
        ]
    return []


_ASSERTION_LABELS = {
    "honored": "Asserted not applicable, honored",
    "pending": "Asserted not applicable, pending confirmation; counts as non-compliant",
    "contradicted": "Asserted not applicable, contradicted by evidence; claim ignored",
}


def _format_assertion_markdown(assertion: dict[str, Any]) -> list[str]:
    """Lines describing a control's not-applicable claim and its outcome (feature 040)."""
    outcome = assertion.get("outcome", "pending")
    origin = assertion.get("origin", "explicit_claim")
    source = f" via `{origin}`" if origin != "explicit_claim" else ""
    lines = [
        f"  - *{_ASSERTION_LABELS.get(outcome, outcome)}*: by {assertion.get('asserted_by')} in "
        f"`{assertion.get('location')}`{source} ({assertion.get('reason') or 'no reason given'})"
    ]
    confirmation = assertion.get("confirmation")
    if confirmation:
        lines.append(
            f"  - *Confirmed* by {confirmation['confirmed_by']} at {confirmation['confirmed_at']} "
            f"(expires {confirmation['expires_at']})"
        )
    contradiction = assertion.get("contradiction")
    if contradiction:
        lines.append(
            f"  - *Contradicted*: {contradiction['summary']} "
            f"({contradiction['evidence_source']}, {contradiction['observed_at']})"
        )
    return lines


def _get_next_steps_section(
    local_path: str | None,
    summary: dict[str, int],
    *,
    target: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    remediation_map: dict[str, Any] | None = None,
) -> list[str]:
    """Get the "Next Steps" section with ordered agent directives.

    Produces imperative instructions for LLM agents:
    1. Collect pending context (if any) with ready-to-execute tool calls
    2. Remediate failures (if any)
    3. Review manual controls (if WARN results exist)

    Steps are numbered dynamically — only applicable steps appear.

    Args:
        local_path: Path to the repository
        summary: Status summary dict with FAIL, WARN counts etc.
        target: Repository identity the caller named; without it, answers
            confirmed operator-side for an untrusted repository are not seen
        owner, repo: The audited repository, so detection asks the platform
            about it rather than about whatever the git remote names (#334)
        remediation_map: The implementation's tool names (see
            :func:`format_results_markdown`). A step names a tool only when
            the map gives it (``pending_data_tool``, ``bulk_tool``) (#932).

    Returns:
        List of markdown lines, or empty list when no steps apply
    """
    pending_data_tool = (remediation_map or {}).get("pending_data_tool")
    bulk_tool = (remediation_map or {}).get("bulk_tool")
    # Determine which steps are needed
    has_failures = summary.get("FAIL", 0) > 0
    has_warnings = summary.get("WARN", 0) > 0

    # Check for pending context
    pending_context = []
    if local_path is not None:
        try:
            from darnit.config.context_storage import get_pending_context

            pending_context = get_pending_context(local_path, owner=owner or None, repo=repo or None, target=target)
        except ImportError:
            logger.debug("Context storage not available for next steps section")
        except Exception as e:
            logger.debug(f"Error getting pending context: {e}")

    has_pending_context = len(pending_context) > 0

    # No steps needed
    if not has_pending_context and not has_failures and not has_warnings:
        return []

    lines = [
        "---",
        "",
        "## Next Steps",
        "",
    ]

    step = 1

    # Step: Collect pending context (show count only, direct to the
    # implementation's pending-data tool when it has one)
    if has_pending_context:
        count = len(pending_context)
        lp = local_path or "."
        lines.append(f"**Step {step}: Confirm project context** ({count} items needed)")
        lines.append("")
        if pending_data_tool:
            lines.append(
                f'Call `{pending_data_tool}(local_path="{lp}")` to start. '
                "It will walk you through each question one at a time."
            )
        else:
            lines.append(
                "These project values need a person's confirmation before the controls that use them can be verified."
            )
        lines.append("")
        step += 1

    # Step: Remediate failures
    if has_failures:
        lines.append(f"**Step {step}: Remediate failures** ({summary['FAIL']} controls failed)")
        lines.append("")
        if bulk_tool:
            lines.append("```python")
            lines.append(f'{bulk_tool}(local_path="{local_path}", dry_run=True)')
            lines.append("```")
        else:
            lines.append("Fix each ❌ item above.")
        lines.append("")
        step += 1

    # Step: Manual review
    if has_warnings:
        lines.append(f"**Step {step}: Review manual controls** ({summary['WARN']} controls need verification)")
        lines.append("")
        lines.append("These controls could not be verified automatically. Review the ⚠️ items above")
        lines.append("and confirm whether they pass or fail for your project.")
        lines.append("")

    lines.append("---")
    lines.append("")

    return lines


def _generic_sarif_document(
    results: list[dict[str, Any]],
    framework_name: str | None = None,
    owner: str = "",
    repo: str = "",
    level: int = 3,
    local_path: str = ".",
    summary: dict[str, int] | None = None,
    compliance: dict[int, bool] | None = None,
    framework_info: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build a SARIF 2.1.0 document when the implementation has no custom formatter."""
    from datetime import UTC, datetime

    status_to_level = {
        "FAIL": "error",
        "ERROR": "error",
        "WARN": "warning",
        "PASS": "note",
        "N/A": "none",
    }

    meta = framework_info or framework_metadata(framework_name)
    framework = _load_framework(framework_name)

    control_ids = sorted({r["id"] for r in results if r.get("id")})
    rules = []
    for cid in control_ids:
        ctrl = framework.controls.get(cid) if framework else None
        name = ctrl.name if ctrl and ctrl.name else cid
        desc = ctrl.description if ctrl and ctrl.description else name
        rule: dict[str, Any] = {
            "id": cid,
            "name": name,
            "shortDescription": {"text": desc[:1024]},
            "defaultConfiguration": {"level": "warning"},
        }
        if ctrl and ctrl.docs_url:
            rule["helpUri"] = ctrl.docs_url
        rules.append(rule)

    rule_index_map = {r["id"]: idx for idx, r in enumerate(rules)}
    sarif_results = []
    for r in results:
        status = r.get("status", "ERROR")
        if status in ("PASS", "N/A"):
            continue
        cid = r["id"]
        entry: dict[str, Any] = {
            "ruleId": cid,
            "ruleIndex": rule_index_map.get(cid, 0),
            "level": status_to_level.get(status, "warning"),
            "message": {"text": r.get("details") or f"{cid}: {status}"},
            "properties": {
                "level": r.get("level", 1),
                "status": status,
            },
        }
        evidence = r.get("evidence") or {}
        file_uri = evidence.get("relative_path") or evidence.get("found_file")
        if isinstance(file_uri, str) and file_uri:
            uri_path = Path(file_uri)
            if uri_path.is_absolute():
                try:
                    file_uri = uri_path.resolve().relative_to(Path(local_path).resolve()).as_posix()
                except ValueError:
                    file_uri = None
            else:
                file_uri = uri_path.as_posix()
        else:
            file_uri = None
        if file_uri:
            entry["locations"] = [
                {
                    "physicalLocation": {
                        "artifactLocation": {
                            "uri": file_uri,
                            "uriBaseId": "%SRCROOT%",
                        }
                    }
                }
            ]
        sarif_results.append(entry)

    driver: dict[str, Any] = {
        "name": meta.get("name") or framework_name or "darnit",
        "version": meta.get("version") or "0.1.0",
        "rules": rules,
    }
    if meta.get("spec_version"):
        driver["semanticVersion"] = meta["spec_version"]

    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": driver},
                "results": sarif_results,
                "invocations": [
                    {
                        "executionSuccessful": True,
                        "endTimeUtc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                    }
                ],
                "properties": {
                    "owner": owner,
                    "repo": repo,
                    "level": level,
                    "framework": meta.get("name", ""),
                    "framework_version": meta.get("version", ""),
                    "spec_version": meta.get("spec_version", ""),
                    "generated_at": meta.get("generated_at", ""),
                    "compliance": {f"level{lvl}": compliant for lvl, compliant in (compliance or {}).items()},
                    "summary": summary or {},
                },
            }
        ],
    }


def format_results_sarif(
    owner: str,
    repo: str,
    results: list[dict[str, Any]],
    summary: dict[str, int],
    compliance: dict[int, bool],
    level: int = 3,
    local_path: str = ".",
    default_branch: str = "main",
    framework_name: str | None = None,
    framework_info: dict[str, str] | None = None,
    run_mode: str | None = None,
) -> str:
    """Format audit results as a SARIF 2.1.0 JSON string."""
    import json

    from darnit.core.discovery import get_implementation

    effective_summary = summary or summarize_results(results)
    effective_compliance = {} if run_mode == "deterministic-test" else compliance
    impl = get_implementation(framework_name) if framework_name else None
    if impl is not None and hasattr(impl, "format_sarif"):
        sarif = impl.format_sarif(
            owner=owner,
            repo=repo,
            local_path=local_path,
            level=level,
            default_branch=default_branch,
            results=results,
            summary=effective_summary,
            compliance=effective_compliance,
        )
    else:
        sarif = _generic_sarif_document(
            results=results,
            framework_name=framework_name,
            owner=owner,
            repo=repo,
            level=level,
            local_path=local_path,
            summary=effective_summary,
            compliance=effective_compliance,
            framework_info=framework_info,
        )
    if run_mode:
        for run in sarif.get("runs", []):
            props = run.setdefault("properties", {})
            props.pop("compliance", None)
            props["run_mode"] = run_mode
            props["note"] = "development/test run, not a compliance result"
    return json.dumps(sarif, indent=2)


__all__ = [
    "prepare_audit",
    "run_sieve_audit",
    "run_checks",
    "calculate_compliance",
    "summarize_results",
    "format_results_markdown",
    "format_results_sarif",
    "audit_report_metadata",
    # TOML framework support
    "_register_toml_controls",  # Internal but useful for testing
]
