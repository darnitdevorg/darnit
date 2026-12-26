"""Sieve remediation handler for generating dynamic STRIDE threat models.

Uses the tree-sitter discovery pipeline (``ts_discovery.discover_all``)
with optional Opengrep taint enrichment and the new Markdown generator
(``ts_generators.generate_markdown_threat_model``). On pipeline failure,
falls back to the static template content (pre-resolved by the executor).

Feature 043 (framework-design 4.2): the handler never writes. It returns
every file it would create or change as a ``FileChange``; the remediation
executor writes them and records them in the run manifest.
"""

from __future__ import annotations

import json
import math
import os
import posixpath
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from darnit.core.logging import get_logger
from darnit.remediation.plan import FileChange, content_digest, normalize_repo_path
from darnit.sieve.handler_registry import (
    HandlerContext,
    HandlerResult,
    HandlerResultStatus,
)

from .discovery_models import CandidateFinding, FileScanStats, FindingGroup
from .grouping import group_by_cli_family, group_by_query_id
from .ranking import apply_cap, assign_stride_for_cli_families
from .renderers.common import VERIFICATION_PROMPT_OPEN, GeneratorOptions, query_id_to_slug, severity_band
from .renderers.data_flow import render_data_flow
from .renderers.group_file import render_group_file
from .renderers.raw_json import render_raw_json
from .renderers.summary import render_summary
from .sidecar import SIDECAR_REL_PATH, compute_fingerprint, detect_stale, load_sidecar, match_findings, render_sidecar

# Backward-compat alias
_severity_band = severity_band

logger = get_logger("threat_model.remediation")

SIDECAR_PATH = SIDECAR_REL_PATH.replace(os.sep, "/")


def _empty_scan_stats() -> FileScanStats:
    """A zeroed FileScanStats, used when discovery cannot run at all."""
    return FileScanStats(
        total_files_seen=0,
        excluded_dir_count=0,
        unsupported_file_count=0,
        in_scope_files=0,
        by_language={},
        shallow_mode=False,
        shallow_threshold=500,
    )


@dataclass
class _TsRunOutput:
    """Result of running the tree-sitter pipeline.

    ``result`` is the raw DiscoveryResult. ``ranked`` is the full ranked
    list (no findings dropped). ``groups`` are findings grouped by query ID.
    ``evidence`` is metadata for HandlerResult. ``failure_reason`` is set
    iff the pipeline couldn't produce any findings.
    """

    result: Any  # DiscoveryResult | None
    ranked: list[CandidateFinding]
    groups: list[FindingGroup]
    evidence: dict[str, Any]
    failure_reason: str | None
    # Feature 014-cobra-threat-model: CLI command families with STRIDE
    # categories pre-assigned. Empty list for non-cobra projects.
    cli_families: list[Any] = field(default_factory=list)


