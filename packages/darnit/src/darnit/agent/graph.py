"""Agent graph nodes for the darnit run interactive pipeline.

Implements the audit → collect_context → remediate workflow as discrete,
composable nodes that operate on AuditState.

Bug fixes addressed here:

  Issue #144 — remediate() was logging what it *would* fix but never calling
  RemediationExecutor. Now it loads the framework config, builds an executor
  with the confirmed context values from state, and calls execute() for every
  FAIL control that has a remediation definition.

  Issue #145 — collect_context() was storing user answers in
  state.feedback_questions but never triggering a re-audit so the answers
  could actually improve control outcomes. Now it records the answers a
  person typed as confirmations (darnit.config.context_writes, feature 042)
  and returns a sentinel that the caller should use to schedule a fresh
  audit pass.

  Issue #146 — feedback_questions were write-only: answers were collected
  but no downstream node read them. collect_context() now also writes
  state.context_values (a flat {key: answer} map) which remediate() passes
  directly to RemediationExecutor as context_values=, enabling
  ${context.*} substitution in remediation templates.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from darnit.agent.state import AuditState
from darnit.config.context_writes import record_value_confirmations
from darnit.config.framework_schema import FrameworkConfig
from darnit.core.context_validation import (
    validate_context_answer as _validate_context_answer,
)
from darnit.core.logging import get_logger
from darnit.remediation.executor import RemediationExecutor
from darnit.remediation.platform import PlatformSession, platform_repository, platform_requests, resolve_policy
from darnit.tools.audit import prepare_audit, run_checks

if TYPE_CHECKING:
    from darnit.config.operator.schema import OperatorConfig
    from darnit.remediation.platform.policy import Approver, ItemApprover

logger = get_logger("agent.graph")

ANSWER_ORIGIN = {"kind": "answer", "method": "darnit run"}


# =============================================================================
# audit node
# =============================================================================


def audit(state: AuditState) -> AuditState:
    """Run a compliance audit and store results in state.

    Uses the framework identified by state.framework_name and injects any context values already confirmed so
    that context-dependent controls can be resolved correctly on re-runs.

    Args:
        state: Current agent state.

    Returns:
        Updated state with audit_results populated.
    """
    owner, repo, resolved_path, default_branch, error = prepare_audit(
        state.owner, state.repo, state.local_path
    )

    if error:
        state.error = error
        return state

    # Persist auto-detected repo coordinates back into state
    state.owner = owner
    state.repo = repo
    state.default_branch = default_branch

    try:
        # Pass context_values so that re-audit runs pick up confirmed answers
        results, _skipped = run_checks(
            owner=owner,
            repo=repo,
            local_path=resolved_path,
            default_branch=default_branch,
            level=state.level,
            stop_on_llm=True,
            framework_name=state.framework_name,
            target=state.target,
        )
        state.audit_results = results
        state.error = None
        logger.info(
            "Audit complete: %d results (%d FAIL, %d WARN)",
            len(results),
            len(state.failing_control_ids()),
            len(state.warn_control_ids()),
        )
    except Exception as exc:
        state.error = str(exc)
        logger.error("Audit failed: %s", exc)

    return state


# =============================================================================
# collect_context node
# =============================================================================


def collect_context(
    state: AuditState,
    answers: dict[str, str],
    operator: OperatorConfig | None = None,
) -> AuditState:
    """Record a person's answers to context questions.

    Issue #145 fix: After answers are stored, context_values is updated so
    that the *next* call to audit() picks up the confirmed values.  The caller
    is responsible for calling audit() again after this node returns; this
    function signals that a re-audit is needed by clearing state.audit_results.

    Issue #146 fix: Answers are written into state.context_values (a plain
    dict) so that remediate() — and any future node — can read them without
    iterating over feedback_questions themselves.

    The answers are typed by a person at the terminal, so they are recorded
    as confirmations (basis origin ``answer``) through the single context
    writer, in the repository when the operator trusts it and operator-side
    otherwise (feature 042, research R12). A refused write leaves the answer
    in this run's state only.

    Args:
        state: Current agent state.
        answers: Mapping of {context_key: answer_string} provided by the user.
            Keys must match the context_key field of a FeedbackQuestion in
            state.feedback_questions.
        operator: Operator configuration (default: resolved for the repository).

    Returns:
        Updated state with:
        - feedback_questions updated (answered=True for matched questions)
        - context_values updated with all confirmed answers
        - audit_results cleared to signal a re-audit is required
    """
    if not answers:
        return state

    # Security: validate all answers before storing any of them.  User-supplied
    # values ultimately flow into RemediationExecutor._substitute_command(); even
    # without shell=True, null bytes and newlines can break argument handling and
    # shell metacharacters are rejected as a defence-in-depth measure.
    for key, value in answers.items():
        _validate_context_answer(key, value)

    # Record answers on the individual questions
    for question in state.feedback_questions:
        if question.context_key in answers:
            question.answer = answers[question.context_key]
            question.answered = True

    # Issue #146 fix: build the flat context map from ALL answered questions
    # (not just the ones answered in this call) so downstream nodes see the
    # complete picture.
    state.context_values = state.collect_answered_context()

    try:
        if operator is None:
            from darnit.config.operator.loader import resolve_operator_config

            operator = resolve_operator_config(state.local_path).config
        results = record_value_confirmations(
            state.local_path,
            answers,
            target=state.target,
            operator=operator,
            bases={key: {"value": value, "origin": ANSWER_ORIGIN} for key, value in answers.items()},
        )
    except Exception as exc:
        # Non-fatal: log and continue -- the in-memory values are still set.
        logger.warning("Failed to record answers: %s", exc)
        results = []
    for result in results:
        if result.outcome == "confirmed":
            logger.info("Recorded %s (%s)", result.key, result.location)
        else:
            logger.warning(
                "Answer for %s used for this run only: %s", result.key, result.reason or "; ".join(result.errors)
            )

    # Issue #145 fix: clear audit_results so the caller knows a re-audit is
    # required with the newly confirmed context.
    state.audit_results = []

    return state


# =============================================================================
# remediate node
# =============================================================================


def remediate(
    state: AuditState,
    dry_run: bool = True,
    approver: Approver | None = None,
    item_approver: ItemApprover | None = None,
) -> AuditState:
    """Remediate all FAIL controls that have a remediation definition.

    Issue #144 fix: Previously this node only logged what it would do.
    Now it loads the framework config, instantiates RemediationExecutor with
    the confirmed context values, and calls execute() for each failing control.

    Issue #146 fix: context_values from answered feedback_questions are passed
    to RemediationExecutor as context_values= so that ${context.*} variables in
    remediation templates are resolved with confirmed answers.

    Args:
        state: Current agent state. Must contain audit_results from a prior
            audit() call. context_values should be populated if collect_context
            was run beforehand.
        dry_run: If True (the default), show what would change without
            writing any files or platform settings (FR-027).
        approver: Asks a person to approve each platform change set (feature
            043). Platform changes follow the operator's remediation policy:
            under ``prompt`` a change set is written only when the approver
            says yes; with no approver its outcome is ``needs_approval``.
        item_approver: Asks a person to approve each plan item that requires
            individual approval (framework-design 15.3), shown with its
            ``PlanItem.digest``. With none, such an item ends as needs
            approval and nothing of its control is written.

    Returns:
        Updated state with remediation_results populated.
    """
    failing_ids = state.failing_control_ids()
    if not failing_ids:
        logger.info("No failing controls to remediate.")
        return state

    # Load framework config to get remediation definitions
    framework: FrameworkConfig | None = _load_framework_config(state.framework_name)
    if framework is None:
        logger.warning(
            "Could not load framework config; skipping remediation for: %s",
            failing_ids,
        )
        return state

    # Issue #144 fix: build a real executor and call execute() for each control.
    # Issue #146 fix: pass context_values so ${context.*} substitution works.
    # Feature 042: confirmed values, overlaid with this run's answers; any
    # other context key a template reads needs confirmation.
    from darnit.config.context_resolve import resolve_context
    from darnit.config.context_storage import framework_definitions
    from darnit.context.auto_detect import collect_auto_context

    resolved = resolve_context(state.local_path, framework_definitions(framework), target=state.target, detect=False)
    # Match the audit's ecosystem selection without treating stored candidates as answers.
    detected = collect_auto_context(
        state.local_path, include_stored=False, definitions=resolved.definitions, target=state.target
    )
    repository = platform_repository(state.local_path, state.owner, state.repo)
    session = (
        PlatformSession(
            repository,
            platform_requests(framework, failing_ids, context=resolved.usable()),
            policy=resolve_policy(state.local_path),
            approver=None if dry_run else approver,
        )
        if repository
        else None
    )
    executor = RemediationExecutor(
        local_path=state.local_path,
        owner=state.owner,
        repo=state.repo,
        default_branch=state.default_branch,
        templates=framework.templates,
        context_values={**detected, **resolved.usable(), **state.context_values},
        scan_values=_remediation_scan_values(state),
        framework_path=_get_framework_path(state.framework_name),
        unconfirmed_keys=resolved.unusable_keys(),
        platform=session,
        item_approver=None if dry_run else item_approver,
    )

    results: list[dict[str, Any]] = []

    for control_id in failing_ids:
        control_config = framework.controls.get(control_id)
        if control_config is None:
            logger.debug("No framework definition for control %s, skipping.", control_id)
            continue

        remediation_config = control_config.remediation
        if remediation_config is None:
            logger.debug("Control %s has no remediation definition, skipping.", control_id)
            results.append({
                "control_id": control_id,
                "status": "skipped",
                "reason": "no remediation defined",
            })
            continue

        logger.info(
            "%s remediation for %s",
            "Dry-run" if dry_run else "Applying",
            control_id,
        )

        try:
            result = executor.execute(
                control_id=control_id,
                config=remediation_config,
                dry_run=dry_run,
            )
            results.append({
                "control_id": control_id,
                "success": result.success,
                "message": result.message,
                "dry_run": result.dry_run,
                "details": result.details,
                "platform": _platform_results(result.details),
                "plan": [item.model_dump(mode="json") for item in result.plan],
                "file_changes": [change.model_dump(mode="json") for change in result.file_changes],
                "needs_approval": list(result.needs_approval),
                "approvals": [approval.model_dump(mode="json") for approval in result.approvals],
            })
            logger.info(
                "Remediation %s for %s: %s",
                "succeeded" if result.success else "failed",
                control_id,
                result.message,
            )
        except Exception as exc:
            logger.error("Remediation error for %s: %s", control_id, exc)
            results.append({
                "control_id": control_id,
                "success": False,
                "message": str(exc),
                "dry_run": dry_run,
                "details": {},
            })

    state.remediation_results = results
    return state


# =============================================================================
# route helper
# =============================================================================


def route(state: AuditState) -> str:
    """Decide the next step based on the current audit state.

    RFC-0001 Stage 1 (feature 025 T026): now a thin adapter around
    ``darnit.core.action_plan.next_action``. Returns the historical
    four-string values for backward compatibility with all existing
    callers; the ActionPlan protocol is the canonical decision source
    going forward.

    Returns:
        "collect_context" -- WARN controls exist and there are unanswered
            feedback questions.
        "remediate"       -- FAIL controls exist (and context is complete).
        "audit"           -- audit_results empty; needs a fresh audit run.
        "end"             -- No actionable findings remain.
    """
    from darnit.core.action_plan import HarnessState, next_action

    harness_state = HarnessState.from_audit_state(state)
    plan = next_action(harness_state)
    if plan is None:
        return "end"
    integration = plan.step.integration
    if integration in ("audit", "collect_context", "remediate"):
        return integration
    # Defensive: any future integration name maps to "end" so unknown values
    # cannot cause runaway loops in legacy callers.
    return "end"


# =============================================================================
# Private helpers
# =============================================================================


def _remediation_scan_values(state: AuditState) -> dict[str, str]:
    """Ask the selected implementation for a single pre-remediation snapshot."""
    from darnit.core.discovery import get_implementation

    name = state.framework_name or "openssf-baseline"
    try:
        scan = getattr(get_implementation(name), "get_remediation_scan_values", None)
        if scan is None:
            return {}
        # The executor also exposes these flat keys to handler conditions.
        return {key: value for key, value in scan(state.local_path).items() if key.startswith("scan.")}
    except Exception as exc:
        logger.warning("Repository scan for %s failed: %s", name, exc)
        return {}


def _platform_results(details: Any) -> list[dict[str, Any]]:
    if not isinstance(details, dict):
        return []
    return [
        platform_result
        for handler in details.get("handlers", [])
        for platform_result in (handler.get("evidence") or {}).get("platform_results", [])
    ]


def _load_framework_config(framework_name: str | None):
    """Load FrameworkConfig for the given framework name."""
    try:
        from darnit.config.merger import load_framework_config, resolve_framework_path

        name = framework_name or "openssf-baseline"
        path = resolve_framework_path(name)
        if path and path.exists():
            return load_framework_config(path)
    except Exception as exc:
        logger.warning("Failed to load framework config: %s", exc)
    return None


def _get_framework_path(framework_name: str | None) -> str | None:
    """Return the absolute path to the framework TOML file, or None."""
    try:
        from darnit.config.merger import resolve_framework_path

        name = framework_name or "openssf-baseline"
        path = resolve_framework_path(name)
        if path and path.exists():
            return str(path)
    except Exception as exc:
        logger.warning("Failed to resolve framework path for %r: %s", framework_name, exc)
    return None
