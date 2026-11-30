"""Darnit CLI - Declarative compliance auditing.

A Terraform-like CLI for running compliance audits against repositories.

IMPORTANT: `darnit audit` and `darnit run` are development/test tools; their output
is not a compliance result. To evaluate a project, use `darnit serve` or `darnit harness`.

Usage:
    darnit serve [OPTIONS]              # Start MCP server (RECOMMENDED)
    darnit audit [OPTIONS] [REPO_PATH]  # Test: run checks without model judgments
    darnit plan [OPTIONS] [REPO_PATH]   # Debug: Show execution plan
    darnit validate [OPTIONS] PATH      # Validate framework config
    darnit init [OPTIONS] [REPO_PATH]   # Explain project claims and operator config
    darnit list [OPTIONS]               # List available frameworks

Examples:
    # Start the MCP server (recommended for production)
    darnit serve
    darnit serve --framework <name>

    # Debug/development commands (no LLM consultation)
    darnit audit /path/to/repo
    darnit plan --tags level=1 /path/to/repo
"""

import argparse
import importlib.metadata
import json
import os
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

from darnit.core.logging import configure_logging, get_logger
from darnit.core.utils import detect_default_branch as _detect_default_branch
from darnit.sieve.models import CheckResult

logger = get_logger("cli")

def _split_control_ids(value: str) -> set[str]:
    """Split a comma-separated ``--include``/``--exclude`` value into control IDs.

    Whitespace around each ID is removed, so ``"A, B"`` selects ``A`` and ``B``
    the same way ``"A,B"`` does (``--tags`` already behaves like this).
    """
    return {part.strip() for part in value.split(",")}


def _resolve_version() -> str:
    """Return the installed `darnit-core` version, or `"dev"` if unresolved.

    The PyPI distribution name is `darnit-core` (the import name and CLI
    command both remain `darnit`). When darnit is run from a source
    checkout without an editable install — or when a stale binary on
    PATH outside the workspace venv is invoked — the distribution
    metadata isn't on the import path. Fall back to `"dev"` so
    `darnit --version` never crashes on what is effectively a "no
    metadata available" condition.
    """
    try:
        return importlib.metadata.version("darnit-core")
    except importlib.metadata.PackageNotFoundError:
        return "dev"


# `darnit audit` and `darnit run` are development/test runs, not compliance results.
DETERMINISTIC_TEST_RUN_MODE = "deterministic-test"
DETERMINISTIC_TEST_LABEL = f"{DETERMINISTIC_TEST_RUN_MODE} (development/test run, not a compliance result)"
SUPPORTED_SURFACES_HINT = (
    "To evaluate a project, use 'darnit serve' (MCP server with agent skills) or 'darnit harness'."
)


# Output Formatters


_PENDING_TAGS = {
    "llm_judgment": "awaiting a model judgment",
    "confirmation": "PASS candidate, not compliant until confirmed",
}


def format_result_text(result: dict) -> str:
    """Format a single result for text output."""
    status = result.get("status", "UNKNOWN")
    control_id = result.get("id", "?")
    details = result.get("details", "")

    # Status indicators
    status_icons = {
        "PASS": "✓",
        "FAIL": "✗",
        "WARN": "⚠",
        "ERROR": "!",
        "N/A": "-",
        "PENDING": "~",
    }
    icon = status_icons.get(status, "?")

    # Feature 036: annotate environmental failures so triage from this
    # output alone is possible -- "[auth]" means fix the token, an
    # unannotated FAIL means fix the repo.
    error_class = result.get("error_class")
    ec_tag = f" [{error_class}]" if error_class else ""
    pending_kind = (result.get("pending") or {}).get("kind")
    pending_tag = f" ({_PENDING_TAGS.get(pending_kind, pending_kind)})" if pending_kind else ""

    return f"  {icon} {control_id}: {status}{pending_tag}{ec_tag} - {details}"


def audited_repository(repo_path: Path, target: str | None) -> dict[str, str]:
    """Which repository an audit's platform checks ask about, and where that came from (#344).

    ``source`` is ``"--repo"`` for the identity the operator named, the git
    remote's name (``"origin"`` or ``"upstream"``) when it came from the
    checkout, or ``"none"`` when no owner is known: the name is then the
    directory's, and steps that need ``$OWNER`` report ERROR ``unavailable``.
    """
    from darnit.core.utils import detect_repo_from_git
    from darnit.trust.decision import owner_repo_from_identity

    if target:
        owner, repo = owner_repo_from_identity(target)
        return {"owner": owner, "repo": repo, "source": "--repo", "path": str(repo_path)}
    info = detect_repo_from_git(str(repo_path))
    if info:
        return {"owner": info["owner"], "repo": info["repo"], "source": info["source"], "path": str(repo_path)}
    return {"owner": "", "repo": repo_path.name, "source": "none", "path": str(repo_path)}


def format_audited_repository(repository: dict[str, str]) -> str:
    """One line naming the audited repository and where its identity came from."""
    source = repository["source"]
    if source == "none":
        return (
            f"Repository: {repository['path']} (no owner known: no git remote names one and --repo "
            "was not given; platform checks that need it cannot run)"
        )
    origin = "--repo" if source == "--repo" else f"git remote '{source}'"
    return f"Repository: {repository['owner']}/{repository['repo']} (from {origin}), checkout {repository['path']}"


def format_results_text(
    results: list[CheckResult],
    framework_name: str,
    show_all: bool = False,
    repository: dict[str, str] | None = None,
) -> str:
    """Format all results for text output."""
    lines = [f"\n=== {framework_name} Audit Results ===\n"]
    if repository:
        lines.append(format_audited_repository(repository) + "\n")
    lines += [
        f"Run mode: {DETERMINISTIC_TEST_LABEL}",
        f"Checks that need a judgment stay pending. {SUPPORTED_SURFACES_HINT}\n",
    ]

    # Group by status
    by_status = {}
    for r in results:
        status = r.get("status", "UNKNOWN")
        by_status.setdefault(status, []).append(r)

    # Summary
    total = len(results)
    passed = len(by_status.get("PASS", []))
    failed = len(by_status.get("FAIL", []))
    warned = len(by_status.get("WARN", []))
    na = len(by_status.get("N/A", []))
    errored = len(by_status.get("ERROR", []))
    pending = len(by_status.get("PENDING", []))

    lines.append(
        f"Total: {total} | Pass: {passed} | Fail: {failed} | Warn: {warned} | "
        f"N/A: {na} | Error: {errored} | Pending: {pending}\n"
    )

    # Show failures first
    if "FAIL" in by_status:
        lines.append("\n--- Failures ---")
        for r in by_status["FAIL"]:
            lines.append(format_result_text(r))

    # Show pending (model judgment or confirmation)
    if "PENDING" in by_status:
        lines.append(f"\n--- Pending ({len(by_status['PENDING'])}) ---")
        for r in by_status["PENDING"]:
            lines.append(format_result_text(r))

    # Show warnings
    if "WARN" in by_status:
        lines.append("\n--- Warnings ---")
        for r in by_status["WARN"]:
            lines.append(format_result_text(r))

    # Show errors
    if "ERROR" in by_status:
        lines.append(f"\n--- Errors ({len(by_status['ERROR'])}) ---")
        for r in by_status["ERROR"]:
            lines.append(format_result_text(r))

    # Show passes
    if "PASS" in by_status:
        lines.append(f"\n--- Passed ({len(by_status['PASS'])}) ---")
        passes = by_status["PASS"] if show_all else by_status["PASS"][:10]
        for r in passes:
            lines.append(format_result_text(r))
        if not show_all and len(by_status["PASS"]) > 10:
            lines.append(
                f"  ... and {len(by_status['PASS']) - 10} more "
                "(use --show-all to list every check)"
            )

    # With --show-all, list every remaining status (e.g. N/A) so the output
    # documents every check for conformance evidence.
    if show_all:
        for status, group in by_status.items():
            if status in ("FAIL", "WARN", "PASS", "ERROR", "PENDING"):
                continue
            lines.append(f"\n--- {status} ({len(group)}) ---")
            for r in group:
                lines.append(format_result_text(r))

    return "\n".join(lines)


def format_results_json(
    results: list[CheckResult], framework_name: str, metadata: dict | None = None
) -> str:
    """Format results as JSON."""
    output = {
        "framework": framework_name,
        **(metadata or {}),
        # Last, so metadata cannot overwrite it.
        "run_mode": DETERMINISTIC_TEST_RUN_MODE,
        "results": results,
        "summary": {
            "total": len(results),
            "pass": len([r for r in results if r.get("status") == "PASS"]),
            "fail": len([r for r in results if r.get("status") == "FAIL"]),
            "warn": len([r for r in results if r.get("status") == "WARN"]),
            "na": len([r for r in results if r.get("status") == "N/A"]),
            "error": len([r for r in results if r.get("status") == "ERROR"]),
            "pending": len([r for r in results if r.get("status") == "PENDING"]),
        },
    }
    return json.dumps(output, indent=2)


def format_audit_metadata_text(metadata: dict) -> str:
    """Format the operator configuration and ignored repository settings for text output."""
    operator = metadata["operator_config"]
    digest = f" (sha256 {operator['digest']})" if operator.get("digest") else ""
    lines = [
        f"Operator configuration: {operator['source']}{digest}, "
        f"permission check: {operator['permission_check']}"
    ]
    trust = metadata.get("trust")
    if trust:
        from darnit.trust.decision import format_trust

        lines.append(f"Trust: {format_trust(trust)}")
        lines.extend(f"  warning: {w}" for w in trust.get("warnings", []))
    lines.extend(f"Warning: {w}" for w in metadata.get("warnings", []))
    ignored = metadata.get("ignored_repository_settings") or []
    if ignored:
        lines.append(f"Ignored repository settings ({len(ignored)}):")
        lines.extend(f"  {s['file']}: {s['key']} (belongs in {s['new_home']})" for s in ignored)
    unknown = metadata.get("unknown_assertions") or []
    if unknown:
        lines.append(f"Claims about unknown controls, ignored ({len(unknown)}):")
        lines.extend(f"  {a['location']}: {a['control_id']}" for a in unknown)
    return "\n".join(lines)


# Commands


def _load_operator_config(args: argparse.Namespace, audit_target: Path | None):
    """Record the launch options and load operator configuration, or log why not."""
    from darnit.config.operator.loader import (
        OperatorConfigError,
        load_operator_config,
        set_launch_options,
    )

    path = getattr(args, "operator_config", None)
    strict = getattr(args, "strict_operator_config", False)
    set_launch_options(path, strict=strict)
    try:
        return load_operator_config(path, audit_target=audit_target, strict=strict)
    except OperatorConfigError as e:
        logger.error(str(e))
        return None