def _run_ts_pipeline(
    local_path: str,
    shallow_threshold: int,
    max_findings: int,
    extra_excludes: tuple[str, ...] = (),
    overlay_root: str | None = None,
) -> _TsRunOutput:
    """Run the full pipeline: discovery → ranking → grouping.

    Never raises — on any failure returns ``_TsRunOutput(result=None, …)``
    so the handler can fall back to the legacy generator.
    """
    from dataclasses import asdict as _asdict

    try:
        from .ts_discovery import DiscoveryConfig, discover_all

        result = discover_all(
            Path(local_path),
            config=DiscoveryConfig(
                shallow_threshold=shallow_threshold,
                extra_excludes=extra_excludes,
            ),
            overlay_root=Path(overlay_root) if overlay_root else None,
        )
    except Exception as exc:  # noqa: BLE001 — never break the handler
        logger.warning(
            "ts_discovery.discover_all raised (%s) on %s; falling back to template",
            type(exc).__name__,
            local_path,
        )
        return _TsRunOutput(
            result=None,
            ranked=[],
            groups=[],
            evidence={
                "file_scan_stats": _asdict(_empty_scan_stats()),
                "entry_point_count": 0,
                "data_store_count": 0,
                "candidate_finding_count": 0,
                "opengrep_available": False,
                "opengrep_degraded_reason": f"ts_discovery failed: {exc}",
            },
            failure_reason=f"ts_discovery: {exc}",
        )

    # Rank all findings (no drop — all are returned).
    ranked, overflow_hint = apply_cap(result.findings, max_findings)

    evidence: dict[str, Any] = {
        "file_scan_stats": _asdict(result.file_scan_stats)
        if result.file_scan_stats is not None
        else _asdict(_empty_scan_stats()),
        "entry_point_count": len(result.entry_points),
        "data_store_count": len(result.data_stores),
        "candidate_finding_count": len(ranked),
        "opengrep_available": result.opengrep_available,
        "opengrep_degraded_reason": result.opengrep_degraded_reason,
    }

    # Group by query ID for multi-file output.
    groups = group_by_query_id(ranked)

    # Feature 014-cobra-threat-model: build CLI command families from
    # CLI_COMMAND entry points and assign STRIDE categories via the
    # import-based heuristic. Empty list for non-cobra projects.
    cli_families = group_by_cli_family(result.entry_points)
    if cli_families:
        assign_stride_for_cli_families(cli_families, result.cobra_file_imports)
        evidence["cli_family_count"] = len(cli_families)

    return _TsRunOutput(
        result=result,
        ranked=ranked,
        groups=groups,
        evidence=evidence,
        failure_reason=None,
        cli_families=cli_families,
    )


DEFAULT_MIN_SCORE_FOR_CONSULTATION = 2.0
"""Findings scoring below this (``severity * confidence``) are left out of the
model's review list (issue #163). They stay in the rendered threat model. The
default is the floor of the MEDIUM band in ``severity_band``, so only LOW
findings are left out."""


