"""The ``github_workflows_present`` (#584) and ``zizmor_audit`` (#929) sieve handlers.

``github_workflows_present`` is the first step of the controls that audit
GitHub Actions workflow files (``OSPS-BR-01.01``, ``OSPS-AC-04.02``). Without
workflow files their commands have nothing to read: zizmor exits 3, which an
``exec`` step reports as ``unexpected_exit``. This step says what happened
instead, before zizmor runs.

* WARN when ``.github/workflows/`` holds no auditable ``.yml`` or ``.yaml``
  file inside the repository. The step type's ceiling is ``{fail}``, so the
  WARN concludes the control with this message and no error class, and no later
  step runs.
* With ``actions = true``, an action definition (``action.yml`` or
  ``action.yaml``) anywhere in the repository outside ``.git`` also counts as
  something to audit, for a control whose zizmor audit reads actions as well
  as workflows (``template-injection``).
* INCONCLUSIVE otherwise: the files are evidence and evaluation continues
  with the control's other steps.

``zizmor_audit`` enumerates tracked and unignored workflow files (plus action
definitions when ``actions = true``) inside the repository and runs ``zizmor``
with ``--no-config --no-ignores -- <files>`` so repository configuration,
inline ignore comments, and ``.gitignore`` rules on committed files cannot
suppress findings.

Neither ``github_workflows_present`` nor ``zizmor_audit`` alters the repository.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from dataclasses import dataclass
from typing import Any

from darnit.core.error_class import ErrorClass
from darnit.core.repo_files import escaping_entry, within_repository
from darnit.remediation import git_state
from darnit.sieve import builtin_handlers
from darnit.sieve.handler_registry import HandlerContext, HandlerResult, HandlerResultStatus

WORKFLOWS_DIR = ".github/workflows"
WORKFLOW_SUFFIXES = (".yml", ".yaml")
ACTION_FILE_NAMES = ("action.yml", "action.yaml")
_EVIDENCE_LIMIT = 20
_EXEC_PLACEHOLDERS = ("$OWNER", "$REPO", "$BRANCH", "$PATH")

NO_WORKFLOWS_MESSAGE = (
    "No GitHub Actions workflow files (.github/workflows/*.yml or *.yaml) were found, "
    "so there is nothing to audit. If this project does not use GitHub Actions, "
    "confirm ci_provider to mark this control not applicable."
)
NO_WORKFLOWS_OR_ACTIONS_MESSAGE = (
    "No GitHub Actions workflow files (.github/workflows/*.yml or *.yaml) or action "
    "definitions (action.yml or action.yaml) were found, so there is nothing to audit. "
    "If this project does not use GitHub Actions, confirm ci_provider to mark this "
    "control not applicable."
)


class WorkflowCollectionError(RuntimeError):
    """Enumerating workflow or action inputs inside the repository failed."""

    def __init__(self, message: str, *, error_class: ErrorClass = "unexpected_exit") -> None:
        super().__init__(message)
        self.error_class: ErrorClass = error_class


@dataclass(frozen=True)
class CollectedWorkflowInputs:
    """Repository-relative workflow and action paths selected for auditing."""

    workflows: list[str]
    actions: list[str]
    skipped: list[str]


def _git_metadata_stat(path: str) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise WorkflowCollectionError(f"Could not inspect Git metadata at {path}: {e}") from e


def _has_git_marker(root: str) -> bool:
    """True when ``root/.git`` looks like an actual git dir/file/link rather than a dummy directory."""
    dot_git = os.path.join(root, ".git")
    marker = _git_metadata_stat(dot_git)
    if marker is None:
        return False
    if not stat.S_ISDIR(marker.st_mode):
        return True
    return any(_git_metadata_stat(os.path.join(dot_git, name)) is not None for name in ("HEAD", "config"))


def _is_git_work_tree(root: str) -> bool:
    """True when ``root`` is inside a git work tree; raises on broken git state."""
    if not os.path.isdir(root):
        return False
    try:
        result = git_state.run_git(root, "-c", "core.fsmonitor=", "rev-parse", "--is-inside-work-tree")
    except FileNotFoundError as e:
        if _has_git_marker(root):
            raise WorkflowCollectionError(
                f"git is required to inspect this repository: {e}",
                error_class="missing_tool",
            ) from e
        return False
    except (OSError, ValueError) as e:
        raise WorkflowCollectionError(f"Could not inspect git work tree: {e}") from e

    if result.returncode == 0:
        inside = bool(result.stdout.strip() == "true")
        if inside and os.path.lexists(os.path.join(root, ".git")):
            try:
                top = git_state.run_git(root, "-c", "core.fsmonitor=", "rev-parse", "--show-toplevel")
            except (OSError, ValueError) as e:
                raise WorkflowCollectionError(f"Could not verify git repository root: {e}") from e
            if top.returncode != 0:
                stderr = (top.stderr or "").strip()
                raise WorkflowCollectionError(f"git rev-parse --show-toplevel failed: {stderr or top.returncode}")
            if os.path.realpath(top.stdout.strip()) != os.path.realpath(root):
                raise WorkflowCollectionError("git work tree root does not match audited repository root")
        return inside

    stderr = (result.stderr or "").strip()
    if "not a git repository" in stderr.lower() and not _has_git_marker(root):
        return False
    raise WorkflowCollectionError(f"git rev-parse failed (exit {result.returncode}): {stderr or result.returncode}")


def _list_git_paths(root: str) -> list[str]:
    """All tracked (even if gitignored) and untracked non-ignored paths under ``root``."""
    try:
        # Text mode translates newlines, including carriage returns inside Git filenames.
        result = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-c",
                "core.fsmonitor=",
                "--literal-pathspecs",
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            cwd=root,
            capture_output=True,
        )
        if result.returncode == 0:
            return [os.fsdecode(entry) for entry in result.stdout.split(b"\0") if entry]
    except (OSError, ValueError) as e:
        raise WorkflowCollectionError(f"Could not run git ls-files: {e}") from e

    stderr = result.stderr.decode("utf-8", errors="replace").strip()
    raise WorkflowCollectionError(f"git ls-files failed (exit {result.returncode}): {stderr or result.returncode}")


def _list_filesystem_workflows(root: str, skipped: list[str]) -> list[str]:
    directory = os.path.join(root, *WORKFLOWS_DIR.split("/"))
    if os.path.lexists(directory) and not within_repository(root, directory):
        entry = escaping_entry(root, directory)
        if entry not in skipped:
            skipped.append(entry)
        return []
    try:
        names = sorted(entry.name for entry in os.scandir(directory))
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError as e:
        raise WorkflowCollectionError(f"Could not list {WORKFLOWS_DIR}/: {e}") from e
    return [f"{WORKFLOWS_DIR}/{name}" for name in names]


def _list_filesystem_actions(root: str) -> list[str]:
    if not os.path.isdir(root):
        return []

    def _raise_walk_error(err: OSError) -> None:
        raise WorkflowCollectionError(f"Could not traverse repository for action definitions: {err}") from err

    actions: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=_raise_walk_error):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if name.lower() in ACTION_FILE_NAMES:
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, root)
                actions.append(rel.replace(os.sep, "/") if os.sep != "/" else rel)
    return actions


def collect_workflow_inputs(root: str, *, include_actions: bool = False) -> CollectedWorkflowInputs:
    """Enumerate auditable workflow (and optional action) files inside ``root``.

    Inside a git work tree, reads ``git ls-files -z --cached --others
    --exclude-standard`` with ``core.fsmonitor=`` so committed files listed
    in ``.gitignore`` are included while untracked ignored files are skipped.
    Outside a git work tree, scans ``.github/workflows/`` (and walks the tree
    for ``action.yml``/``action.yaml`` when ``include_actions=True``).

    Every candidate is filtered to stay inside ``root`` via
    :func:`within_repository` and must exist as a regular file on disk.
    """
    skipped: list[str] = []
    if _is_git_work_tree(root):
        candidates = _list_git_paths(root)
    else:
        candidates = _list_filesystem_workflows(root, skipped)
        if include_actions:
            candidates.extend(_list_filesystem_actions(root))

    workflows: set[str] = set()
    actions: set[str] = set()

    for raw in candidates:
        rel_posix = (raw.replace(os.sep, "/") if os.sep != "/" else raw).removeprefix("./")
        parts = [part for part in rel_posix.split("/") if part]
        if not parts or ".git" in parts:
            continue

        # A symlinked .github or .github/workflows directory escaping the repo
        # appears in git ls-files as a directory-level entry rather than its children.
        if parts in ([".github"], [".github", "workflows"]):
            dir_path = os.path.join(root, *parts)
            if not within_repository(root, dir_path):
                entry = escaping_entry(root, dir_path)
                if entry not in skipped:
                    skipped.append(entry)
            continue

        is_workflow = (
            len(parts) == 3
            and parts[0] == ".github"
            and parts[1] == "workflows"
            and parts[2].lower().endswith(WORKFLOW_SUFFIXES)
        )
        is_action = include_actions and parts[-1].lower() in ACTION_FILE_NAMES
        if not is_workflow and not is_action:
            continue

        full_path = os.path.join(root, *parts)
        if not within_repository(root, full_path):
            entry = escaping_entry(root, full_path)
            if entry not in skipped:
                skipped.append(entry)
            continue
        try:
            mode = os.stat(full_path).st_mode
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as e:
            raise WorkflowCollectionError(f"Could not inspect workflow or action {rel_posix}: {e}") from e
        if not stat.S_ISREG(mode):
            continue

        normalized = "/".join(parts)
        if is_workflow:
            workflows.add(normalized)
        elif is_action:
            actions.add(normalized)

    return CollectedWorkflowInputs(
        workflows=sorted(workflows),
        actions=sorted(actions),
        skipped=skipped,
    )


def github_workflows_present_handler(config: dict[str, Any], context: HandlerContext) -> HandlerResult:
    """WARN when the repository has nothing for the control to audit, else INCONCLUSIVE."""
    include_actions = config.get("actions") is True
    try:
        workflow_inputs = collect_workflow_inputs(context.local_path, include_actions=False)
    except WorkflowCollectionError as e:
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message=str(e),
            evidence={"workflows_dir": WORKFLOWS_DIR},
        )

    found = workflow_inputs.workflows
    skipped = list(workflow_inputs.skipped)
    evidence: dict[str, Any] = {"workflows_dir": WORKFLOWS_DIR, "workflow_files": found[:_EVIDENCE_LIMIT]}
    if found:
        if skipped:
            evidence["skipped_outside_repository"] = skipped
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message=f"GitHub Actions workflow files found: {len(found)}",
            evidence=evidence,
        )

    action_files: list[str] = []
    if include_actions:
        try:
            action_inputs = collect_workflow_inputs(context.local_path, include_actions=True)
        except WorkflowCollectionError as e:
            return HandlerResult(
                status=HandlerResultStatus.INCONCLUSIVE,
                message=str(e),
                evidence={"workflows_dir": WORKFLOWS_DIR},
            )
        action_files = action_inputs.actions
        for entry in action_inputs.skipped:
            if entry not in skipped:
                skipped.append(entry)

    if skipped:
        evidence["skipped_outside_repository"] = skipped
    if action_files:
        evidence["action_files"] = [action_files[0]]
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message=f"No GitHub Actions workflow files; action definition found: {action_files[0]}",
            evidence=evidence,
        )
    return HandlerResult(
        status=HandlerResultStatus.WARN,
        message=NO_WORKFLOWS_OR_ACTIONS_MESSAGE if include_actions else NO_WORKFLOWS_MESSAGE,
        confidence=1.0,
        evidence=evidence,
    )


def _sanitized_zizmor_env(env_extra: dict[str, str]) -> dict[str, str]:
    """Build child env with ``ZIZMOR_CONFIG`` removed and empty tokens dropped."""
    env = os.environ.copy()
    env.update(env_extra)
    env.pop("ZIZMOR_CONFIG", None)
    builtin_handlers._drop_empty_github_tokens(env)
    if env.get("ZIZMOR_GITHUB_TOKEN") == "":
        del env["ZIZMOR_GITHUB_TOKEN"]
    return env


def _run_literal_exec(command: list[str], config: dict[str, Any], context: HandlerContext) -> HandlerResult:
    """Run ``command`` literally via ``builtin_handlers.subprocess.run`` without variable substitution.

    Used when a discovered filename contains one of ``exec_handler``'s
    substitution tokens (``$OWNER``, ``$REPO``, ``$BRANCH``, ``$PATH``),
    non-ASCII characters (forcing UTF-8 decoding on Windows), or when
    the environment carries ``ZIZMOR_CONFIG`` / an empty
    ``ZIZMOR_GITHUB_TOKEN`` that would break ``zizmor --no-config``.
    """
    pass_exit_codes = config.get("pass_exit_codes", [0])
    fail_exit_codes = config.get("fail_exit_codes")
    timeout = config.get("timeout", 300)
    env_extra = config.get("env", {})
    cwd = config.get("cwd", context.local_path)
    env = _sanitized_zizmor_env(env_extra)

    try:
        proc = builtin_handlers.subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=cwd,
            env=env,
        )
    except subprocess.TimeoutExpired:
        message = f"Command timed out after {timeout}s: {command[0]}"
        builtin_handlers._log_environmental_failure(context.control_id, "zizmor_audit", "timeout", message)
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message=message,
            evidence={"command": command, "timeout": timeout},
            error_class="timeout",
        )
    except FileNotFoundError:
        message = f"Command not found: {command[0]}"
        builtin_handlers._log_environmental_failure(context.control_id, "zizmor_audit", "missing_tool", message)
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message=message,
            evidence={"command": command},
            error_class="missing_tool",
        )
    except OSError as e:
        message = f"Could not launch {command[0]}: {e}"
        builtin_handlers._log_environmental_failure(context.control_id, "zizmor_audit", "crashed", message)
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message=message,
            evidence={"command": command},
            error_class="crashed",
        )

    evidence: dict[str, Any] = {
        "command": command,
        "exit_code": proc.returncode,
        "stdout": proc.stdout[:2000] if proc.stdout else "",
        "stderr": proc.stderr[:2000] if proc.stderr else "",
    }
    if config.get("output_format", "text") == "json" and proc.stdout:
        try:
            evidence["json"] = json.loads(proc.stdout)
        except (json.JSONDecodeError, ValueError):
            pass

    if proc.returncode in pass_exit_codes:
        return HandlerResult(
            status=HandlerResultStatus.PASS,
            message=f"Command passed (exit code {proc.returncode})",
            confidence=1.0,
            evidence=evidence,
        )
    if fail_exit_codes and proc.returncode in fail_exit_codes:
        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message=f"Command failed (exit code {proc.returncode})",
            confidence=1.0,
            evidence=evidence,
        )

    error_class = builtin_handlers._classify_exec_failure(evidence["stderr"], proc.returncode, command[0])
    excerpt = builtin_handlers._excerpt(evidence["stderr"]) or "(no stderr)"
    message = (
        f"Command exited with unexpected code {proc.returncode}: "
        f"{builtin_handlers._excerpt(' '.join(command))}; stderr: {excerpt}"
    )
    builtin_handlers._log_environmental_failure(context.control_id, "zizmor_audit", error_class, message)
    status = HandlerResultStatus.ERROR if error_class == "usage" else HandlerResultStatus.INCONCLUSIVE
    return HandlerResult(
        status=status,
        message=message,
        evidence=evidence,
        error_class=error_class,
    )


def _attach_skipped(result: HandlerResult, skipped: list[str]) -> HandlerResult:
    if skipped and "skipped_outside_repository" not in result.evidence:
        result.evidence["skipped_outside_repository"] = skipped
    return result


def zizmor_audit_handler(config: dict[str, Any], context: HandlerContext) -> HandlerResult:
    """Audit repository workflow and action inputs with zizmor ignoring repo suppressions (#929)."""
    include_actions = config.get("actions") is True
    try:
        collected = collect_workflow_inputs(context.local_path, include_actions=include_actions)
    except WorkflowCollectionError as e:
        message = f"Could not enumerate workflow inputs for zizmor: {e}"
        builtin_handlers._log_environmental_failure(context.control_id, "zizmor_audit", e.error_class, message)
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message=message,
            error_class=e.error_class,
            evidence={"workflows_dir": WORKFLOWS_DIR},
        )

    targets = [*collected.workflows, *collected.actions]
    if not targets:
        return _attach_skipped(
            HandlerResult(
                status=HandlerResultStatus.INCONCLUSIVE,
                message="No auditable workflow or action files were found",
                error_class="unexpected_exit",
            ),
            collected.skipped,
        )

    base_cmd = ["zizmor", "--format", "json", "--offline", "--no-config", "--no-ignores"]
    env_extra = config.get("env", {})
    needs_env_sanitization = (
        "ZIZMOR_CONFIG" in os.environ
        or "ZIZMOR_CONFIG" in env_extra
        or os.environ.get("ZIZMOR_GITHUB_TOKEN") == ""
        or env_extra.get("ZIZMOR_GITHUB_TOKEN") == ""
    )

    command = [*base_cmd, "--", *targets]
    has_placeholder = any(var in target for target in targets for var in _EXEC_PLACEHOLDERS)
    has_non_ascii = any(not target.isascii() for target in targets)
    if has_placeholder or needs_env_sanitization or has_non_ascii:
        result = _run_literal_exec(command, config, context)
    else:
        result = builtin_handlers.exec_handler({**config, "command": command}, context)
    return _attach_skipped(result, collected.skipped)


__all__ = [
    "CollectedWorkflowInputs",
    "NO_WORKFLOWS_MESSAGE",
    "NO_WORKFLOWS_OR_ACTIONS_MESSAGE",
    "WorkflowCollectionError",
    "collect_workflow_inputs",
    "github_workflows_present_handler",
    "zizmor_audit_handler",
]