def _operator_target(args: argparse.Namespace, operator) -> tuple[bool, str | None]:
    """Canonical ``--repo`` identity; ``(False, None)`` after logging when it cannot be parsed."""
    from darnit.trust.identity import canonical_identity

    raw = getattr(args, "repo", None)
    if not raw:
        return True, None
    canonical = canonical_identity(raw, operator.trust.case_insensitive_hosts)
    if canonical is None:
        logger.error(f"--repo {raw!r} is not a repository identity; expected HOST/NAMESPACE/NAME")
        return False, None
    return True, canonical


def _framework_profiles(config: Any) -> dict:
    """The audit profiles the loaded framework config defines, by framework name."""
    fw = getattr(config, "_framework_config", None)
    profiles = getattr(fw, "audit_profiles", None)
    return {config.framework_name: dict(profiles)} if profiles else {}


def _resolve_profile_ids(profile_name: str, config: Any, controls: list) -> set[str] | None:
    """Return the control IDs an audit profile selects for the loaded framework.

    Profiles come from the loaded framework config, so `-f community-spec`
    and `-f path/to/framework.toml` work, not only frameworks that ship an
    implementation plugin. Logs the reason and returns None when the profile
    cannot be used: the framework defines no such profile, the name is
    ambiguous, or the profile selects no controls.
    """
    from darnit.config.profile_resolver import (
        ProfileAmbiguousError,
        ProfileNotFoundError,
        resolve_profile,
        resolve_profile_control_ids,
    )

    framework_name = config.framework_name
    try:
        _, profile_config = resolve_profile(profile_name, _framework_profiles(config))
    except (ProfileNotFoundError, ProfileAmbiguousError) as e:
        logger.error(f"Cannot use profile '{profile_name}': {e}")
        return None

    profile_ids = set(resolve_profile_control_ids(profile_config, controls))
    if not profile_ids:
        logger.error(f"Profile '{profile_name}' selects no controls in {framework_name}")
        return None
    return profile_ids


def _describe_filters(args: argparse.Namespace) -> str:
    """List the --include, --exclude and --tags values the user passed."""
    flags = (("--include", args.include), ("--exclude", args.exclude), ("--tags", ",".join(args.tags)))
    return ", ".join(f"{flag} {value}" for flag, value in flags if value)


def _resolve_repo_path(raw: str) -> Path | None:
    """Resolve the repository path argument, or log why it cannot be used and return None."""
    repo_path = Path(raw).resolve()
    if not repo_path.exists():
        logger.error(f"Repository path not found: {repo_path}")
        return None
    if not repo_path.is_dir():
        logger.error(f"Repository path is not a directory: {repo_path}")
        return None
    from darnit.core.executables import distrust_repository

    distrust_repository(repo_path)
    return repo_path


def cmd_audit(args: argparse.Namespace) -> int:
    """Run controls against a repository as a development/test run.

    Model judgments are not resolved; the output is not a compliance result.
    """
    from darnit.config import (
        load_controls_from_effective,
        load_effective_config,
        load_effective_config_auto,
        load_effective_config_by_name,
        refuse_framework_inside_checkout,
    )
    from darnit.config.merger import is_framework_path_like
    from darnit.core.composition import CompositionError
    from darnit.core.errors import AuthorityViolation
    from darnit.filtering import filter_controls, parse_tags_arg

    logger.warning(
        "darnit audit is a development/test run without model judgments; "
        f"its output is not a compliance result. {SUPPORTED_SURFACES_HINT}"
    )

    repo_path = _resolve_repo_path(args.repo_path)
    if repo_path is None:
        return 1

    operator_config = _load_operator_config(args, repo_path)
    if operator_config is None:
        return 1
    operator = operator_config.config
    ok, target = _operator_target(args, operator)
    if not ok:
        return 1

    # Load configuration
    try:
        if args.framework:
            framework_path = Path(args.framework)
            if framework_path.exists():
                refuse_framework_inside_checkout(framework_path, repo_path)
                config = load_effective_config(framework_path, operator=operator)
            elif is_framework_path_like(args.framework):
                logger.error(f"Framework file not found: {framework_path}")
                return 1
            else:
                # Try as framework name
                config = load_effective_config_by_name(args.framework, operator=operator)
        else:
            config = load_effective_config_auto(operator=operator)
    except (ValueError, CompositionError) as e:
        logger.error(f"Failed to load framework: {e}")
        return 1
    except FileNotFoundError as e:
        logger.error(f"Framework not found: {e}")
        return 1

    # Load controls
    try:
        controls = load_controls_from_effective(config)
    except AuthorityViolation as e:
        logger.error(f"Failed to load framework: {e}")
        return 1
    if not controls:
        logger.warning("No controls loaded from configuration")
        return 0

    # Build filters from --tags
    try:
        filters = parse_tags_arg(args.tags) if args.tags else []
    except ValueError as e:
        logger.error(str(e))
        return 1

    # Parse include/exclude lists
    include_ids = _split_control_ids(args.include) if args.include else None
    exclude_ids = _split_control_ids(args.exclude) if args.exclude else set()

    loaded_count = len(controls)

    # --profile narrows the run to the controls the named audit profile selects
    if getattr(args, "profile", None):
        profile_ids = _resolve_profile_ids(args.profile, config, controls)
        if profile_ids is None:
            return 1
        include_ids = profile_ids if include_ids is None else include_ids & profile_ids
        if not include_ids:
            logger.error(f"Profile '{args.profile}' and --include have no controls in common")
            return 1

    # Apply filters
    controls = filter_controls(controls, filters, include_ids, exclude_ids)
    if not controls:
        if getattr(args, "profile", None):
            logger.error(f"Profile '{args.profile}' and the other filters leave no controls to audit")
        else:
            logger.error(f"No controls match the filters ({_describe_filters(args)})")
        return 1

    logger.info(f"Auditing {repo_path} with {len(controls)} controls")

    # Detect owner/repo from git if available, and say which (#344): on a
    # fork checkout the platform checks must visibly name the repository.
    repository = audited_repository(repo_path, target)
    owner, repo = repository["owner"], repository["repo"]
    logger.info(format_audited_repository(repository))
    default_branch = _detect_default_branch(repo_path)

    # Delegate to canonical audit pipeline
    from darnit.tools.audit import run_sieve_audit

    results, summary = run_sieve_audit(
        owner=owner,
        repo=repo,
        local_path=str(repo_path),
        default_branch=default_branch,
        level=3,
        controls=controls,
        # Issue #542: the CLI narrows `controls` itself, so it says whether
        # it did. Comparing the counts covers every filter, present and
        # future, without listing the flags. A filtered audit is not cached.
        cache_filtered=len(controls) < loaded_count,
        stop_on_llm=True,
        # Issue #427: the framework name has to reach the audit driver, not
        # just the control loader above. Without it the driver cannot
        # register the framework's plugin sieve handlers, and every control
        # referencing one falls through to `manual` with a WARN that reads
        # like "could not verify" rather than "handler never loaded".
        # openssf-baseline masked this because its controls use only
        # built-in handlers.
        framework_name=config.framework_name,
        operator_config=operator_config,
        target=target,
    )

    from darnit.tools.audit import audit_report_metadata, framework_metadata

    framework_info = framework_metadata(
        config.framework_name,
        source=config._framework_config.metadata if config._framework_config else None,
    )
    metadata = {
        "repository": repository,
        **audit_report_metadata(operator_config, str(repo_path), target, config.framework_name),
    }

    # Output results
    audit_level = max((c.level for c in controls if c.level in (1, 2, 3)), default=3)
    if args.output == "json":
        sys.stdout.write(format_results_json(results, config.framework_name, metadata) + "\n")
    elif args.output == "markdown":
        from darnit.tools.audit import format_results_markdown

        display_name = framework_info["display_name"]
        report_title = f"{display_name} Audit Report" if display_name else "Compliance Audit Report"
        sys.stdout.write(
            format_results_markdown(
                owner=owner or "",
                repo=repo or "",
                results=results,
                summary=summary,
                compliance={},
                level=audit_level,
                local_path=str(repo_path),
                report_title=report_title,
                framework_name=config.framework_name,
                audit_metadata=metadata,
                target=target,
                framework_info=framework_info,
                run_mode=DETERMINISTIC_TEST_RUN_MODE,
            )
            + "\n"
        )
    elif args.output == "sarif":
        from darnit.tools.audit import format_results_sarif

        sys.stdout.write(
            format_results_sarif(
                owner=owner or "",
                repo=repo or "",
                results=results,
                summary=summary,
                compliance={},
                level=audit_level,
                local_path=str(repo_path),
                default_branch=default_branch,
                framework_name=config.framework_name,
                framework_info=framework_info,
                run_mode=DETERMINISTIC_TEST_RUN_MODE,
            )
            + "\n"
        )
    else:
        # When stdout isn't an interactive console (piped, redirected to a
        # file, or captured by a wrapper), Windows doesn't apply PEP 528's
        # UTF-8 guarantee and Python falls back to the locale encoding
        # (e.g. cp1252), which can't encode the status icons format_result_text
        # uses. Replace what it can't encode instead of crashing the command.
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="replace")
        sys.stdout.write(
            format_results_text(results, config.framework_name, show_all=args.show_all, repository=repository) + "\n"
        )
        sys.stdout.write(format_audit_metadata_text(metadata) + "\n")

    # Return non-zero if any failures
    failures = [r for r in results if r.get("status") == "FAIL"]
    return 1 if failures and not args.no_fail else 0