def _build_review_batches(
    reviewed: list[CandidateFinding],
    review_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Group the reviewed findings by query and file, so a repeated pattern is judged once.

    ``reviewed`` and ``review_items`` are parallel lists; each batch's
    ``finding_indexes`` point into ``review_items`` (``findings_to_review``).
    Batches are ordered by their highest score, like the query groups.
    """
    index_of = {id(f): i for i, f in enumerate(reviewed)}
    batches: list[dict[str, Any]] = []
    for group in group_by_query_id(reviewed):
        by_file: dict[str, list[CandidateFinding]] = {}
        for f in group.findings:
            by_file.setdefault(f.primary_location.file, []).append(f)
        for file, members in by_file.items():
            indexes = [index_of[id(f)] for f in members]
            top = max(members, key=lambda f: f.severity * f.confidence)
            if len(members) == 1:
                hint = review_items[indexes[0]]["review_hint"]
            else:
                hint = (
                    f"{len(members)} findings from the same query in the same file. "
                    "Read one or two, then judge the pattern once: does external "
                    "input reach these calls, and is it checked first? Name any "
                    "line that does not fit the pattern."
                )
            batches.append(
                {
                    "title": group.class_name,
                    "category": group.stride_category.value,
                    "query_id": group.query_id,
                    "file": file,
                    "lines": sorted({f.primary_location.line for f in members}),
                    "count": len(members),
                    "severity_band": _severity_band(top.severity, top.confidence),
                    "score": round(top.severity * top.confidence, 2),
                    "finding_indexes": indexes,
                    "review_hint": hint,
                }
            )
    batches.sort(key=lambda b: b["score"], reverse=True)
    return batches


def _build_llm_consultation(
    findings: list[CandidateFinding],
    path: str,
    min_score: float = DEFAULT_MIN_SCORE_FOR_CONSULTATION,
) -> dict[str, Any]:
    """Build an LLM consultation payload for threat model verification.

    Returns a structured dict that the calling agent can use to review
    each finding and refine the generated threat model. The agent is
    expected to:

    1. Read the generated file at ``path``
    2. For each finding in ``findings_to_review``, judge whether it is
       a true positive or false positive based on the code snippet
    3. For true positives, optionally enrich the rationale with
       project-specific context
    4. Remove false positives from the file
    5. Commit the refined file

    Findings whose score (``severity * confidence``) is below ``min_score``
    are not listed for review; the payload says how many were left out and
    at what threshold, so the omission is visible.

    ``review_batches`` groups the listed findings by query and file, so a
    pattern repeated across many lines is reviewed once (issue #164).
    ``findings_to_review`` keeps every finding, unchanged.
    """
    reviewed = [f for f in findings if f.severity * f.confidence >= min_score]
    excluded = len(findings) - len(reviewed)
    review_items: list[dict[str, Any]] = []
    for f in reviewed:
        band = _severity_band(f.severity, f.confidence)
        item: dict[str, Any] = {
            "title": f.title,
            "category": f.category.value,
            "severity_band": band,
            "score": round(f.severity * f.confidence, 2),
            "location": f"{f.primary_location.file}:{f.primary_location.line}",
            "rationale": f.rationale,
            "source": f.source.value,
            "query_id": f.query_id,
        }
        if f.code_snippet:
            marker_idx = f.code_snippet.marker_line - f.code_snippet.start_line
            if 0 <= marker_idx < len(f.code_snippet.lines):
                item["anchor_line"] = f.code_snippet.lines[marker_idx]

        # Per-finding review guidance based on category and confidence
        if band == "LOW":
            item["review_hint"] = (
                "LOW-risk finding — likely noise without taint analysis. "
                "Verify briefly; remove if the code path is internal-only."
            )
        elif f.confidence < 0.5:
            item["review_hint"] = (
                "Low-confidence structural match. Check whether external input actually reaches this code path."
            )
        else:
            item["review_hint"] = (
                "Review the code snippet. Does the described threat apply "
                "given this project's architecture? If yes, consider adding "
                "project-specific context (e.g., which callers reach this "
                "sink, what data flows through it, what mitigations exist)."
            )

        review_items.append(item)

    # Summary stats for the agent
    from collections import Counter

    band_counts = Counter(i["severity_band"] for i in review_items)
    category_counts = Counter(i["category"] for i in review_items)
    batches = _build_review_batches(reviewed, review_items)

    return {
        "action": "review_threat_model",
        "file_path": path,
        "total_findings": len(review_items),
        "total_batches": len(batches),
        "min_score_for_consultation": min_score,
        "excluded_below_threshold": excluded,
        "summary": {
            "by_severity": dict(band_counts),
            "by_category": dict(category_counts),
        },
        "instructions": (
            "The threat model at the file path above was generated by "
            "darnit's tree-sitter structural analysis pipeline. Review "
            "the findings below. For each finding:\n"
            "1. Read the code at the indicated location\n"
            "2. Judge: TRUE POSITIVE (real threat) or FALSE POSITIVE "
            "(not a real threat in this project's context)\n"
            "3. For true positives: enrich the finding's narrative in "
            "the file with project-specific details (which callers "
            "reach this code, what data flows through, existing "
            "mitigations)\n"
            "4. For false positives: remove the finding from the file\n"
            "5. After reviewing all findings, commit the refined file\n\n"
            "Findings that share a query and a file are grouped in "
            "review_batches. Judge each batch once and apply the result to "
            "every finding it lists (finding_indexes point into "
            "findings_to_review); call out any finding that differs from "
            "the rest of its batch."
            + (
                f"\n\n{excluded} finding(s) scoring below {min_score} are in "
                "the file but not listed here; leave them unless you are "
                "reviewing the whole file."
                if excluded
                else ""
            )
        ),
        "findings_to_review": review_items,
        "review_batches": batches,
    }


def _contained(root: str, relative: str) -> bool:
    """``relative`` stays inside ``root`` (a real path) once every symbolic link is resolved."""
    return os.path.commonpath([root, os.path.realpath(os.path.join(root, relative))]) == root


def _tracked(local_path: str, relative: str) -> bool:
    """Git tracks ``relative``, so its committed content can be recovered after it is replaced."""
    from darnit.remediation import git_state

    try:
        if not git_state.is_work_tree(local_path):
            return False
        result = git_state.run_git(local_path, "--literal-pathspecs", "ls-files", "--error-unmatch", "--", relative)
    except OSError:
        return False
    return result.returncode == 0


def _previous_finding_slugs(local_path: str, relative: str) -> set[str]:
    """Slugs named by the committed raw findings file, or an empty set on the first run."""
    if not _tracked(local_path, relative):
        return set()
    from darnit.remediation import git_state

    result = git_state.run_git(local_path, "show", f"HEAD:{relative}")
    if result.returncode != 0:
        return set()
    data = json.loads(result.stdout)
    findings = data.get("findings") if isinstance(data, dict) else None
    if not isinstance(findings, list):
        raise ValueError(f"{relative} does not contain a findings list")
    slugs: set[str] = set()
    for finding in findings:
        query_id = finding.get("query_id") if isinstance(finding, dict) else None
        if not isinstance(query_id, str):
            raise ValueError(f"{relative} contains a finding without a string query_id")
        slug = query_id_to_slug(query_id)
        if slug and slug not in {".", ".."} and "/" not in slug and "\\" not in slug:
            slugs.add(slug)
    return slugs


def _darnit_summary(tree_path: str, relative: str) -> bool:
    """The file at ``relative`` exists and carries darnit's verification prompt block.

    Only the summary carries a marker, so a summary written by darnit is
    what shows that the files next to it are darnit's too (#1367).
    """
    try:
        with open(os.path.join(tree_path, relative), encoding="utf-8", errors="replace") as f:
            return VERIFICATION_PROMPT_OPEN in f.read()
    except OSError:
        return False


def planned_file_change(
    local_path: str,
    relative: str,
    content: str,
    overwrite: bool,
    *,
    read_path: str | None = None,
) -> FileChange:
    """The ``FileChange`` that puts ``content`` at ``relative``, without writing (framework-design 4.2).

    A missing file is created. An existing file is left alone (``already_exists``)
    unless ``overwrite`` is set, git tracks it, and its content differs; the
    executor then still refuses it when it has uncommitted changes.
    """
    active_path = read_path or local_path
    full_path = os.path.join(active_path, relative)
    if not os.path.lexists(full_path):
        return FileChange(path=relative, action="create", content=content)
    if not overwrite or not _tracked(local_path, relative):
        return FileChange(path=relative, action="none", reason="already_exists")
    try:
        with open(full_path, "rb") as f:
            current = f.read()
    except OSError:
        return FileChange(path=relative, action="none", reason="already_exists")
    if current == content.encode("utf-8"):
        return FileChange(path=relative, action="none", reason="already_exists")
    return FileChange(path=relative, action="modify", content=content, before_digest=content_digest(current))


def _changes_evidence(changes: list[FileChange]) -> dict[str, Any]:
    return {
        "file_changes": [c.model_dump(mode="json") for c in changes],
        "files": [c.path for c in changes if c.changes],
    }


def _parse_extra_excludes(raw: Any) -> tuple[str, ...]:
    """Normalize ``extra_excludes`` handler config into a tuple of non-empty directory names."""
    if raw is None:
        return ()
    if isinstance(raw, str):
        stripped = raw.strip()
        return (stripped,) if stripped else ()
    if isinstance(raw, (list, tuple, set)):
        items: list[str] = []
        for item in raw:
            if not isinstance(item, str):
                raise ValueError(f"extra_excludes entries must be strings, got {type(item).__name__}")
            stripped = item.strip()
            if stripped:
                items.append(stripped)
        return tuple(items)
    raise ValueError(f"extra_excludes must be a list of directory names, got {type(raw).__name__}")


def generate_threat_model_handler(
    config: dict[str, Any],
    context: HandlerContext,
) -> HandlerResult:
    """Plan a dynamic STRIDE threat model for remediation (feature 043: never writes).

    Runs the full analysis pipeline (framework detection, asset discovery,
    threat analysis, attack chain detection) and returns the Markdown report
    and its companion files as ``FileChange`` entries in
    ``evidence["file_changes"]``; the remediation executor writes them. Falls
    back to static template content on analysis failure.

    Config fields:
        path: str - Output file path relative to repository root
        overwrite: bool - Replace existing files git tracks (default: false)
        min_score_for_consultation: float - Findings whose score
            (severity * confidence) is below this are not listed for model
            review (default: 2.0, the floor of the MEDIUM
            band, so only LOW findings are left out)
        content: str - Pre-resolved template content (fallback, provided by executor)
        shallow_threshold: int - In-scope file count above which shallow mode activates (default: 500)
        max_findings: int - Maximum number of ranked findings emitted (default: 50)
        extra_excludes: list[str] - Additional directory names to exclude from discovery

    Context fields:
        local_path: str - Repository root path

    Returns:
        HandlerResult with PASS on success, ERROR on unrecoverable failure.
    """
    path = config.get("path", "")
    if not path:
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message="No path specified for threat model generation",
        )
    try:
        path = normalize_repo_path(path)
    except ValueError as e:
        return HandlerResult(status=HandlerResultStatus.ERROR, message=str(e), evidence={"path": path})

    checkout_path = context.local_path
    tree_path = context.scratch_path or checkout_path
    root = os.path.realpath(tree_path)
    full_path = os.path.join(tree_path, path)
    overwrite = bool(config.get("overwrite", False))

    shallow_threshold = int(config.get("shallow_threshold", 500))
    max_findings = int(config.get("max_findings", 50))
    try:
        min_score = float(config.get("min_score_for_consultation", DEFAULT_MIN_SCORE_FOR_CONSULTATION))
        if not math.isfinite(min_score):
            raise ValueError(min_score)
    except (TypeError, ValueError):
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message="min_score_for_consultation must be a number",
            evidence={"path": path},
        )
    try:
        extra_excludes = _parse_extra_excludes(config.get("extra_excludes"))
    except ValueError as e:
        return HandlerResult(status=HandlerResultStatus.ERROR, message=str(e), evidence={"path": path})

    def outside(paths: list[str]) -> HandlerResult | None:
        escaping = [p for p in paths if not _contained(root, p)]
        if not escaping:
            return None
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message=f"Not written: {', '.join(escaping)} resolves outside the repository",
            evidence={"path": path, "file_changes": []},
        )

    if refused := outside([path]):
        return refused

    # Respect overwrite flag — skip-if-exists is the conservative default.
    if os.path.lexists(full_path) and not overwrite:
        return HandlerResult(
            status=HandlerResultStatus.PASS,
            message=f"Threat model already exists: {path}",
            evidence={
                "path": path,
                "action": "skipped",
                "note": ("Pre-existing threat model preserved. Re-run with overwrite=true to regenerate."),
                **_changes_evidence([FileChange(path=path, action="none", reason="already_exists")]),
            },
        )

    # Run the tree-sitter pipeline: discover → rank → group.
    overlay = context.scratch_path if context.scratch_path and context.scratch_path != checkout_path else None
    ts_output = _run_ts_pipeline(
        checkout_path,
        shallow_threshold,
        max_findings,
        extra_excludes=extra_excludes,
        overlay_root=overlay,
    )
    ts_evidence = ts_output.evidence

    if ts_output.result is None:
        # Pipeline failed — fall back to template.
        logger.info(
            "ts_pipeline did not produce results (%s); falling back to template",
            ts_output.failure_reason,
        )
        fallback_content = config.get("content", "")
        if not fallback_content:
            return HandlerResult(
                status=HandlerResultStatus.ERROR,
                message=(f"Tree-sitter pipeline failed ({ts_output.failure_reason}) and no template content available"),
                evidence={
                    "path": path,
                    "error": ts_output.failure_reason or "unknown",
                    **ts_evidence,
                },
            )
        change = planned_file_change(checkout_path, path, fallback_content, overwrite, read_path=tree_path)
        return HandlerResult(
            status=HandlerResultStatus.PASS,
            message=f"Tree-sitter pipeline unavailable - threat model from template: {path}",
            confidence=1.0,
            evidence={
                "path": path,
                "action": "created_from_template",
                "fallback_reason": ts_output.failure_reason,
                **_changes_evidence([change]),
                **ts_evidence,
            },
        )

    # Pipeline succeeded - plan multi-file output.
    result = ts_output.result
    groups = ts_output.groups
    ranked = ts_output.ranked
    options = GeneratorOptions()

    # Compute fingerprints for all findings.
    repo_root = Path(checkout_path)
    for f in ranked:
        if not f.fingerprint:
            fp = compute_fingerprint(f, repo_root)
            # CandidateFinding is frozen, so we need object.__setattr__
            object.__setattr__(f, "fingerprint", fp)

    # Sidecar support: load, match, detect stale.
    sidecar_matches: dict[str, Any] = {}
    sidecar_content: str | None = None
    try:
        sidecar = load_sidecar(Path(tree_path))
    except ValueError as exc:
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message=f"Malformed mitigation sidecar: {exc}",
            evidence={"path": path, "error": str(exc), **ts_evidence},
        )

    if sidecar is not None:
        sidecar_matches = match_findings(ranked, sidecar)
        active_fps = {f.fingerprint for f in ranked if f.fingerprint}
        if detect_stale(sidecar, active_fps):
            sidecar_content = render_sidecar(sidecar)

    # Check for legacy THREAT_MODEL.md at repo root.
    legacy_path = os.path.join(tree_path, "THREAT_MODEL.md")
    migration_note: str | None = None
    is_writing_to_legacy = os.path.abspath(full_path) == os.path.abspath(legacy_path)
    if os.path.exists(legacy_path) and not is_writing_to_legacy:
        logger.warning(
            "Legacy THREAT_MODEL.md detected at repo root; "
            "new canonical location is %s. You may remove the legacy file.",
            path,
        )
        migration_note = (
            "Legacy THREAT_MODEL.md detected at repo root. The new canonical "
            f"location is {path}. You may remove the legacy file."
        )

    # Compute overflow hint for SUMMARY display.
    _, overflow_hint = apply_cap(result.findings, options.top_risks_cap)

    # Derive output directory from the configured path's parent.
    output_dir = posixpath.dirname(path)

    owner = context.owner or None
    repo = context.repo or None

    try:
        contents: dict[str, str] = {
            path: render_summary(
                groups=groups,
                sidecar_matches=sidecar_matches,
                result=result,
                options=options,
                overflow_hint=overflow_hint,
                repo_path=checkout_path,
                cli_families=ts_output.cli_families,
                owner=owner,
                repo=repo,
            ),
            posixpath.join(output_dir, "data-flow.md"): render_data_flow(result=result, options=options),
            posixpath.join(output_dir, "raw-findings.json"): render_raw_json(
                result=result,
                all_findings=ranked,
                sidecar_matches=sidecar_matches,
                repo_path=checkout_path,
                owner=owner,
                repo=repo,
            ),
        }
        # Per-class detail files: findings/<slug>.md
        for group in groups:
            contents[posixpath.join(output_dir, "findings", f"{group.slug}.md")] = render_group_file(
                group=group,
                sidecar_matches=sidecar_matches,
            )
    except Exception as e:  # noqa: BLE001 — renderer bugs must not crash the handler
        logger.warning(
            "Renderer error during multi-file output for %s (error type: %s): %s",
            path,
            type(e).__name__,
            e,
        )
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message=f"Renderer error generating threat model: {e}",
            evidence={
                "path": path,
                "error": str(e),
                "generator": "multi_file_renderers",
                **ts_evidence,
            },
        )

    if refused := outside(list(contents)):
        return refused
    # A file next to the summary is replaced only when the summary already
    # there was written by darnit; otherwise an existing one is someone
    # else's and is left alone (#1367). Read through ``tree_path`` so a
    # preview and the apply see the same files.
    replace_siblings = _darnit_summary(tree_path, path)
    changes = [
        FileChange(path=rel, action="none", reason="already_exists")
        if rel != path and not replace_siblings and os.path.lexists(os.path.join(tree_path, rel))
        else planned_file_change(checkout_path, rel, text, overwrite, read_path=tree_path)
        for rel, text in contents.items()
    ]
    if overwrite and replace_siblings:
        raw_path = posixpath.join(output_dir, "raw-findings.json")
        from darnit.remediation import git_state

        try:
            previous_slugs = _previous_finding_slugs(checkout_path, raw_path)
        except (OSError, ValueError, git_state.GitStateError) as exc:
            return HandlerResult(
                status=HandlerResultStatus.ERROR,
                message=f"Cannot read previous threat model findings: {exc}",
                evidence={"path": path, "error": str(exc), **ts_evidence},
            )
        current_pages = {posixpath.join(output_dir, "findings", f"{group.slug}.md") for group in groups}
        for slug in sorted(previous_slugs):
            relative = posixpath.join(output_dir, "findings", f"{slug}.md")
            if relative in current_pages:
                continue
            if refused := outside([relative]):
                return refused
            full_path = os.path.join(tree_path, relative)
            if not os.path.lexists(full_path):
                continue
            if os.path.islink(full_path):
                changes.append(FileChange(path=relative, action="none", reason="symbolic_link"))
                continue
            if not os.path.isfile(full_path):
                changes.append(FileChange(path=relative, action="none", reason="not_regular_file"))
                continue
            if not _tracked(checkout_path, relative):
                changes.append(FileChange(path=relative, action="none", reason="not_tracked"))
                continue
            try:
                if git_state.has_uncommitted_changes(checkout_path, relative):
                    changes.append(FileChange(path=relative, action="none", reason="user_changes_present"))
                    continue
                with open(full_path, "rb") as page_file:
                    old_content = page_file.read()
            except (OSError, git_state.GitStateError) as exc:
                return HandlerResult(
                    status=HandlerResultStatus.ERROR,
                    message=f"Cannot check stale finding page {relative}: {exc}",
                    evidence={"path": path, "error": str(exc), **ts_evidence},
                )
            changes.append(FileChange(path=relative, action="delete", before_digest=content_digest(old_content)))

    # The generator only sets stale flags in the reviewers' sidecar; it is
    # replaced only on the same terms as any other existing file.
    sidecar_note: str | None = None
    if sidecar_content is not None:
        if _contained(root, SIDECAR_PATH):
            changes.append(
                planned_file_change(checkout_path, SIDECAR_PATH, sidecar_content, overwrite=True, read_path=tree_path)
            )
        else:
            sidecar_note = f"{SIDECAR_PATH} resolves outside the repository; its stale flags were not updated"

    consultation = _build_llm_consultation(ranked, path, min_score)
    return HandlerResult(
        status=HandlerResultStatus.PASS,
        message=(
            f"Multi-file threat model for {path} "
            f"({len(groups)} classes, {len(ranked)} findings) "
            "— calling agent should verify findings per the embedded "
            "verification prompt block"
        ),
        confidence=1.0,
        evidence={
            "path": path,
            "action": "created",
            **_changes_evidence(changes),
            "group_count": len(groups),
            "llm_verification_required": True,
            "llm_consultation": consultation,
            "note": (
                "Multi-file threat model produced by the tree-sitter discovery "
                "pipeline. Summary at the path above; per-class details in "
                "findings/ subdirectory. Review each finding against its code "
                "snippet and remove false positives before committing."
            ),
            "generator": "multi_file_renderers",
            **({"migration_note": migration_note} if migration_note else {}),
            **({"sidecar_note": sidecar_note} if sidecar_note else {}),
            **ts_evidence,
        },
    )


__all__ = [
    "generate_threat_model_handler",
    "planned_file_change",
]
