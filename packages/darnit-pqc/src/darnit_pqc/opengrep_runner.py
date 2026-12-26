"""Lightweight Opengrep / Semgrep runner and repository source coverage counter."""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from darnit.core.executables import find_executable, program_argv
from darnit.core.logging import get_logger
from darnit.core.repo_files import within_repository

logger = get_logger("darnit_pqc.opengrep_runner")

# Directories skipped during source-coverage walks (matches common scanner defaults).
SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        ".tox",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "__pycache__",
        "node_modules",
        "vendor",
        "dist",
        "build",
        "target",
        ".next",
        ".nuxt",
        "tests",
        "test",
        "__tests__",
    }
)

TEST_FILE_PATTERNS: tuple[str, ...] = (
    "_test.go",
    "_test.py",
    ".test.js",
    ".test.ts",
    ".test.jsx",
    ".test.tsx",
    ".spec.js",
    ".spec.ts",
    ".spec.jsx",
    ".spec.tsx",
)

# File extension -> canonical language name used in coverage reporting.
SUPPORTED_LANGUAGES: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".go": "go",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "typescript",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".hpp": "cpp",
}

KNOWN_UNSUPPORTED_LANGUAGES: dict[str, str] = {
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".cs": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".scala": "scala",
}


@dataclass(frozen=True)
class OpengrepResult:
    """Outcome of invoking ``opengrep`` or ``semgrep`` against a target checkout.

    ``degraded_reason`` is set only when the scan produced no usable result.
    A file the scanner could not fully parse is listed in ``files_with_errors``;
    findings from the other files, and from the rest of that file, are kept.
    """

    available: bool
    findings: list[dict[str, Any]] = field(default_factory=list)
    rule_errors: list[dict[str, Any]] = field(default_factory=list)
    files_with_errors: tuple[str, ...] = ()
    paths_scanned: tuple[str, ...] = ()
    degraded_reason: str | None = None
    error_class: str | None = None
    binary_used: str | None = None
    version: str | None = None
    scan_duration_s: float | None = None


@dataclass(frozen=True)
class SourceCoverage:
    """First-party source language counts across a repository."""

    files_by_language: dict[str, int]
    supported_files: int
    total_source_files: int
    languages_detected: tuple[str, ...]
    languages_supported: tuple[str, ...]
    skipped_symlinks: int = 0
    supported_paths: frozenset[str] = frozenset()


def _detect_binary(repo_root: Path) -> tuple[str, str] | None:
    """Return ``(path, name)`` of the scanner, never one inside the scanned repository."""
    for candidate in ("opengrep", "semgrep"):
        path = find_executable(candidate, repo_root)
        if path:
            return path, candidate
    return None


