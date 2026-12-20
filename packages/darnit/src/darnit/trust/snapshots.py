"""Operator-side audit snapshots and delta summaries (#915).

Stores a minimal per-repository, per-framework snapshot (control id, status,
error class, and evidence digest) under the darnit data root, never inside the
audited checkout. Consecutive audits report what changed since the previous
snapshot and what is still blocking without altering any control verdict.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from darnit.core.logging import get_logger
from darnit.core.utils import detect_checkout_identity
from darnit.stores.defaults.platform_paths import user_data_root
from darnit.trust.identity import canonical_identity

logger = get_logger("trust.snapshots")

SCHEMA_VERSION = 1


@dataclass(frozen=True)
class ControlSnapshot:
    control_id: str
    status: str
    error_class: str | None = None
    evidence_digest: str | None = None


@dataclass(frozen=True)
class ControlChange:
    control_id: str
    previous_status: str | None
    current_status: str
    previous_error_class: str | None
    current_error_class: str | None
    evidence_changed: bool


@dataclass(frozen=True)
class AuditDelta:
    changed: tuple[ControlChange, ...]
    failures: tuple[str, ...]
    auth_errors: tuple[str, ...]
    awaiting_confirmation: tuple[str, ...]


def store_path() -> Path:
    """Return the operator-side snapshot store path under the darnit data root."""
    return user_data_root() / "trust" / "audit_snapshots.json"


def _inside(path: Path, checkout: str | Path | None) -> bool:
    if checkout is None:
        return False
    return path.resolve().is_relative_to(Path(checkout).resolve())


def result_error_class(result: Mapping[str, Any]) -> str | None:
    """Extract the environmental error_class from a CheckResult mapping, if any."""
    err = result.get("error")
    raw = result.get("error_class") or (err.get("class") if isinstance(err, Mapping) else None)
    return str(raw) if raw else None


def result_evidence_digest(result: Mapping[str, Any]) -> str | None:
    """Return the existing or derived deterministic evidence digest for a result."""
    candidate = result.get("candidate")
    if isinstance(candidate, Mapping) and candidate.get("evidence_digest"):
        return str(candidate["evidence_digest"])
    direct = result.get("evidence_digest")
    if direct:
        return str(direct)

    payload: dict[str, Any] = {}
    evidence = result.get("evidence")
    if isinstance(evidence, Mapping) and evidence:
        payload["evidence"] = evidence
    assertion = result.get("assertion")
    if isinstance(assertion, Mapping) and assertion:
        payload["assertion"] = {k: assertion.get(k) for k in ("outcome", "origin", "location") if k in assertion}
    if not payload:
        return None
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":")).encode(
        "utf-8"
    )
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def snapshot_repository_key(
    local_path: str | Path,
    *,
    target: str | None = None,
    case_insensitive_hosts: Iterable[str] = (),
    owner: str | None = None,
    repo: str | None = None,
) -> str:
    """Derive a stable repository key without invoking external tools."""
    if target:
        normalized = canonical_identity(target, case_insensitive_hosts)
        if normalized:
            return normalized
        stripped = target.strip()
        if stripped:
            return stripped

    detected = detect_checkout_identity(str(local_path), case_insensitive_hosts)
    if detected is not None:
        return detected.canonical

    if owner and repo:
        return f"{owner}/{repo}"

    return f"checkout:{Path(local_path).resolve()}"


def snapshot_from_results(results: Iterable[Mapping[str, Any]]) -> dict[str, ControlSnapshot]:
    """Build control snapshots from audit result dicts."""
    snapshots: dict[str, ControlSnapshot] = {}
    for result in results:
        control_id = str(result.get("id") or "")
        if not control_id:
            continue
        snapshots[control_id] = ControlSnapshot(
            control_id=control_id,
            status=str(result.get("status") or "UNKNOWN"),
            error_class=result_error_class(result),
            evidence_digest=result_evidence_digest(result),
        )
    return snapshots


def _read_store(checkout: str | Path | None) -> list[dict[str, Any]]:
    path = store_path()
    if _inside(path, checkout) or not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Ignoring unreadable snapshot store %s: %s", path, exc)
        return []
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        return []
    entries = data.get("snapshots")
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, dict)]


def _write_store(path: Path, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    payload = json.dumps(
        {"schema_version": SCHEMA_VERSION, "snapshots": entries},
        indent=2,
        ensure_ascii=False,
    )
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".snapshots-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_snapshot(
    repository: str,
    framework: str,
    *,
    checkout: str | Path | None = None,
) -> dict[str, ControlSnapshot] | None:
    """Return the stored control snapshots for ``repository`` and ``framework``, if present."""
    for entry in _read_store(checkout):
        if entry.get("repository") != repository or entry.get("framework") != framework:
            continue
        raw_controls = entry.get("controls")
        if not isinstance(raw_controls, list):
            return None
        controls: dict[str, ControlSnapshot] = {}
        for item in raw_controls:
            if not isinstance(item, dict):
                continue
            cid = item.get("control_id")
            status = item.get("status")
            if not isinstance(cid, str) or not cid or not isinstance(status, str):
                continue
            err_class = item.get("error_class")
            digest = item.get("evidence_digest")
            controls[cid] = ControlSnapshot(
                control_id=cid,
                status=status,
                error_class=str(err_class) if err_class is not None else None,
                evidence_digest=str(digest) if digest is not None else None,
            )
        return controls
    return None


def save_snapshot(
    repository: str,
    framework: str,
    results: Iterable[Mapping[str, Any]],
    *,
    checkout: str | Path | None = None,
    filtered: bool = False,
) -> dict[str, ControlSnapshot]:
    """Persist the latest snapshot for ``repository`` and ``framework`` outside the checkout."""
    path = store_path()
    if _inside(path, checkout):
        raise ValueError(f"refusing to store audit snapshots at {path}: it is inside the audited repository")

    current = snapshot_from_results(results)
    if filtered:
        previous = load_snapshot(repository, framework, checkout=checkout)
        if previous is not None:
            merged = dict(previous)
            merged.update(current)
            current = merged

    entries = [
        entry
        for entry in _read_store(checkout)
        if not (entry.get("repository") == repository and entry.get("framework") == framework)
    ]
    entries.append(
        {
            "repository": repository,
            "framework": framework,
            "controls": [asdict(snap) for snap in current.values()],
        }
    )
    _write_store(path, entries)
    return current


def compute_audit_delta(
    previous: Mapping[str, ControlSnapshot],
    results: Iterable[Mapping[str, Any]],
) -> AuditDelta:
    """Compare current audit results against an earlier snapshot and classify blockers."""
    result_list = list(results)
    changed: list[ControlChange] = []
    failures: list[str] = []
    auth_errors: list[str] = []
    awaiting_confirmation: list[str] = []

    for result in result_list:
        cid = str(result.get("id") or "")
        if not cid:
            continue
        status = str(result.get("status") or "UNKNOWN")
        err_class = result_error_class(result)
        digest = result_evidence_digest(result)

        prev = previous.get(cid)
        if prev is None:
            changed.append(ControlChange(cid, None, status, None, err_class, evidence_changed=False))
        else:
            ev_changed = prev.evidence_digest != digest
            if prev.status != status or prev.error_class != err_class or ev_changed:
                changed.append(
                    ControlChange(
                        control_id=cid,
                        previous_status=prev.status,
                        current_status=status,
                        previous_error_class=prev.error_class,
                        current_error_class=err_class,
                        evidence_changed=ev_changed,
                    )
                )

        if status == "FAIL":
            failures.append(cid)
        elif status == "ERROR" and err_class == "auth":
            auth_errors.append(cid)
        elif status == "PENDING" and (
            (result.get("pending") or {}).get("kind") == "confirmation" or bool(result.get("candidate"))
        ):
            awaiting_confirmation.append(cid)

    return AuditDelta(
        changed=tuple(changed),
        failures=tuple(failures),
        auth_errors=tuple(auth_errors),
        awaiting_confirmation=tuple(awaiting_confirmation),
    )


def record_and_diff_audit_snapshot(
    local_path: str | Path,
    framework: str,
    results: Iterable[Mapping[str, Any]],
    *,
    target: str | None = None,
    case_insensitive_hosts: Iterable[str] = (),
    owner: str | None = None,
    repo: str | None = None,
    filtered: bool = False,
) -> AuditDelta | None:
    """Compute the delta against any stored snapshot and save the new snapshot.

    Returns ``None`` on a first audit (or when the store is unreadable) so callers
    keep first-run output unchanged. Snapshot write errors are logged and never
    fail the audit.
    """
    result_list = list(results)
    repo_key = snapshot_repository_key(
        local_path,
        target=target,
        case_insensitive_hosts=case_insensitive_hosts,
        owner=owner,
        repo=repo,
    )
    previous = load_snapshot(repo_key, framework, checkout=local_path)
    delta = compute_audit_delta(previous, result_list) if previous is not None else None
    try:
        save_snapshot(repo_key, framework, result_list, checkout=local_path, filtered=filtered)
    except (OSError, ValueError) as exc:
        logger.warning("Failed to write audit snapshot (non-fatal): %s", exc)
    return delta


def _status_label(status: str, error_class: str | None) -> str:
    return f"{status} [{error_class}]" if error_class else status


def _describe_change(change: ControlChange) -> str:
    curr = _status_label(change.current_status, change.current_error_class)
    if change.previous_status is None:
        return f"new ({curr})"
    prev = _status_label(change.previous_status, change.previous_error_class)
    if prev != curr:
        return f"{prev} -> {curr}"
    return f"{curr} (evidence changed)"


def format_audit_delta_text(delta: AuditDelta) -> str:
    """Format the post-audit delta and still-blocking summary for CLI text output."""
    lines = ["--- Changes Since Last Audit ---"]
    if delta.changed:
        for change in delta.changed:
            lines.append(f"  {change.control_id}: {_describe_change(change)}")
    else:
        lines.append("  No control status or evidence changes.")

    lines.append("Still blocking:")
    lines.append(f"  Failures ({len(delta.failures)}): {', '.join(delta.failures) if delta.failures else 'none'}")
    lines.append(
        f"  Auth errors ({len(delta.auth_errors)}): {', '.join(delta.auth_errors) if delta.auth_errors else 'none'}"
    )
    lines.append(
        f"  Candidates awaiting confirmation ({len(delta.awaiting_confirmation)}): "
        f"{', '.join(delta.awaiting_confirmation) if delta.awaiting_confirmation else 'none'}"
    )
    return "\n".join(lines)


def format_audit_delta_markdown(delta: AuditDelta) -> list[str]:
    """Format the post-audit delta and still-blocking summary for Markdown reports."""
    lines = ["## Changes Since Last Audit", ""]
    if delta.changed:
        for change in delta.changed:
            lines.append(f"- **{change.control_id}**: {_describe_change(change)}")
    else:
        lines.append("No control status or evidence changes.")
    lines.extend(["", "### Still Blocking", ""])
    lines.append(f"- **Failures ({len(delta.failures)}):** {', '.join(f'`{cid}`' for cid in delta.failures) or 'none'}")
    lines.append(
        f"- **Auth errors ({len(delta.auth_errors)}):** {', '.join(f'`{cid}`' for cid in delta.auth_errors) or 'none'}"
    )
    lines.append(
        f"- **Candidates awaiting confirmation ({len(delta.awaiting_confirmation)}):** "
        f"{', '.join(f'`{cid}`' for cid in delta.awaiting_confirmation) or 'none'}"
    )
    lines.append("")
    return lines