def cmd_plan(args: argparse.Namespace) -> int:
    """Show what would be checked (dry-run).

    NOTE: This is a debug/development command. For production use,
    run 'darnit serve' and connect via MCP.
    """
    from darnit.config import (
        load_controls_from_effective,
        load_effective_config,
        load_effective_config_auto,
        load_effective_config_by_name,
        refuse_framework_inside_checkout,
    )
    from darnit.config.merger import is_framework_path_like
    from darnit.core.composition import CompositionError
    from darnit.core.errors import AuthorityViolation
    from darnit.filtering import matches_filters, parse_tags_arg

    repo_path = _resolve_repo_path(args.repo_path)
    if repo_path is None:
        return 1

    # Load configuration
    try:
        if args.framework:
            framework_path = Path(args.framework)
            if framework_path.exists():
                refuse_framework_inside_checkout(framework_path, repo_path)
                config = load_effective_config(framework_path)
            elif is_framework_path_like(args.framework):
                logger.error(f"Framework file not found: {framework_path}")
                return 1
            else:
                config = load_effective_config_by_name(args.framework)
        else:
            config = load_effective_config_auto()
    except (ValueError, FileNotFoundError, CompositionError) as e:
        logger.error(f"Failed to load framework: {e}")
        return 1

    # Build filters from --tags
    try:
        filters = parse_tags_arg(args.tags) if args.tags else []
    except ValueError as e:
        logger.error(str(e))
        return 1

    # Parse include/exclude lists
    include_ids = _split_control_ids(args.include) if args.include else None
    exclude_ids = _split_control_ids(args.exclude) if args.exclude else set()

    # --profile narrows the plan to the controls the named audit profile selects.
    profile = getattr(args, "profile", None)
    if profile:
        try:
            controls = load_controls_from_effective(config)
        except AuthorityViolation as e:
            logger.error(f"Failed to load framework: {e}")
            return 1
        profile_ids = _resolve_profile_ids(profile, config, controls)
        if profile_ids is None:
            return 1
        include_ids = profile_ids if include_ids is None else include_ids & profile_ids
        if not include_ids:
            logger.error(f"Profile '{profile}' and --include have no controls in common")
            return 1

    logger.info(f"=== Execution Plan: {config.framework_name} ===")
    logger.info(f"Framework: {config.framework_name} v{config.framework_version}")
    if config.spec_version:
        logger.info(f"Spec: {config.spec_version}")
    logger.info(f"Repository: {repo_path}")
    if profile:
        logger.info(f"Profile: {profile}")
    if filters:
        logger.info(f"Filters: {', '.join(f'{f.field}{f.operator}{f.value}' for f in filters)}")
    if args.include:
        logger.info(f"Include: {', '.join(sorted(_split_control_ids(args.include)))}")
    if exclude_ids:
        logger.info(f"Exclude: {', '.join(sorted(exclude_ids))}")

    # Group controls by level
    by_level = {}
    for cid, ctrl in config.controls.items():
        level = ctrl.level
        by_level.setdefault(level, []).append((cid, ctrl))

    total_shown = 0
    total_filtered = 0

    for level in sorted(by_level.keys(), key=lambda k: (k is None, k if k is not None else 0)):
        controls = by_level[level]
        shown_controls = []

        for cid, ctrl in sorted(controls, key=lambda x: x[0]):
            # Apply include/exclude lists
            if include_ids and cid not in include_ids:
                total_filtered += 1
                continue
            if cid in exclude_ids:
                total_filtered += 1
                continue
            # Apply filters
            if not matches_filters(ctrl, filters):
                total_filtered += 1
                continue
            shown_controls.append((cid, ctrl))

        if not shown_controls:
            continue

        level_str = f"Level {level}" if level is not None else "No level"
        logger.info(f"{level_str} ({len(shown_controls)} controls):")
        for cid, ctrl in shown_controls:
            logger.info(f"  • {cid}: {ctrl.name}")
        total_shown += len(shown_controls)

    if total_filtered > 0:
        logger.info(f"({total_filtered} controls filtered out)")

    if total_shown == 0 and total_filtered > 0:
        if profile:
            logger.error(f"Profile '{profile}' and the other filters leave no controls to plan")
        else:
            logger.error(f"No controls match the filters ({_describe_filters(args)})")
        return 1

    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    """Validate a framework configuration file."""
    from darnit.config import load_framework_config, validate_framework_config
    from darnit.config.control_loader import load_controls_from_framework

    framework_path = Path(args.framework_path)
    if not framework_path.exists():
        logger.error(f"Framework file not found: {framework_path}")
        return 1

    try:
        config = load_framework_config(framework_path)
    except Exception as e:
        logger.error(f"Failed to parse framework: {e}")
        return 1

    errors = validate_framework_config(config)

    # The step rules are only checked when controls load.
    try:
        loaded = {control.control_id for control in load_controls_from_framework(config)}
    except Exception as e:
        errors.append(str(e))
    else:
        errors.extend(
            f"Control '{cid}' could not be loaded (see the warning above)"
            for cid in config.controls
            if cid not in loaded
        )

    if errors:
        logger.error(f"Validation failed with {len(errors)} error(s):")
        for error in errors:
            logger.error(f"  • {error}")
        return 1
    else:
        logger.info(f"Framework '{config.metadata.name}' is valid")
        logger.info(f"  Controls: {len(config.controls)}")

        # Show level breakdown
        by_level: dict[int | None, int] = {}
        for _cid, ctrl in config.controls.items():
            by_level.setdefault(ctrl.level, 0)
            by_level[ctrl.level] += 1

        parts = []
        for k, v in sorted(
            by_level.items(),
            key=lambda item: (item[0] is None, item[0] if item[0] is not None else 0),
        ):
            if k is not None:
                parts.append(f"L{k}={v}")
            else:
                parts.append(f"none={v}")

        logger.info(f"  By level: {', '.join(parts)}")
        return 0


def cmd_init(args: argparse.Namespace) -> int:
    """Explain where project claims and operator configuration live; writes nothing."""
    from darnit.config.operator.loader import default_config_path

    repo_path = _resolve_repo_path(args.repo_path)
    if repo_path is None:
        return 1
    if args.framework:
        framework = args.framework
    else:
        from darnit.core.discovery import discover_implementations

        impls = discover_implementations()
        framework = next(iter(impls)) if len(impls) == 1 else "openssf-baseline"

    lines = [
        "darnit does not create configuration files in the repository; nothing was written.",
        "",
        f"Project claims live in {repo_path / '.project' / 'darnit.yaml'} and are committed with the project.",
        "Record a control that does not apply like this:",
        "",
        "  controls:",
        "    OSPS-BR-02.01:",
        "      status: n/a",
        '      reason: "Pre-1.0 project with no releases yet"',
        "",
        "A claim counts only when the operator trusts the repository and no evidence contradicts it;",
        "otherwise it is reported as pending and the control counts as non-compliant.",
        "",
        f"Operator configuration (tool settings; never read from a repository): {default_config_path()}",
        "  darnit config show                           shows the file in use and its settings",
        "  darnit config trust add HOST/NAMESPACE/NAME  trusts a repository's claims",
        "Name the audited repository with --repo HOST/NAMESPACE/NAME; a checkout's own remotes are never trusted.",
        "",
        f"Select the framework per run with --framework {framework}.",
    ]
    if (repo_path / ".baseline.toml").exists():
        lines.extend(["", "This repository has a .baseline.toml, which darnit no longer reads; run `darnit config migrate` to move it."])
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    """List available frameworks, and step type registrations that were refused (feature 044)."""
    from darnit.config import list_available_frameworks, load_framework_by_name
    from darnit.core.discovery import register_implementation_handlers
    from darnit.sieve.handler_registry import get_sieve_handler_registry

    frameworks = list_available_frameworks()

    if not frameworks:
        logger.info("No frameworks found. Install a framework package like darnit-baseline.")
    else:
        logger.info("Available Frameworks:")
    for name in frameworks:
        register_implementation_handlers(name)
        try:
            config = load_framework_by_name(name)
            logger.info(f"  • {name}")
            logger.info(f"    Display: {config.metadata.display_name}")
            logger.info(f"    Version: {config.metadata.version}")
            if config.metadata.spec_version:
                logger.info(f"    Spec: {config.metadata.spec_version}")
            logger.info(f"    Controls: {len(config.controls)}")
        except Exception as e:
            logger.info(f"  • {name} (error loading: {e})")

    refused = get_sieve_handler_registry().refused_registrations
    if refused:
        logger.info("Refused step type registrations:")
        for refusal in refused:
            logger.info(f"  • {refusal.message()}")

    return 0

def cmd_profiles(args: argparse.Namespace) -> int:
    """List available audit profiles defined by loaded implementations."""
    from darnit.core.discovery import discover_implementations

    impls = discover_implementations()
    if not impls:
        logger.info("No implementations found.")
        return 0

    filter_impl = getattr(args, "impl", None)
    found_any = False

    from darnit.config import load_effective_config_by_name

    for name in impls:
        if filter_impl and name != filter_impl:
            continue
        # Read the profiles from the framework config, as `audit --profile`
        # does, so the two commands agree on what exists.
        try:
            profiles = _framework_profiles(load_effective_config_by_name(name)).get(name)
        except (ValueError, OSError) as exc:  # unknown name, invalid TOML or unreadable file: skip, do not hide the others
            logger.debug(f"Could not load {name}: {exc}")
            continue
        if not profiles:
            continue
        found_any = True
        logger.info(f"{name}:")
        for profile_name, profile in profiles.items():
            ctrl_count = len(profile.controls) if profile.controls else "tag-based"
            logger.info(f"  {profile_name:<25} {profile.description} ({ctrl_count} controls)")

    if not found_any:
        logger.info("No audit profiles defined by any implementation.")

    return 0

def _find_skills_dir() -> Path | None:
    """Find the skills directory from the darnit package."""
    skills_dir = Path(__file__).parent / "skills"
    if skills_dir.is_dir():
        has_skills = any(
            (d / "SKILL.md").exists() for d in skills_dir.iterdir() if d.is_dir()
        )
        if has_skills:
            return skills_dir
    return None


def _install_skills(target_dir: Path, force: bool = False) -> int:
    """Copy skill directories to a target location."""
    import shutil

    source = _find_skills_dir()
    if source is None:
        logger.warning("No skills found in darnit-baseline package. Skipping skill installation.")
        return 0

    skill_dirs = [d for d in source.iterdir() if d.is_dir() and (d / "SKILL.md").exists()]
    if not skill_dirs:
        logger.warning("No valid skill directories found.")
        return 0

    target_dir.mkdir(parents=True, exist_ok=True)
    installed = 0

    for skill_dir in skill_dirs:
        dest = target_dir / skill_dir.name
        if dest.exists() and not force:
            logger.info(f"  Skill '{skill_dir.name}' already exists at {dest}, skipping (use --force to overwrite)")
            continue
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(skill_dir, dest)
        installed += 1
        logger.info(f"  ✓ Installed skill '{skill_dir.name}' → {dest}")

    return installed