def _capture_version(binary_path: str, repo_root: Path) -> str | None:
    try:
        proc = subprocess.run(
            program_argv([binary_path, "--version"], repo_root),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except (subprocess.TimeoutExpired, OSError):
        pass
    return None


def collect_source_coverage(root: Path) -> SourceCoverage:
    """Count recognized first-party source files inside ``root`` without escaping symlinks."""
    resolved_root = root.resolve()
    counts: dict[str, int] = {}
    supported_paths: set[str] = set()
    total_source_files = 0
    skipped_symlinks = 0

    for current_dir, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        kept_dirs: list[str] = []
        for dirname in dirnames:
            if dirname in SKIP_DIRS:
                continue
            candidate_dir = Path(current_dir) / dirname
            if candidate_dir.is_symlink() or not within_repository(resolved_root, candidate_dir):
                skipped_symlinks += 1
                continue
            kept_dirs.append(dirname)
        dirnames[:] = sorted(kept_dirs)

        for filename in sorted(filenames):
            lower_name = filename.lower()
            if lower_name.endswith(TEST_FILE_PATTERNS):
                continue
            candidate = Path(current_dir) / filename
            if candidate.is_symlink() or not within_repository(resolved_root, candidate):
                skipped_symlinks += 1
                continue
            ext = candidate.suffix.lower()
            if ext in SUPPORTED_LANGUAGES:
                lang = SUPPORTED_LANGUAGES[ext]
                counts[lang] = counts.get(lang, 0) + 1
                supported_paths.add(candidate.relative_to(resolved_root).as_posix())
                total_source_files += 1
            elif ext in KNOWN_UNSUPPORTED_LANGUAGES:
                lang = KNOWN_UNSUPPORTED_LANGUAGES[ext]
                counts[lang] = counts.get(lang, 0) + 1
                total_source_files += 1

    detected = tuple(sorted(counts))
    supported_langs = tuple(sorted({lang for lang in counts if lang in SUPPORTED_LANGUAGES.values()}))
    return SourceCoverage(
        files_by_language=dict(sorted(counts.items())),
        supported_files=len(supported_paths),
        total_source_files=total_source_files,
        languages_detected=detected,
        languages_supported=supported_langs,
        skipped_symlinks=skipped_symlinks,
        supported_paths=frozenset(supported_paths),
    )


def run_opengrep(
    target: Path,
    rules_dir: Path,
    timeout_s: int = 120,
) -> OpengrepResult:
    """Run ``opengrep`` (or ``semgrep`` fallback) with ``rules_dir`` on ``target``."""
    detected = _detect_binary(target)
    if detected is None:
        return OpengrepResult(
            available=False,
            error_class="missing_tool",
            degraded_reason="opengrep/semgrep binary not installed on PATH",
        )

    binary_path, binary_name = detected
    version = _capture_version(binary_path, target)

    if not rules_dir.is_dir():
        return OpengrepResult(
            available=True,
            binary_used=binary_name,
            version=version,
            degraded_reason=f"rules directory not found: {rules_dir}",
            error_class="not_found",
        )

    argv = [
        binary_path,
        "scan",
        "--json",
        "--quiet",
        # A comment in the audited repository must not hide a finding.
        "--disable-nosem",
    ]
    if binary_name == "semgrep":
        argv.append("--disable-version-check")
    argv.extend(
        [
            "--timeout",
            "10",
            "--timeout-threshold",
            "3",
            "--config",
            str(rules_dir),
            str(target),
        ]
    )
    env = {**os.environ, "SEMGREP_SEND_METRICS": "off"}

    start = time.perf_counter()
    try:
        proc = subprocess.run(
            program_argv(argv, target),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return OpengrepResult(
            available=True,
            binary_used=binary_name,
            version=version,
            degraded_reason=f"{binary_name} timed out after {timeout_s}s",
            error_class="timeout",
            scan_duration_s=time.perf_counter() - start,
        )
    except OSError as exc:
        return OpengrepResult(
            available=True,
            binary_used=binary_name,
            version=version,
            degraded_reason=f"{binary_name} failed to start: {exc}",
            error_class="missing_tool" if isinstance(exc, FileNotFoundError) else "unavailable",
        )

    duration = time.perf_counter() - start
    if proc.returncode not in (0, 1):
        stderr_snippet = (proc.stderr or "").strip()[:500]
        return OpengrepResult(
            available=True,
            binary_used=binary_name,
            version=version,
            degraded_reason=f"{binary_name} exited {proc.returncode}: {stderr_snippet}",
            error_class="unexpected_exit",
            scan_duration_s=duration,
        )

    try:
        data = json.loads(proc.stdout)
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
    except ValueError as exc:
        return OpengrepResult(
            available=True,
            binary_used=binary_name,
            version=version,
            degraded_reason=f"malformed JSON from {binary_name}: {exc}",
            error_class="crashed",
            scan_duration_s=duration,
        )

    findings = data.get("results", []) or []
    scanned = tuple((data.get("paths") or {}).get("scanned", []) or [])

    rule_errors: list[dict[str, Any]] = []
    files_with_errors: set[str] = set()
    for err in data.get("errors", []) or []:
        if err.get("path"):
            files_with_errors.add(str(err["path"]))
        else:
            rule_errors.append(err)
        logger.warning(
            "%s reported type=%s msg=%s",
            binary_name,
            err.get("type"),
            err.get("long_msg") or err.get("message"),
        )

    return OpengrepResult(
        available=True,
        findings=findings,
        rule_errors=rule_errors,
        files_with_errors=tuple(sorted(files_with_errors)),
        paths_scanned=scanned,
        binary_used=binary_name,
        version=version,
        scan_duration_s=duration,
    )
