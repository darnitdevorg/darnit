"""Gittuf sieve handlers.

These are the functions that run checks and remediation.
Each one receives a config dict and a HandlerContext,
and returns a HandlerResult saying PASS, FAIL, or INCONCLUSIVE.
"""

import subprocess
from collections import Counter
from typing import Any

from darnit.core.executables import program_argv
from darnit.core.logging import get_logger
from darnit.sieve.handler_registry import HandlerContext, HandlerResult, HandlerResultStatus
from darnit_gittuf.setup import FETCH_COMMAND, POLICY, SetupError, initialize, remote_gittuf_refs

logger = get_logger("darnit_gittuf.handlers")


def gittuf_initialized_handler(
    config: dict[str, Any],
    ctx: HandlerContext,
) -> HandlerResult:
    """GT-01.01: is gittuf metadata here, or on origin but not fetched (#1316)?

    A local refs/gittuf/policy is PASS with no network call. Otherwise origin
    is asked, because a plain ``git clone`` does not fetch refs/gittuf/*:
    metadata there is WARN with the fetch command; none there, or no origin,
    is FAIL; a lookup that fails is ERROR. Outside a git repository the step
    is INCONCLUSIVE, as the exec step it replaces was.
    """
    try:
        local = subprocess.run(
            program_argv(["git", "show-ref", "--verify", "--quiet", POLICY], ctx.local_path),
            cwd=ctx.local_path,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError:
        return HandlerResult(
            status=HandlerResultStatus.ERROR, message="git binary not found", error_class="missing_tool"
        )
    except subprocess.TimeoutExpired:
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE, message="git show-ref timed out", error_class="timeout"
        )
    if local.returncode == 0:
        return HandlerResult(
            status=HandlerResultStatus.PASS,
            message=f"{POLICY} exists",
            confidence=1.0,
            evidence={"local_policy_ref": True},
        )
    if local.returncode != 1:  # 128: not a git repository
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message=f"git show-ref exited with unexpected code {local.returncode}: {local.stderr.strip()[:500]}",
            evidence={"exit_code": local.returncode, "stderr": local.stderr.strip()[:1000]},
            error_class="unexpected_exit",
        )

    remote = remote_gittuf_refs(ctx.local_path)
    evidence: dict[str, Any] = {"local_policy_ref": False, "origin": remote.state, "origin_url": remote.url}
    if remote.state == "no_origin":
        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message=f"{POLICY} not found, and there is no origin remote to check",
            confidence=1.0,
            evidence=evidence,
        )
    if remote.state == "none":
        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message=f"{POLICY} not found locally or on origin",
            confidence=1.0,
            evidence=evidence,
        )
    if remote.state == "found":
        evidence["origin_refs"] = remote.refs
        return HandlerResult(
            status=HandlerResultStatus.WARN,
            message=(
                f"origin has gittuf metadata this clone has not fetched ({', '.join(remote.refs)}). "
                f"Fetch it with: {FETCH_COMMAND}"
            ),
            confidence=1.0,
            evidence=evidence,
        )
    evidence["origin_error"] = remote.error
    return HandlerResult(
        status=HandlerResultStatus.ERROR,
        message=f"{POLICY} not found locally, and origin could not be checked: {remote.error}",
        evidence=evidence,
        error_class=remote.error_class,
    )


def gittuf_initialize_handler(
    config: dict[str, Any],
    ctx: HandlerContext,
) -> HandlerResult:
    """Initialize gittuf using the maintainer's confirmed SSH key."""
    try:
        initialize(ctx.local_path, ctx.owner or None, ctx.repo or None)
    except (SetupError, OSError, ValueError, subprocess.SubprocessError) as exc:
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message=f"Initialization stopped: {exc}. Inspect any existing metadata before retrying.",
        )
    return HandlerResult(
        status=HandlerResultStatus.PASS,
        message="Initial gittuf root applied locally. Branch policy remains a maintainer decision.",
    )


def gittuf_verify_policy_handler(
    config: dict[str, Any],
    ctx: HandlerContext,
) -> HandlerResult:
    """Check that the Gittuf policy passes verification.

    Runs: gittuf verify-ref HEAD
    PASS if exit code is 0, FAIL otherwise.
    ERROR (``missing_tool``) if gittuf is not installed.
    """
    try:
        result = subprocess.run(
            program_argv(["gittuf", "verify-ref", "HEAD"], ctx.local_path),
            cwd=ctx.local_path,
            capture_output=True,
            text=True,
            timeout=30,
        )

        if result.returncode == 0:
            return HandlerResult(
                status=HandlerResultStatus.PASS,
                message="Gittuf policy verification passed",
                confidence=1.0,
                evidence={"gittuf_output": result.stdout.strip()},
            )
        else:
            return HandlerResult(
                status=HandlerResultStatus.FAIL,
                message=f"Gittuf policy verification failed: {result.stderr.strip()}",
                confidence=1.0,
                evidence={
                    "gittuf_output": result.stdout.strip(),
                    "gittuf_error": result.stderr.strip(),
                },
            )

    except FileNotFoundError:
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message="gittuf binary not found — cannot verify policy",
            error_class="missing_tool",
        )
    except subprocess.TimeoutExpired:
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message="gittuf verify-ref timed out after 30 seconds",
            confidence=0.0,
        )
    except Exception as e:
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message=f"Unexpected error running gittuf: {e}",
            confidence=0.0,
        )