def _local_darnit_executable() -> Path | None:
    """Return the darnit console script of the running installation, if any.

    Looks next to the running interpreter first, so the answer is the same
    whether darnit was started from a virtual environment, through a symlink,
    or by ``uv run``. Falls back to ``darnit`` on PATH (never the current directory).
    """
    from darnit.core.executables import find_executable

    name = "darnit.exe" if sys.platform == "win32" else "darnit"
    candidate = Path(sys.executable).parent / name
    if candidate.is_file():
        return candidate
    found = find_executable("darnit")
    return Path(found) if found else None


_TOML_SECTION_RE = re.compile(
    r'^\s*\[\[?\s*(?P<name>(?:[A-Za-z0-9_-]+|"[^"]*"|\'[^\']*\')'
    r'(?:\s*\.\s*(?:[A-Za-z0-9_-]+|"[^"]*"|\'[^\']*\'))*)\s*\]\]?\s*(?:#.*)?$'
)
_TOML_KEY_PART_RE = re.compile(r'"[^"]*"|\'[^\']*\'|[A-Za-z0-9_-]+')


def _codex_home() -> Path:
    codex_home = os.environ.get("CODEX_HOME", "").strip()
    return Path(codex_home) if codex_home else Path.home() / ".codex"


def _toml_str(value: str) -> str:
    # json.dumps(..., ensure_ascii=True) emits UTF-16 surrogates for non-BMP characters, which TOML rejects.
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _render_codex_darnit_section(darnit_entry: dict[str, Any]) -> str:
    args_toml = ", ".join(_toml_str(arg) for arg in darnit_entry["args"])
    return f"[mcp_servers.darnit]\ncommand = {_toml_str(darnit_entry['command'])}\nargs = [{args_toml}]\n"


def _replace_codex_darnit_section(text: str, data: dict[str, Any], darnit_entry: dict[str, Any]) -> str:
    existing_mcp = data.get("mcp_servers", {})
    if not isinstance(existing_mcp, dict):
        raise ValueError("'mcp_servers' in settings file is not a TOML table")

    rendered = _render_codex_darnit_section(darnit_entry)
    if not text:
        new_text = rendered
    else:
        blocks: list[tuple[bool, list[str]]] = []
        current_is_darnit = False
        current_lines: list[str] = []
        for line in text.splitlines(keepends=True):
            match = _TOML_SECTION_RE.match(line)
            if match is not None:
                if current_lines:
                    blocks.append((current_is_darnit, current_lines))
                parts = [p.strip("\"'") for p in _TOML_KEY_PART_RE.findall(match.group("name"))]
                current_is_darnit = parts[:2] == ["mcp_servers", "darnit"]
                current_lines = [line]
            else:
                current_lines.append(line)
        if current_lines:
            blocks.append((current_is_darnit, current_lines))

        if not any(is_darnit for is_darnit, _ in blocks):
            if "darnit" in existing_mcp:
                raise ValueError("mcp_servers.darnit is not a [mcp_servers.darnit] table; edit it by hand")
            sep = "" if text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
            new_text = f"{text}{sep}{rendered}"
        else:
            out: list[str] = []
            replaced = False
            has_later_non_darnit = [
                any(not later_darnit for later_darnit, _ in blocks[idx + 1 :]) for idx in range(len(blocks))
            ]
            for idx, (is_darnit, block_lines) in enumerate(blocks):
                if not is_darnit:
                    out.extend(block_lines)
                elif not replaced:
                    out.append(rendered + ("\n" if has_later_non_darnit[idx] else ""))
                    replaced = True
            new_text = "".join(out)

    new_data = tomllib.loads(new_text)
    expected = {**data, "mcp_servers": {**existing_mcp, "darnit": darnit_entry}}
    if new_data != expected:
        raise ValueError("editing mcp_servers.darnit would alter other settings; edit it by hand")
    return new_text


def _install_codex_mcp_config(settings_path: Path, darnit_entry: dict[str, Any], force: bool) -> bool:
    import shutil

    text = ""
    data: dict[str, Any] = {}
    if settings_path.exists():
        text = settings_path.read_text(encoding="utf-8")
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            logger.error(f"Invalid TOML in settings file: {settings_path}: {e}")
            return False

    existing_mcp = data.get("mcp_servers", {})
    if not isinstance(existing_mcp, dict):
        logger.error(f"Failed to update settings file {settings_path}: 'mcp_servers' is not a table")
        return False

    if "darnit" in existing_mcp and not force:
        response = input(f"'darnit' entry already exists in {settings_path}. Overwrite? [y/N]: ").strip().lower()
        if response not in {"y", "yes"}:
            logger.info("Install cancelled.")
            return False

    try:
        new_text = _replace_codex_darnit_section(text, data, darnit_entry)
    except ValueError as e:
        logger.error(f"Failed to update settings file {settings_path}: {e}")
        return False

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    if settings_path.exists():
        shutil.copy2(settings_path, settings_path.with_suffix(settings_path.suffix + ".bak"))

    try:
        settings_path.write_text(new_text, encoding="utf-8")
    except OSError as e:
        logger.error(f"Failed to write settings file: {e}")
        return False

    return True


def _opencode_config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return (Path(xdg) if xdg else Path.home() / ".config") / "opencode"


def _opencode_settings_path(config_dir: Path) -> Path:
    json_path = config_dir / "opencode.json"
    jsonc_path = config_dir / "opencode.jsonc"
    if not json_path.exists() and jsonc_path.exists():
        return jsonc_path
    return json_path


_JSONC_COMMENT_RE = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*[\s\S]*?\*/')
_JSONC_TRAILING_COMMA_RE = re.compile(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])')


def _loads_jsonc(text: str) -> Any:
    without_comments = _JSONC_COMMENT_RE.sub(lambda m: m.group(0) if m.group(0).startswith('"') else "", text)
    normalized = _JSONC_TRAILING_COMMA_RE.sub(
        lambda m: m.group(0) if m.group(0).startswith('"') else "", without_comments
    )
    return json.loads(normalized)


_JSONC_COMMENT_RE = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*[\s\S]*?\*/')
_JSONC_TRAILING_COMMA_RE = re.compile(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])')


def _loads_jsonc(text: str) -> Any:
    without_comments = _JSONC_COMMENT_RE.sub(lambda m: m.group(0) if m.group(0).startswith('"') else "", text)
    normalized = _JSONC_TRAILING_COMMA_RE.sub(lambda m: m.group(0) if m.group(0).startswith('"') else "", without_comments)
    return json.loads(normalized)


def _install_opencode_mcp_config(settings_path: Path, darnit_entry: dict[str, Any], force: bool) -> bool:
    import shutil

    config: dict[str, Any] = {}
    if settings_path.exists():
        raw = settings_path.read_text(encoding="utf-8")
        try:
            loaded = _loads_jsonc(raw) if settings_path.suffix == ".jsonc" else json.loads(raw)
        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON in settings file: {settings_path}: {e}")
            return False
        if not isinstance(loaded, dict):
            logger.error(f"Failed to update settings file {settings_path}: root value is not a JSON object")
            return False
        config = loaded

    mcp = config.get("mcp", {})
    if not isinstance(mcp, dict):
        logger.error(f"Failed to update settings file {settings_path}: 'mcp' is not an object")
        return False
    servers = mcp.get("servers", {})
    if not isinstance(servers, dict):
        logger.error(f"Failed to update settings file {settings_path}: 'mcp.servers' is not an object")
        return False

    if ("darnit" in servers or "darnit" in mcp) and not force:
        response = input(f"'darnit' entry already exists in {settings_path}. Overwrite? [y/N]: ").strip().lower()
        if response not in {"y", "yes"}:
            logger.info("Install cancelled.")
            return False

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    if settings_path.exists():
        shutil.copy2(settings_path, settings_path.with_suffix(settings_path.suffix + ".bak"))

    mcp_section = config.setdefault("mcp", {})
    mcp_section.pop("darnit", None)
    mcp_section.setdefault("servers", {})["darnit"] = {
        "type": "local",
        "command": [darnit_entry["command"], *darnit_entry["args"]],
    }

    try:
        settings_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    except Exception as e:
        logger.error(f"Failed to write settings file: {e}")
        return False

    return True