# git's %G? letters (git-log(1)): G good signature, B bad, U good with unknown
# validity, X good but expired, Y good by an expired key, R good by a revoked
# key, E cannot be checked, N no signature.
_NOT_GOOD = {
    "N": "unsigned",
    "B": "BAD signature",
    "R": "signed by a revoked key",
    "Y": "signed by an expired key",
    "X": "expired signature",
}
_SIGNATURE_HEADERS = ("gpgsig ", "gpgsig-sha256 ")


def _has_signature_header(local_path: str, sha: str) -> bool:
    """Whether commit ``sha`` carries a signature, whatever git could make of it."""
    result = subprocess.run(
        program_argv(["git", "cat-file", "commit", sha], local_path),
        cwd=local_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    headers = result.stdout.split("\n\n", 1)[0]
    return any(line.startswith(_SIGNATURE_HEADERS) for line in headers.splitlines())


def gittuf_commits_signed_handler(
    config: dict[str, Any],
    ctx: HandlerContext,
) -> HandlerResult:
    """Check that the last 5 commits carry good signatures (framework-design section 12).

    Only ``G`` counts as signed. FAIL when a commit is unsigned or its
    signature is bad, revoked or expired. ERROR (``evaluation``) when a
    commit carries a signature this machine cannot check: ``E``, or a
    signature git reports as ``N`` because it is not set up to check it
    (an SSH signature without ``gpg.ssh.allowedSignersFile``, or no
    ``gpg``). INCONCLUSIVE for ``U`` (nothing here says the key is
    trusted) and for no commits. A FAIL outweighs an ERROR, which
    outweighs INCONCLUSIVE.
    """
    try:
        result = subprocess.run(
            program_argv(["git", "log", "--format=%H%x1f%G?%x1f%GK", "-5"], ctx.local_path),
            cwd=ctx.local_path,
            capture_output=True,
            text=True,
            timeout=15,
        )

        if result.returncode != 0:
            return HandlerResult(
                status=HandlerResultStatus.INCONCLUSIVE,
                message="Could not read git log",
                confidence=0.0,
            )

        commits = [line.split("\x1f") for line in result.stdout.splitlines() if line.strip()]
        if not commits:
            return HandlerResult(
                status=HandlerResultStatus.INCONCLUSIVE,
                message="No commits found to check",
                confidence=0.0,
            )

        not_good: Counter[str] = Counter()
        unverifiable: list[str] = []
        unknown_validity: list[str] = []
        for sha, status, _key in commits:
            if status == "G":
                continue
            if status == "U":
                unknown_validity.append(sha)
            elif status == "N" and _has_signature_header(ctx.local_path, sha):
                unverifiable.append(sha)
            elif status in _NOT_GOOD:
                not_good[status] += 1
            else:
                unverifiable.append(sha)

        statuses = Counter(status for _sha, status, _key in commits)
        total = len(commits)
        evidence = {
            "total_checked": total,
            "signed": statuses["G"],
            "unsigned": not_good["N"],
            "bad_signature": not_good["B"],
            "statuses": dict(statuses),
            "unverifiable_commits": unverifiable,
            "unknown_validity_commits": unknown_validity,
        }

        if not_good:
            details_parts = [f"{count} {_NOT_GOOD[status]}" for status, count in not_good.items()]
            if unverifiable:
                details_parts.append(f"{len(unverifiable)} could not be checked on this machine")
            if unknown_validity:
                details_parts.append(f"{len(unknown_validity)} of unknown validity")
            details = ", ".join(details_parts)
            return HandlerResult(
                status=HandlerResultStatus.FAIL,
                message=f"{statuses['G']} of last {total} commits have a good signature: {details}",
                confidence=1.0,
                evidence=evidence,
            )

        if unverifiable:
            git_said = "; ".join(dict.fromkeys(line.strip() for line in result.stderr.splitlines() if line.strip()))
            cause = git_said or "for example, the signing key is not available"
            return HandlerResult(
                status=HandlerResultStatus.ERROR,
                message=(
                    f"{len(unverifiable)} of last {total} commits carry signatures this machine cannot check ({cause})"
                ),
                evidence=evidence,
                error_class="evaluation",
            )

        if unknown_validity:
            return HandlerResult(
                status=HandlerResultStatus.INCONCLUSIVE,
                message=(
                    f"{len(unknown_validity)} of last {total} commits have good signatures of unknown "
                    "validity: nothing on this machine says the signing keys are trusted "
                    "(for SSH signatures, gpg.ssh.allowedSignersFile must list them)"
                ),
                confidence=0.0,
                evidence=evidence,
            )

        return HandlerResult(
            status=HandlerResultStatus.PASS,
            message=f"All {total} recent commits have good signatures",
            confidence=1.0,
            evidence=evidence,
        )

    except FileNotFoundError:
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message="git binary not found",
            error_class="missing_tool",
        )
    except Exception as e:
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message=f"Unexpected error checking commit signatures: {e}",
            confidence=0.0,
        )