def cmd_install(args: argparse.Namespace) -> int:
    """Install darnit MCP server config and skills into a supported client."""
    import shutil

    if args.client == "claude":
        logger.warning(
            "`--client claude` is deprecated; use `--client claude-code` for Claude Code "
            "or `--client claude-desktop` for Claude Desktop."
        )
    if args.project and args.client not in ("claude", "claude-code"):
        logger.warning(
            "`--project` only applies to Claude Code (writes .mcp.json). "
            f"Ignoring --project for --client {args.client}."
        )

    # Resolve the command first, so a failed lookup writes nothing: no
    # client directory, no backup of an existing settings file.
    if getattr(args, "from_source", False):
        darnit_exe = _local_darnit_executable()
        if darnit_exe is None:
            logger.error("--from-source: the darnit executable of this installation was not found.")
            return 1
        # Name the framework. Both entries do: `darnit serve` without
        # --framework took the first installed framework by name until #577,
        # and the uvx entry runs whatever darnit-mcp release is on PyPI.
        darnit_entry = {
            "command": str(darnit_exe),
            "args": ["serve", "--framework", "openssf-baseline"],
        }
    else:
        darnit_entry = {
            "command": "uvx",
            "args": ["--from", "darnit-mcp", "darnit", "serve", "--framework", "openssf-baseline"],
        }
    logger.info("Registering MCP server command: %s %s", darnit_entry["command"], " ".join(darnit_entry["args"]))

    if args.client == "codex":
        settings_path = _codex_home() / "config.toml"
        if not _install_codex_mcp_config(settings_path, darnit_entry, force=args.force):
            return 1
    elif args.client == "opencode":
        settings_path = _opencode_settings_path(_opencode_config_dir())
        if not _install_opencode_mcp_config(settings_path, darnit_entry, force=args.force):
            return 1
    else:
        if args.client in ("claude", "claude-code"):
            if args.project:
                settings_path = Path.cwd() / ".mcp.json"
                logger.warning(
                    "Writing a project-scoped MCP registration to %s. Anyone who can change this "
                    "repository can change how darnit is launched for it, including which operator "
                    "configuration it reads. Registering at user scope (the default, without --project) "
                    "is recommended.",
                    settings_path,
                )
            else:
                settings_path = Path.home() / ".claude.json"
        elif args.client == "claude-desktop":
            if sys.platform == "darwin":
                base = Path.home() / "Library" / "Application Support" / "Claude"
            elif sys.platform == "win32":
                base = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))) / "Claude"
            else:
                base = Path.home() / ".config" / "Claude"
            settings_path = base / "claude_desktop_config.json"
        else:  # cursor
            settings_path = Path.home() / ".cursor" / "mcp.json"

        config: dict[str, Any] = {}
        if settings_path.exists():
            try:
                config = json.loads(settings_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                logger.error(f"Invalid JSON in settings file: {settings_path}: {e}")
                return 1
            if not isinstance(config, dict):
                logger.error(f"Invalid settings file: {settings_path}: expected a JSON object.")
                return 1

        mcp_servers = config.get("mcpServers", {})
        if not isinstance(mcp_servers, dict):
            logger.error(f"Invalid settings file: {settings_path}: mcpServers must be a JSON object.")
            return 1
        config["mcpServers"] = mcp_servers

        if "darnit" in mcp_servers and not args.force:
            response = input(f"'darnit' entry already exists in {settings_path}. Overwrite? [y/N]: ").strip().lower()
            if response not in {"y", "yes"}:
                logger.info("Install cancelled.")
                return 1

        mcp_servers["darnit"] = darnit_entry

        try:
            payload = json.dumps(config, indent=2) + "\n"
        except (TypeError, ValueError) as e:
            logger.error(f"Failed to serialize settings file: {e}")
            return 1

        settings_path.parent.mkdir(parents=True, exist_ok=True)
        if settings_path.exists():
            backup_path = settings_path.with_suffix(settings_path.suffix + ".bak")
            shutil.copy2(settings_path, backup_path)

        try:
            settings_path.write_text(payload, encoding="utf-8")
        except OSError as e:
            logger.error(f"Failed to write settings file: {e}")
            return 1

    logger.info(f"✓ Installed darnit MCP server config in {settings_path}")

    # Install skills
    skills_target: Path | None = None
    if args.client in ("claude", "claude-code"):
        skills_target = (Path.cwd() if args.project else Path.home()) / ".claude" / "skills"
    elif args.client == "codex":
        skills_target = _codex_home() / "skills"
    elif args.client == "cursor":
        skills_target = Path.home() / ".cursor" / "skills"
    elif args.client == "opencode":
        skills_target = _opencode_config_dir() / "skills"

    if skills_target is not None:
        if args.mcp_only:
            logger.info("  Skipping skill installation (--mcp-only)")
        else:
            scope = "project" if args.project and args.client in ("claude", "claude-code") else "global"
            logger.info(f"Installing skills ({scope}) → {skills_target}")
            count = _install_skills(skills_target, force=args.force)
            if count > 0:
                logger.info(f"✓ Installed {count} skill(s)")
            elif count == 0:
                logger.info("  No new skills to install")
            logger.info("Skills available: /darnit-audit, /darnit-data, /darnit-comply, /darnit-remediate")

    logger.info("Next step: restart your AI client and use the configured MCP server.")
    return 0


# Safety ceiling on audit<->collect_context rounds. Each iteration resolves ALL
# pending questions in one batch (the answers comprehension in cmd_run), so this
# bounds re-audit rounds, not the number of controls.
MAX_AGENT_ITERATIONS = 10


_PAST = {"create": "created", "modify": "modified"}


def _reason(change: dict) -> str:
    """Why a file was not written, in words, as every report says it (``created by OSPS-DO-03.01``; #755)."""
    from darnit.remediation.plan import not_written_because

    return not_written_because(change.get("reason"), change.get("created_by"))


def _ascii(text: str) -> str:
    return text.encode("ascii", "backslashreplace").decode("ascii")


def _remediation_lines(results: list[dict], applied: bool) -> list[str]:
    """Per-control lines for the remediation step of ``darnit run`` (FR-027)."""
    lines: list[str] = []
    for result in results:
        lines.append(f"  {result['control_id']}")
        body: list[str] = []
        if result.get("status") == "skipped":
            body.append(f"skipped: {result.get('reason', '')}")
        elif not applied:
            if "template_error" in result.get("details", {}):
                body.append(f"error: {result.get('message', '')}")
            elif result.get("success") is False and result.get("message"):
                # Such as "confirmation required: <key>", as the apply says it (#1227).
                body.append(f"not done: {result['message']}")
            for item in result.get("plan", []):
                for change in item["file_changes"]:
                    if change["action"] == "none":
                        body.append(f"{change['path']}: not written ({_reason(change)})")
                    else:
                        body.append(f"{change['action']} {change['path']}")
                body += [f"command: {' '.join(command)}" for command in item["commands"]]
                if not item["previewable"]:
                    body.append(f"{item['step']}: cannot be previewed exactly")
                if item["requires_individual_approval"]:
                    body.append(f"needs individual approval: {item['digest']}")
        else:
            for change in result.get("file_changes", []):
                if change["action"] == "none":
                    body.append(f"{change['path']}: not written ({_reason(change)})")
                else:
                    body.append(f"{_PAST[change['action']]} {change['path']}")
            body += [f"approved: {approval['digest']}" for approval in result.get("approvals", [])]
            body += [
                f"needs approval: {digest} (no step of this remediation was run)"
                for digest in result.get("needs_approval", [])
            ]
            if not result.get("success") and not result.get("needs_approval"):
                body.append(f"not done: {result.get('message', '')}")
        # A manual remediation reports its steps (framework-design.md 15.4; #1227).
        body += [f"manual: {step}" for step in _manual_steps(result)]
        lines += [f"    {_ascii(line)}" for line in body]
    return lines


def _manual_steps(result: dict) -> list[str]:
    """The steps of a result's ``manual`` remediation handlers, in order."""
    return [
        str(step)
        for handler in (result.get("details") or {}).get("handlers", [])
        if handler.get("handler") == "manual"
        for step in (handler.get("evidence") or {}).get("verification_steps", [])
    ]


def cmd_run(args: argparse.Namespace) -> int:
    """Run the audit workflow with human feedback.

    Runs the audit -> collect_context -> remediate pipeline. Checks that
    require LLM judgement halt for an external agent (e.g. Claude Code);
    questions needing a human are handled per --feedback mode. Automated
    in-process LLM backends are not wired into this command yet.

    Remediation is previewed; files and platform settings change only with
    ``--apply`` (FR-027).
    """
    from darnit.agent.feedback import get_feedback_handler
    from darnit.agent.graph import audit, collect_context, remediate, route
    from darnit.agent.state import AuditState
    from darnit.config.merger import load_effective_config_auto
    from darnit.core.composition import CompositionError

    repo_path = str(Path(args.repo_path).resolve())
    from darnit.core.executables import distrust_repository

    distrust_repository(repo_path)

    operator_config = _load_operator_config(args, Path(repo_path))
    if operator_config is None:
        return 1
    ok, target = _operator_target(args, operator_config.config)
    if not ok:
        return 1

    from darnit.trust.decision import decide_trust, format_trust, owner_repo_from_identity

    trust = decide_trust(target, operator_config.config, repo_path).report()

    try:
        framework_name = load_effective_config_auto(
            framework_name=args.framework, operator=operator_config.config
        ).framework_name
    except (ValueError, FileNotFoundError, CompositionError) as e:
        logger.error(f"Failed to load framework {args.framework!r}: {e}")
        return 1

    # Feedback mode — default to interactive if terminal, noninteractive if not
    feedback_mode = args.feedback_mode
    if feedback_mode == "auto":
        feedback_mode = "interactive" if sys.stdin.isatty() else "noninteractive"

    print("\nDarnit run")
    print(f"  Run mode   : {DETERMINISTIC_TEST_LABEL}")
    print(f"               {SUPPORTED_SURFACES_HINT}")
    print(f"  Repository : {repo_path}")
    print(f"  Feedback   : {feedback_mode}")
    print(f"  Trust      : {format_trust(trust)}")
    for warning in trust["warnings"]:
        print(f"  Warning    : {warning}")
    print(f"  Remediate  : {'apply' if args.apply else 'preview (nothing is written; pass --apply to write)'}")
    print()

    owner, repo = owner_repo_from_identity(target) if target else (None, None)
    state = AuditState(
        local_path=repo_path,
        owner=owner,
        repo=repo,
        target=target,
        framework_name=framework_name,
        level=getattr(args, "level", 3),
    )

    feedback = get_feedback_handler(feedback_mode)

    # Inline orchestration (replaces LangGraph): audit, then route() decides the
    # next node ("audit" | "collect_context" | "remediate" | "end"). A re-audit
    # is only meaningful right after collect_context (which clears audit_results
    # to request one), so we re-audit inside that branch. A bare "audit" from
    # route here means the audit produced no results — stop rather than spin.
    try:
        state = audit(state)
        for _ in range(MAX_AGENT_ITERATIONS):
            if state.error:
                break
            step = route(state)
            if step == "collect_context":
                # Noninteractive ask() always returns None -> answers ends up
                # empty -> we break below with questions left queued for the
                # summary. Interactive prompts the user.
                answers = {
                    q.context_key: (feedback.ask(q.control_id, q.question) or "")
                    for q in state.feedback_questions
                    if not q.answered
                }
                answers = {k: v for k, v in answers.items() if v}
                if not answers:
                    break  # nothing answered — avoid re-routing forever
                state = collect_context(state, answers, operator=operator_config.config)
                state = audit(state)  # re-audit with confirmed context
            elif step == "remediate":
                from darnit.remediation.platform import terminal_approver

                approver = terminal_approver(state.local_path) if feedback_mode == "interactive" else None
                try:
                    state = remediate(
                        state,
                        dry_run=not args.apply,
                        approver=approver,
                        item_approver=approver.approve_item if approver is not None else None,
                    )
                finally:
                    if approver is not None:
                        approver.close()
                break
            else:  # "audit" (no results) or "end"
                break
    except Exception as e:
        logger.error(f"Agent run failed: {e}")
        return 1

    final_state = state

    # AuditState is a dataclass — attribute access, real field names.
    check_results = final_state.audit_results or []
    error = final_state.error

    total = len(check_results)
    passed = len([r for r in check_results if r.get("status") == "PASS"])
    failed = len([r for r in check_results if r.get("status") == "FAIL"])
    warned = len([r for r in check_results if r.get("status") == "WARN"])
    pending_results = len([r for r in check_results if r.get("status") == "PENDING"])
    errored = len([r for r in check_results if r.get("status") == "ERROR"])
    not_applicable = len([r for r in check_results if r.get("status") == "N/A"])

    print("Run complete.")
    print(f"  Total   : {total}")
    print(f"  Passed  : {passed}")
    print(f"  Failed  : {failed}")
    print(f"  Warned  : {warned}")
    print(f"  Pending : {pending_results}")
    print(f"  Errored : {errored}")
    print(f"  N/A     : {not_applicable}")

    if final_state.remediation_results:
        if args.apply:
            print("\nRemediation applied:")
        else:
            print("\nRemediation preview (nothing was written; pass --apply to write these changes):")
        for line in _remediation_lines(final_state.remediation_results, applied=args.apply):
            print(line)

    platform = [p for r in final_state.remediation_results for p in r.get("platform", [])]
    if platform:
        policy = operator_config.config.remediation
        print(f"\nPlatform changes (policy: platform={policy.platform}, high_impact={policy.high_impact}):")
        for result in {(p.get("change_set") or {}).get("digest") or id(p): p for p in platform}.values():
            target = result.get("target") or {}
            where = f"{target.get('kind', result.get('target_kind'))} {target.get('branch') or ''}".strip()
            digest = (result.get("change_set") or {}).get("digest", "")
            print(f"  {result['kind']:<15} {where} {result.get('reason') or ''} {digest}".rstrip())

    # Pending human feedback — FeedbackQuestion is a dataclass, not a dict.
    pending = [q for q in final_state.feedback_questions if not q.answered]
    if pending:
        print(f"\nPending human feedback ({len(pending)} unanswered):")
        for q in pending:
            print(f"  Control : {q.control_id}")
            print(f"  Question: {q.question}")
            print()

    if error:
        print(f"\nError: {error}")
        return 1

    return 1 if failed else 0

def cmd_harness(args: argparse.Namespace) -> int:
    """Run the harness: end-to-end audit with in-band LLM dispatch.

    Feature 026. Non-interactive by default; consumes the configured
    provider's credentials (Anthropic SDK credential chain including
    ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, or active profile; or
    OPENAI_API_KEY; #764, #815) from env or disk (or pings [llm] base_url
    for local/OpenAI-compatible endpoints); dispatches LLM steps via
    PydanticAILLMStep; produces a Markdown or JSON report; exits with a
    documented code.
    """
    import asyncio
    import sys

    from darnit.core.llm_step import PydanticAILLMStep
    from darnit.harness.answer_sources import AnswerSourceLoadError
    from darnit.harness.driver import (
        HarnessRun,
        HarnessRunTimeout,
        HarnessSetupError,
    )
    from darnit.harness.exit_codes import HarnessExitCode

    repo_path = str(Path(args.repo_path).resolve())
    from darnit.core.executables import distrust_repository

    # Recorded before the audit's worker thread starts, which copies the record.
    distrust_repository(repo_path)
    output_format = getattr(args, "format", "markdown")
    output_path = getattr(args, "output", None)
    answers_path = getattr(args, "answers", None)
    interactive = getattr(args, "interactive", False)
    per_resolver_timeout_s = getattr(args, "per_resolver_timeout", None)

    # CLI-6: --output names a file in a directory that already exists. Check it
    # before the audit runs, so a typo is a setup error, not a lost report.
    if output_path:
        problem = None
        if Path(output_path).is_dir():
            problem = f"--output is a directory, not a file: {output_path}"
        elif not Path(output_path).parent.is_dir():
            problem = f"--output directory does not exist: {Path(output_path).parent.absolute()}"
        if problem:
            _emit_exit_summary(f"setup_error, {problem}", HarnessExitCode.SETUP_ERROR)
            return int(HarnessExitCode.SETUP_ERROR)

    # Feature 027: --interactive fail-fast guard (IR-7..IR-9 / SC-005).
    # Must run BEFORE any control iteration so a CI misfire never silently
    # skips every question.
    if interactive:
        if not sys.stdin.isatty():
            _emit_exit_summary(
                "setup_error, interactive channel unavailable "
                "(stdin is not a TTY)",
                HarnessExitCode.SETUP_ERROR,
            )
            return int(HarnessExitCode.SETUP_ERROR)
        from darnit.core.terminal import default_tty_label, open_tty_streams

        try:
            with open_tty_streams():
                pass
        except OSError as exc:
            _emit_exit_summary(
                "setup_error, interactive channel unavailable "
                f"({default_tty_label()} not openable: {exc.strerror or type(exc).__name__})",
                HarnessExitCode.SETUP_ERROR,
            )
            return int(HarnessExitCode.SETUP_ERROR)

    operator_config = _load_operator_config(args, Path(repo_path))
    if operator_config is None:
        _emit_exit_summary("setup_error, operator configuration unusable", HarnessExitCode.SETUP_ERROR)
        return int(HarnessExitCode.SETUP_ERROR)
    ok, target = _operator_target(args, operator_config.config)
    if not ok:
        _emit_exit_summary("setup_error, --repo is not a repository identity", HarnessExitCode.SETUP_ERROR)
        return int(HarnessExitCode.SETUP_ERROR)

    # Build the resolver via the explicit factory. Any AnswerSourceLoadError
    # from a bad --answers file surfaces as a SETUP_ERROR.
    try:
        resolver = HarnessRun.build_default_resolver(
            local_path=repo_path,
            answers_path=answers_path,
        )
    except AnswerSourceLoadError as exc:
        _emit_exit_summary(f"setup_error, {exc}", HarnessExitCode.SETUP_ERROR)
        return int(HarnessExitCode.SETUP_ERROR)
    except FileNotFoundError as exc:
        _emit_exit_summary(f"setup_error, {exc}", HarnessExitCode.SETUP_ERROR)
        return int(HarnessExitCode.SETUP_ERROR)

    # Feature 027: build the QuestionResolver chain via entry-point discovery.
    # PR #367 review Constitution IV fix: external resolvers stay out of the
    # chain unless --allow-external-resolvers is set. An answer they produce
    # is recorded with authority="asserted", so silent invocation would let
    # any installed third-party package produce dispositive-strength values
    # without operator opt-in.
    allow_external_resolvers = getattr(args, "allow_external_resolvers", False)
    try:
        question_resolvers = HarnessRun.build_default_resolver_chain(
            interactive=interactive,
            allow_external_resolvers=allow_external_resolvers,
        )
    except HarnessSetupError as exc:
        _emit_exit_summary(f"setup_error, {exc}", HarnessExitCode.SETUP_ERROR)
        return int(HarnessExitCode.SETUP_ERROR)

    if question_resolvers:
        harness_logger = get_logger("harness")
        harness_logger.info(
            "harness: resolvers configured: %s",
            [getattr(r, "name", "unknown") for r in question_resolvers],
        )

    run = HarnessRun(
        local_path=repo_path,
        framework_name=getattr(args, "framework", None),
        level=getattr(args, "level", 3),
        answer_resolver=resolver,
        llm_step=PydanticAILLMStep(),
        per_call_timeout_s=getattr(args, "per_call_timeout", 60),
        total_run_timeout_s=getattr(args, "total_run_timeout", 900),
        question_resolvers=question_resolvers,
        per_resolver_timeout_s=per_resolver_timeout_s,
        operator_config=operator_config,
        target=target,
    )

    try:
        report = asyncio.run(run.run())
    except HarnessSetupError as exc:
        _emit_exit_summary(f"setup_error, {exc}", HarnessExitCode.SETUP_ERROR)
        return int(HarnessExitCode.SETUP_ERROR)
    except HarnessRunTimeout as exc:
        _emit_exit_summary(f"internal_error, {exc}", HarnessExitCode.INTERNAL_ERROR)
        return int(HarnessExitCode.INTERNAL_ERROR)
    except Exception as exc:
        _emit_exit_summary(
            f"internal_error, {type(exc).__name__}: {exc}",
            HarnessExitCode.INTERNAL_ERROR,
        )
        return int(HarnessExitCode.INTERNAL_ERROR)

    # Render the report
    if output_format == "json":
        text = report.to_json()
    else:
        text = report.to_markdown()

    if output_path:
        try:
            Path(output_path).write_text(text, encoding="utf-8")
        except OSError as exc:
            _emit_exit_summary(
                f"internal_error, cannot write report to {output_path}: {exc.strerror or type(exc).__name__}",
                HarnessExitCode.INTERNAL_ERROR,
            )
            return int(HarnessExitCode.INTERNAL_ERROR)
    else:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")

    # Exit summary. Order matches CLI-13 exactly:
    #   `complete, <P> PASS, <F> FAIL, <W> WARN, <PEND> pending, exit <N>`
    # so CI parsers written against the contract keep working. Answered
    # count is appended AFTER `pending`; the CLI-13 grep pattern is a
    # prefix match on positional fields, so the extra trailing field is
    # additive rather than positional-shifting. PR #367 review fix.
    s = report.summary
    answered_count = len(report.answered_feedback)
    pending_count = len(report.pending_feedback)
    _emit_exit_summary(
        f"complete, {s.pass_} PASS, {s.fail} FAIL, {s.warn} WARN, "
        f"{pending_count} pending, {answered_count} answered",
        HarnessExitCode(report.exit_class),
    )
    return report.exit_class


def _emit_exit_summary(reason: str, exit_code: int) -> None:
    """Emit the one-line stderr summary before process exit (contract CLI-13)."""
    harness_logger = get_logger("harness")
    harness_logger.info("harness: %s, exit %d", reason, int(exit_code))


DEFAULT_FRAMEWORK = "openssf-baseline"


def _default_framework(frameworks: list[str]) -> str | None:
    """Pick the framework `darnit serve` uses when none is named.

    The same default as `darnit audit` (``load_effective_config_auto``):
    OpenSSF Baseline when it is installed. Otherwise the only installed
    framework. With several installed and no baseline there is no safe guess,
    so the caller has to ask for ``--framework``.
    """
    if DEFAULT_FRAMEWORK in frameworks:
        return DEFAULT_FRAMEWORK
    if len(frameworks) == 1:
        return frameworks[0]
    return None


def cmd_serve(args: argparse.Namespace) -> int:
    """Start the MCP server.

    Supports two modes:
    1. With config file: `darnit serve config.toml` - Uses TOML-defined tools
    2. Without config: `darnit serve` - Auto-detects framework (legacy mode)
    """
    import os

    try:
        from darnit.server import create_server
        from darnit.server.stdin_isolation import isolate_stdin
    except ImportError:
        logger.error("MCP server dependencies not installed. Run: pip install mcp")
        return 1

    config_path = getattr(args, "config", None)

    operator_config = _load_operator_config(args, None)
    if operator_config is None:
        return 1
    launch = {
        "operator_config_path": getattr(args, "operator_config", None),
        "strict_operator_config": getattr(args, "strict_operator_config", False),
    }

    if config_path:
        # New mode: Use TOML config file
        if not os.path.exists(config_path):
            logger.error(f"Config file not found: {config_path}")
            return 1

        try:
            server = create_server(config_path, **launch)
            logger.info(f"Starting MCP server from {config_path}")
            isolate_stdin()
            server.run()
            return 0
        except Exception as e:
            logger.error(f"Failed to create server: {e}")
            return 1
    else:
        # Legacy mode: Auto-detect framework
        # For now, try to find a framework config
        from darnit.config import list_available_frameworks, resolve_framework_path

        framework_name = getattr(args, "framework", None)
        if framework_name:
            from darnit.config.merger import ensure_framework_allowed

            try:
                ensure_framework_allowed(framework_name, operator_config.config)
            except ValueError as e:
                logger.error(str(e))
                return 1
        else:
            # Lists only frameworks plugins.allowed permits (framework-design 6.6).
            frameworks = list_available_frameworks()
            if not frameworks:
                logger.error(
                    "No framework specified and none found. "
                    "Use 'darnit serve config.toml' or install a framework package."
                )
                return 1
            framework_name = _default_framework(frameworks)
            if framework_name is None:
                logger.error(
                    f"No framework specified and several are installed: {', '.join(frameworks)}. "
                    "Choose one with --framework."
                )
                return 1

        # Get framework path and use it as config
        try:
            framework_path = resolve_framework_path(framework_name)
            if not framework_path:
                logger.error(f"Framework not found: {framework_name}")
                return 1
            server = create_server(str(framework_path), **launch)
            logger.info(f"Starting MCP server with framework: {framework_name}")
            isolate_stdin()
            server.run()
            return 0
        except Exception as e:
            logger.error(f"Failed to start server with framework '{framework_name}': {e}")
            return 1


_ENV_REFERENCE = re.compile(r"^\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))$")
_SECRET_KEY = re.compile(r"(?i)secret|token|password|passwd|credential|key")


def _redact_operator_settings(data: dict) -> dict:
    """Show MCP server env values as variable names and hide store secrets."""

    def env_name(value: object) -> str:
        match = _ENV_REFERENCE.match(str(value))
        return f"${match.group(1) or match.group(2)}" if match else "[redacted]"

    redacted = dict(data)
    redacted["mcp_servers"] = {
        name: {**server, "env": {k: env_name(v) for k, v in (server.get("env") or {}).items()}}
        for name, server in (data.get("mcp_servers") or {}).items()
    }
    redacted["stores"] = {
        kind: {
            k: (env_name(v) if _SECRET_KEY.search(k) and k != "backend" else v)
            for k, v in (block or {}).items()
        }
        for kind, block in (data.get("stores") or {}).items()
        if block
    }
    return redacted


def cmd_config_show(args: argparse.Namespace) -> int:
    """Print the operator configuration darnit would use and its effective settings."""
    loaded = _load_operator_config(args, None)
    if loaded is None:
        return 1

    settings = loaded.config.model_dump(mode="json", exclude_none=True)
    if loaded.source != "builtin-defaults":
        import tomllib

        raw = tomllib.loads(Path(loaded.source).read_text(encoding="utf-8"))
        # Show store values as written; the parsed model has already substituted $VAR references.
        settings["stores"] = raw.get("stores", {})
        for name, server in raw.get("mcp_servers", {}).items():
            settings["mcp_servers"][name]["env"] = server.get("env", {})

    lines = [
        f"source: {loaded.source}",
        f"digest: {loaded.digest or 'none'}",
        f"permission check: {loaded.permission_check}",
        f"strict: {'yes' if loaded.strict else 'no'}",
        f"searched: {', '.join(loaded.searched)}",
        f"remediation policy: platform={loaded.config.remediation.platform} "
        f"high_impact={loaded.config.remediation.high_impact}",
        "effective settings:",
        json.dumps(_redact_operator_settings(settings), indent=2, sort_keys=True),
    ]
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def cmd_config_trust(args: argparse.Namespace) -> int:
    """Add, list, or remove entries of ``[trust].repos`` in the operator configuration file."""
    from darnit.config.operator.loader import default_config_path
    from darnit.config.operator.trust_repos import (
        TrustEditError,
        add_trusted_repo,
        list_trusted_repos,
        remove_trusted_repo,
    )

    path = Path(args.operator_config).expanduser() if args.operator_config else default_config_path()
    try:
        if args.trust_command == "list":
            for entry in list_trusted_repos(path):
                sys.stdout.write(f"{entry}\n")
        elif args.trust_command == "add":
            if add_trusted_repo(path, args.identity):
                logger.info(f"Added {args.identity} to trust.repos in {path}")
            else:
                logger.info(f"{args.identity} is already in trust.repos in {path}")
        else:
            remove_trusted_repo(path, args.identity)
            logger.info(f"Removed {args.identity} from trust.repos in {path}")
    except TrustEditError as e:
        logger.error(str(e))
        return 1
    return 0


def cmd_config_migrate(args: argparse.Namespace) -> int:
    """Move .baseline.toml claims to .project/darnit.yaml and print a proposed operator fragment."""
    from darnit.config.operator.loader import default_config_path
    from darnit.config.operator.migrate import MigrationError, migrate_baseline_toml

    repo_path = Path(args.repo_path).resolve()
    try:
        result = migrate_baseline_toml(repo_path, force=args.force)
    except MigrationError as e:
        logger.error(str(e))
        return 1

    lines = [f"Claims in {result.project_file}:"]
    lines.extend(f"  written: {cid}" for cid in result.written)
    lines.extend(f"  already present: {cid}" for cid in result.unchanged)
    lines.extend(
        f"  kept existing claim for {cid} (re-run with --force to replace it)" for cid in result.skipped
    )
    if not (result.written or result.unchanged or result.skipped):
        lines.append("  none")
    if result.not_migrated:
        lines.append("Not migrated (no equivalent): " + ", ".join(result.not_migrated))
    operator_path = default_config_path()
    if result.operator_fragment:
        lines.extend(
            [
                "",
                f"Proposed operator configuration (not written; review it and add it to {operator_path}):",
                "",
                result.operator_fragment.rstrip("\n"),
            ]
        )
    lines.extend(
        [
            "",
            "Next steps:",
            f"  1. Review {result.project_file.relative_to(repo_path)} and commit it.",
            f"  2. Add the tool settings you want to {operator_path} (`darnit config show` prints the file in use).",
            "  3. Claims count only for repositories you trust: `darnit config trust add HOST/NAMESPACE/NAME`,",
            "     then audit with --repo HOST/NAMESPACE/NAME.",
            "  4. Re-run the audit, compare results, then delete .baseline.toml.",
        ]
    )
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


# Main Entry Point


def _add_operator_config_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--operator-config",
        metavar="PATH",
        help="Operator configuration file (default: the per-user darnit config.toml)",
    )
    parser.add_argument(
        "--strict-operator-config",
        action="store_true",
        help="Refuse an operator configuration file that fails the permission check "
             "(always on in recognized CI)",
    )


def _add_target_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--repo",
        metavar="HOST/NS/NAME",
        help="Identity of the repository being audited (e.g. github.com/org/project). "
             "Trust is decided from this identity; the checkout's own remotes are never trusted.",
    )


def create_parser() -> argparse.ArgumentParser:
    """Create the argument parser."""
    parser = argparse.ArgumentParser(
        prog="darnit",
        description="Declarative compliance auditing for software projects",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    parser.add_argument(
        "-V", "--version",
        action="version",
        # PyPI distribution name is `darnit-core` (the CLI command stays `darnit`).
        # Fall back to "dev" when running from a non-installed source checkout
        # so the CLI never crashes on `--version` just because the package
        # metadata isn't on the import path.
        version=f"%(prog)s {_resolve_version()}",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable verbose output",
    )
    parser.add_argument(
        "-q", "--quiet",
        action="store_true",
        help="Suppress non-essential output",
    )

    subparsers = parser.add_subparsers(dest="command", help="Commands")

    # serve command (primary - listed first)
    serve_parser = subparsers.add_parser(
        "serve",
        help="Start MCP server (recommended)",
        description="Start darnit as an MCP server. This is the recommended way to use darnit "
                    "as it enables full LLM consultation capabilities for intelligent analysis.\n\n"
                    "Usage:\n"
                    "  darnit serve config.toml      # Use TOML config file\n"
                    "  darnit serve --framework NAME # Use named framework\n"
                    "  darnit serve                  # OpenSSF Baseline, if installed",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    serve_parser.add_argument(
        "config",
        nargs="?",
        help="Path to TOML config file (e.g., my-framework.toml)",
    )
    serve_parser.add_argument(
        "-f", "--framework",
        help="Framework to use (default: openssf-baseline if installed, else the only installed framework). Ignored if config file is provided.",
    )
    _add_operator_config_args(serve_parser)
    serve_parser.set_defaults(func=cmd_serve)

    # audit command (debug)
    audit_parser = subparsers.add_parser(
        "audit",
        help="[Test] Run checks without model judgments (not a compliance result)",
        description="Development/test tool: run controls against a repository to test "
                    "handlers, passes, and controls. Model judgments are not resolved, so "
                    "checks that need one stay pending. The output is labeled run_mode "
                    f"'{DETERMINISTIC_TEST_RUN_MODE}' and is not a compliance result: it never "
                    "reports a level as compliant and produces no attestation. "
                    + SUPPORTED_SURFACES_HINT,
    )
    audit_parser.add_argument(
        "repo_path",
        nargs="?",
        default=".",
        help="Path to repository (default: current directory)",
    )
    audit_parser.add_argument(
        "-f", "--framework",
        help="Framework to use (name or path to .toml file)",
    )
    audit_parser.add_argument(
        "-t", "--tags",
        action="append",
        default=[],
        help="Filter controls by attributes (e.g., level=1, domain=VM, security). "
             "Multiple filters use AND logic. Bare values match tags list.",
    )
    audit_parser.add_argument(
        "--include",
        help="Include only these control IDs (comma-separated)",
    )
    audit_parser.add_argument(
        "--exclude",
        help="Exclude these control IDs (comma-separated)",
    )
    audit_parser.add_argument(
        "-o", "--output",
        choices=["text", "json", "markdown", "sarif"],
        default="text",
        help="Output format (default: text)",
    )
    audit_parser.add_argument(
        "--no-fail",
        action="store_true",
        help="Don't exit with error code on failures",
    )
    audit_parser.add_argument(
        "--show-all",
        action="store_true",
        help="List every check in text output: show all passed checks (no truncation) "
             "and include N/A checks. Useful for documenting full OSPS Baseline conformance.",
    )
    audit_parser.add_argument(
        "--profile", "-p",
        dest="profile",
        default=None,
        help="Audit profile name to filter controls (e.g., 'level1_quick' or 'openssf-baseline:level1_quick')",
    )
    _add_operator_config_args(audit_parser)
    _add_target_arg(audit_parser)
    audit_parser.set_defaults(func=cmd_audit)

    # plan command (debug)
    plan_parser = subparsers.add_parser(
        "plan",
        help="[Debug] Show execution plan",
        description="Show what controls would be checked. This is a debug/development command.",
    )
    plan_parser.add_argument(
        "repo_path",
        nargs="?",
        default=".",
        help="Path to repository",
    )
    plan_parser.add_argument(
        "-f", "--framework",
        help="Framework to use",
    )
    plan_parser.add_argument(
        "-t", "--tags",
        action="append",
        default=[],
        help="Filter controls by attributes (e.g., level=1, domain=VM, security). "
             "Multiple filters use AND logic. Bare values match tags list.",
    )
    plan_parser.add_argument(
        "--include",
        help="Include only these control IDs (comma-separated)",
    )
    plan_parser.add_argument(
        "--exclude",
        help="Exclude these control IDs (comma-separated)",
    )
    plan_parser.add_argument(
        "--profile", "-p",
        dest="profile",
        default=None,
        help="Audit profile name to filter controls",
    )
    plan_parser.set_defaults(func=cmd_plan)

    # profiles command
    profiles_parser = subparsers.add_parser(
        "profiles",
        help="List available audit profiles",
        description="List named audit profiles defined by loaded implementations.",
    )
    profiles_parser.add_argument(
        "--impl",
        default=None,
        help="Filter to a specific implementation (e.g., 'openssf-baseline')",
    )
    profiles_parser.set_defaults(func=cmd_profiles)

    # validate command
    validate_parser = subparsers.add_parser("validate", help="Validate framework config")
    validate_parser.add_argument(
        "framework_path",
        help="Path to framework .toml file",
    )
    validate_parser.set_defaults(func=cmd_validate)

    # init command
    init_parser = subparsers.add_parser(
        "init", help="Explain where project claims and operator configuration live"
    )
    init_parser.add_argument(
        "repo_path",
        nargs="?",
        default=".",
        help="Path to repository",
    )
    init_parser.add_argument(
        "-f", "--framework",
        help="Framework to suggest (default: auto-detect)",
    )
    init_parser.set_defaults(func=cmd_init)

    # list command
    list_parser = subparsers.add_parser("list", help="List available frameworks")
    list_parser.set_defaults(func=cmd_list)

    # run command (development/test)
    run_parser = subparsers.add_parser(
        "run",
        help="[Test] Run the audit, context, and remediation workflow without model judgments",
        description="Development/test tool: run the audit -> collect context -> remediate "
                    "workflow (remediation is previewed unless --apply is given). Model "
                    "judgments are not resolved, so checks that need one stay pending and "
                    "the output is not a compliance result. "
                    + SUPPORTED_SURFACES_HINT,
    )
    run_parser.add_argument(
        "repo_path",
        nargs="?",
        default=".",
        help="Path to repository (default: current directory)",
    )
    run_parser.add_argument(
        "-f", "--framework",
        help="Framework name to use (e.g., openssf-baseline)",
    )
    run_parser.add_argument(
        "--feedback",
        dest="feedback_mode",
        choices=["interactive", "noninteractive", "auto"],
        default="auto",
        help="Human feedback mode: interactive (prompts in terminal), "
             "noninteractive (collects questions for later), "
             "auto (interactive if terminal, noninteractive in CI)",
    )
    run_parser.add_argument(
        "--apply",
        action="store_true",
        help="Write the remediation changes (files and platform settings). "
             "Without it, remediation is only previewed and nothing is written.",
    )
    _add_operator_config_args(run_parser)
    _add_target_arg(run_parser)
    run_parser.set_defaults(func=cmd_run)

    # harness command (feature 026)
    harness_parser = subparsers.add_parser(
        "harness",
        help="Run end-to-end audit with in-band LLM dispatch (fleet-operator driver).",
        description=(
            "End-to-end audit driver with in-band LLM dispatch. Reads "
            "Anthropic credentials (ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, or active "
            'profile from ant auth login; or OPENAI_API_KEY with [llm] provider = "openai" '
            "in operator configuration), or uses an operator-configured [llm] base_url "
            "for local/OpenAI-compatible endpoints without requiring credentials; "
            "dispatches LLM steps itself so "
            "no control ends up awaiting a model judgment in the report. Non-interactive; "
            "batch answers via --answers or auto-discovered .project/project.yaml."
        ),
    )
    harness_parser.add_argument(
        "repo_path",
        help="Path to the target repository",
    )
    harness_parser.add_argument(
        "--framework",
        help="Framework name (e.g., openssf-baseline).",
    )
    harness_parser.add_argument(
        "--level",
        type=int,
        choices=[1, 2, 3],
        default=3,
        help="Maximum maturity level to audit (default: 3)",
    )
    harness_parser.add_argument(
        "--answers",
        help=(
            "Path to YAML/JSON file with pre-declared context answers. "
            "Overrides values in .project/project.yaml for the run."
        ),
    )
    harness_parser.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        help="Report format (default: markdown)",
    )
    harness_parser.add_argument(
        "--output",
        help="Write report to this path (its directory must exist); without it, stdout carries the report.",
    )
    harness_parser.add_argument(
        "--per-call-timeout",
        type=int,
        default=60,
        help="Per-LLM-call timeout in seconds (default: 60)",
    )
    harness_parser.add_argument(
        "--total-run-timeout",
        type=int,
        default=900,
        help="Total audit-run timeout in seconds (default: 900 = 15 min)",
    )
    harness_parser.add_argument(
        "--interactive",
        action="store_true",
        help=(
            "Prompt the operator at the terminal for any pending feedback "
            "question not covered by --answers or .project/project.yaml. "
            "Requires stdin to be a TTY and /dev/tty to be openable; fails "
            "fast with exit 2 otherwise."
        ),
    )
    harness_parser.add_argument(
        "--per-resolver-timeout",
        type=float,
        default=None,
        help=(
            "Per-resolver timeout in seconds. Default: no timeout. "
            "Setting a global bound is usually inappropriate (an operator at "
            "a terminal cannot be on the same clock as a webhook resolver)."
        ),
    )
    harness_parser.add_argument(
        "--allow-external-resolvers",
        action="store_true",
        help=(
            "Include third-party question resolvers registered under the "
            "`darnit.question_resolvers` entry-point group. Off by default: "
            "external resolvers produce authority='asserted' values, so "
            "silently including them would violate Constitution Principle IV "
            "(only human confirmation may assert)."
        ),
    )
    _add_operator_config_args(harness_parser)
    _add_target_arg(harness_parser)
    harness_parser.set_defaults(func=cmd_harness)

    # config command (feature 040)
    config_parser = subparsers.add_parser("config", help="Inspect or edit operator configuration")
    config_subparsers = config_parser.add_subparsers(dest="config_command", required=True)
    config_show_parser = config_subparsers.add_parser(
        "show",
        help="Show the operator configuration source, digest, permission check, and settings",
    )
    _add_operator_config_args(config_show_parser)
    config_show_parser.set_defaults(func=cmd_config_show)
    config_trust_parser = config_subparsers.add_parser(
        "trust",
        help="Edit the repositories listed in [trust].repos of the operator configuration",
    )
    trust_subparsers = config_trust_parser.add_subparsers(dest="trust_command", required=True)
    for name, help_text in (
        ("add", "Add a repository identity (HOST/NAMESPACE/NAME or a clone URL)"),
        ("remove", "Remove a repository identity"),
        ("list", "List trusted repository identities"),
    ):
        trust_parser = trust_subparsers.add_parser(name, help=help_text)
        if name != "list":
            trust_parser.add_argument("identity", metavar="IDENTITY")
        trust_parser.add_argument(
            "--operator-config",
            metavar="PATH",
            help="Operator configuration file to edit (default: the per-user darnit config.toml)",
        )
        trust_parser.set_defaults(func=cmd_config_trust)
    config_migrate_parser = config_subparsers.add_parser(
        "migrate",
        help="Move .baseline.toml claims to .project/darnit.yaml and print a proposed operator configuration",
    )
    config_migrate_parser.add_argument("repo_path", nargs="?", default=".", metavar="REPO", help="Repository path")
    config_migrate_parser.add_argument(
        "--force",
        action="store_true",
        help="Replace claims .project/darnit.yaml already makes for the same controls",
    )
    config_migrate_parser.set_defaults(func=cmd_config_migrate)

    # install command
    install_parser = subparsers.add_parser(
        "install",
        help="Configure MCP server in Claude Code, Codex, Cursor, or OpenCode",
    )
    install_parser.add_argument(
        "--client",
        choices=["claude-code", "claude-desktop", "claude", "codex", "cursor", "opencode"],
        default="claude-code",
        help="Client to configure (default: claude-code). 'claude' is deprecated — use claude-code or claude-desktop.",
    )
    install_parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing darnit entry without prompting",
    )
    install_parser.add_argument(
        "--mcp-only",
        action="store_true",
        help="Only install MCP server config, skip skills",
    )
    install_parser.add_argument(
        "--project",
        action="store_true",
        help="Install skills into .claude/skills/ and MCP config into .mcp.json (per-project) instead of "
             "user-scope paths. Not recommended: the repository then controls how darnit is launched.",
    )
    install_parser.add_argument(
        "--from-source",
        action="store_true",
        help="Register the darnit executable of this installation (a source checkout or any other "
             "non-PyPI install) instead of `uvx --from darnit-mcp`.",
    )
    install_parser.set_defaults(func=cmd_install)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Main entry point for the CLI."""
    from darnit.core.executables import harden_windows_program_search

    # Backstop only (Windows): programs are resolved to absolute paths
    # outside the audited repository by darnit.core.executables.
    harden_windows_program_search()

    parser = create_parser()
    args = parser.parse_args(argv)

    # Configure logging
    if args.verbose:
        configure_logging(level="DEBUG")
    elif args.quiet:
        configure_logging(level="WARNING")
    else:
        configure_logging(level="INFO")

    if args.command is None:
        parser.print_help()
        return 0

    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
