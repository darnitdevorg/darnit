"""Reproducibility sieve handlers.

Each function checks one specific aspect of build reproducibility.
They are deliberately conservative — when in doubt, return INCONCLUSIVE
rather than falsely passing or failing.
"""

import re
import tomllib
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal

from darnit.core.logging import get_logger
from darnit.core.repo_files import read_repository_text, within_repository
from darnit.sieve.handler_registry import HandlerContext, HandlerResult, HandlerResultStatus

from .rerun import failed, verify_commit_runs
from .utils import head_commit
from .witness_attestation import WitnessCheckResult, check_witness_attestation

logger = get_logger("darnit_amber.handlers")


_MAX_EVIDENCE_EXAMPLES = 10


def _iter_evidence_files(path: Path, patterns: tuple[str, ...]) -> list[Path]:
    """Find evidence at the root and two directory levels below it."""
    results: list[Path] = []

    def _find(directory: Path, depth: int) -> None:
        for entry in sorted(directory.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or entry.name in _SKIP_DIRS or entry.name in {"docs", "examples"}:
                continue
            if entry.is_file() and any(entry.match(pattern) for pattern in patterns):
                results.append(entry)
            if depth < 2 and entry.is_dir() and not entry.name.startswith("."):
                _find(entry, depth + 1)

    _find(path, 0)
    return results


def _table(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _poetry_declares_dependencies(poetry: dict[str, Any]) -> bool:
    """Whether ``[tool.poetry]`` names a package other than the ``python`` version constraint."""
    groups = [_table(group) for group in _table(poetry.get("group")).values()]
    tables = [poetry.get("dependencies"), poetry.get("dev-dependencies"), *(g.get("dependencies") for g in groups)]
    return any(name.lower() != "python" for table in tables for name in _table(table))


def _pyproject_declares_dependencies(root: Path, path: Path) -> bool:
    try:
        data = tomllib.loads(read_repository_text(root, path))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return True

    project = _table(data.get("project"))
    return bool(
        project.get("dependencies")
        or project.get("optional-dependencies")
        or "dependencies" in project.get("dynamic", [])
        or any(_table(data.get("dependency-groups")).values())
        or _poetry_declares_dependencies(_table(_table(data.get("tool")).get("poetry")))
    )


def _inspect_requirements(root: Path, path: Path) -> tuple[Any, str | None]:
    """Read and classify a requirements.txt.

    Returns ``(report, unreadable_reason)``. Exactly one is meaningful. The
    classifier is deliberately NOT called when the file cannot be read or
    decoded -- "we read it and it is unpinned" and "we could not read it" are
    different claims and must stay distinguishable (FR-007).
    """
    from .requirements_pins import classify

    try:
        text = read_repository_text(root, path)
    except UnicodeDecodeError as exc:
        return None, f"not valid UTF-8 ({exc.reason})"
    except OSError as exc:
        return None, f"could not be read ({exc.strerror or type(exc).__name__})"
    return classify(text), None


def _uncommitted_files(path: Path, present: list[str]) -> dict[str, str]:
    """Files in ``present`` that git does not track, each with why (#1361).

    A clone of the repository does not get them, so they pin nothing. Empty
    when git cannot tell: ``path`` is not in a work tree, git is not found, or a
    git command fails. Every file that exists then counts, as before.
    """
    from darnit.remediation import git_state

    if not present:
        return {}
    try:
        if not git_state.is_work_tree(path):
            return {}
        listed = git_state.run_git(path, "--literal-pathspecs", "ls-files", "-z", "--", *present)
        if listed.returncode != 0:
            return {}
        tracked = set(listed.stdout.split("\0"))
        return {
            name: "ignored by git" if git_state.is_ignored(path, name) else "not tracked by git"
            for name in present
            if name not in tracked
        }
    except (OSError, git_state.GitStateError):
        return {}


def _sample(items: list[str]) -> list[str]:
    """Cap enumerated evidence so a 400-requirement file stays readable."""
    return items[:_MAX_EVIDENCE_EXAMPLES]


def repro_deps_pinned_handler(
    config: dict[str, Any],
    ctx: HandlerContext,
) -> HandlerResult:
    """Check that dependencies are pinned to exact versions.

    A lock file is the strongest signal and short-circuits everything else.
    Failing that, every discovered requirements file is READ rather than merely noticed
    (feature 037, issue #429): a file pinned with hashes passes, one pinned
    with `==` alone decides nothing because its transitive dependencies still
    float (feature 044: a WARN would conclude the control under `{fail}` and
    keep the signal from the later steps), and one with open ranges fails
    naming an offender. One that cannot be read decides nothing (feature 044).

    Every other loose manifest is still judged by presence alone; extending
    content inspection to them needs ecosystem-specific handling and is out of
    scope here.
    """
    path = Path(ctx.local_path)

    # Lock files - strong signal that deps are pinned
    lock_files = {
        "uv.lock": "uv (Python)",
        "poetry.lock": "Poetry (Python)",
        "Pipfile.lock": "Pipenv (Python)",
        "pdm.lock": "PDM (Python)",
        "pylock.toml": "pylock (Python)",
        "conda-lock.yml": "conda-lock",
        "package-lock.json": "npm (Node)",
        "npm-shrinkwrap.json": "npm (Node)",
        "yarn.lock": "Yarn (Node)",
        "pnpm-lock.yaml": "pnpm (Node)",
        "bun.lock": "Bun (Node)",
        "bun.lockb": "Bun (Node)",
        "Cargo.lock": "Cargo (Rust)",
        "go.sum": "Go modules",
        "Gemfile.lock": "Bundler (Ruby)",
        "composer.lock": "Composer (PHP)",
        "pubspec.lock": "Pub (Dart/Flutter)",
        "mix.lock": "Mix (Elixir)",
        "Package.resolved": "Swift Package Manager",
        "gradle.lockfile": "Gradle (JVM)",
        "packages.lock.json": "NuGet (.NET)",
    }

    # Loose manifests without lock files - weak signal
    loose_manifests = {
        "requirements.txt": "pip requirements",
        "setup.py": "setuptools",
        "pyproject.toml": "pyproject (Python)",
        "Pipfile": "Pipenv (Python)",
        "environment.yml": "conda environment",
        "environment.yaml": "conda environment",
        "package.json": "npm package",
        "Cargo.toml": "Cargo manifest",
        "go.mod": "Go module",
        "Gemfile": "Bundler (Ruby)",
        "composer.json": "Composer (PHP)",
        "pubspec.yaml": "Pub (Dart/Flutter)",
        "mix.exs": "Mix (Elixir)",
        "Package.swift": "Swift Package Manager",
        "pom.xml": "Maven (Java)",
        "build.gradle": "Gradle (JVM)",
        "build.gradle.kts": "Gradle (Kotlin DSL)",
    }

    present_locks = [filename for filename in lock_files if (path / filename).exists()]
    uncommitted_locks = _uncommitted_files(path, present_locks)
    found_locks = [f"{name} ({lock_files[name]})" for name in present_locks if name not in uncommitted_locks]
    # An uncommitted lock file does not short-circuit; whatever decides says it is there.
    lock_note = "".join(f"; {name} exists but is not committed ({why})" for name, why in uncommitted_locks.items())

    found_loose = []
    for filename, label in loose_manifests.items():
        candidate = path / filename
        if not candidate.exists():
            continue
        if filename == "pyproject.toml" and not _pyproject_declares_dependencies(path, candidate):
            continue
        found_loose.append(f"{filename} ({label})")
    evidence: dict[str, Any] = {
        "lock_files_found": found_locks,
        "loose_manifests_found": found_loose,
    }
    if uncommitted_locks:
        evidence["uncommitted_lock_files"] = [f"{name} ({why})" for name, why in uncommitted_locks.items()]

    if found_locks:
        # Unchanged, deliberately: a lock file is judged first and its
        # contents are never consulted (FR-001). This path must stay
        # byte-identical across feature 037 (SC-004).
        return HandlerResult(
            status=HandlerResultStatus.PASS,
            message=f"Lock file(s) found: {', '.join(found_locks)}",
            confidence=0.8,  # a lock file proves deps were pinned once, not that it is current
            evidence=evidence,
        )

    try:
        requirements_files = _iter_evidence_files(path, ("*requirements*.txt", "requirements/*.txt"))
    except OSError as exc:
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message=f"Could not search dependency files: {exc}",
            confidence=0.0,
        )
    for candidate in requirements_files:
        filename = candidate.relative_to(path).as_posix()
        if filename != "requirements.txt":
            found_loose.append(f"{filename} (pip requirements)")

    not_inspectable: str | None = None
    if requirements_files:
        from .requirements_pins import FileClassification

        # ALL requirements files must be fully pinned; any unpinned file wins.
        # The lock-file early return above deliberately remains the exception.
        priority = {
            FileClassification.UNPINNED: 0,
            FileClassification.NOT_INSPECTABLE: 1,
            FileClassification.VERSION_PINNED: 2,
            FileClassification.HASH_PINNED: 3,
            FileClassification.NO_REQUIREMENTS: 4,
        }
        inspected = [(candidate, *_inspect_requirements(path, candidate)) for candidate in requirements_files]
        requirements, report, unreadable = min(
            inspected,
            key=lambda item: priority[
                FileClassification.NOT_INSPECTABLE if item[1] is None else item[1].classification
            ],
        )
        filename = requirements.relative_to(path).as_posix()
        evidence["inspected_file"] = filename
        if len(inspected) > 1:
            evidence["requirements_files_inspected"] = {
                candidate.relative_to(path).as_posix(): (
                    "not_inspectable" if report is None else report.classification.value
                )
                for candidate, report, _ in inspected
            }

        if unreadable is not None:
            evidence["classification"] = "not_inspectable"
            evidence["not_inspectable_reason"] = unreadable
            not_inspectable = f"{filename} contents could not be inspected: {unreadable}"
        else:
            evidence["classification"] = report.classification.value
            evidence["requirement_count"] = len(report.lines)

            if report.classification is FileClassification.NOT_INSPECTABLE:
                evidence["not_inspectable_reason"] = report.reason
                not_inspectable = f"{filename} contents could not be fully inspected: {report.reason}"

        classification = None if report is None else report.classification

        if classification is FileClassification.HASH_PINNED:
            return HandlerResult(
                status=HandlerResultStatus.PASS,
                message=(
                    f"{filename}: all {len(report.lines)} requirement(s) pinned to an exact version with a hash"
                    if len(inspected) == 1
                    else f"All requirements across {len(inspected)} files pinned to exact versions with hashes"
                )
                + lock_note,
                confidence=0.8,
                evidence=evidence,
            )

        if classification is FileClassification.VERSION_PINNED:
            evidence["unhashed_examples"] = _sample(report.unhashed)
            evidence["unhashed_count"] = len(report.unhashed)
            # Feature 044 (FR-011): not WARN, which concludes the control under
            # `{fail}` and keeps the signal from the model judgment and human
            # review; the control still ends non-compliant without them.
            return HandlerResult(
                status=HandlerResultStatus.INCONCLUSIVE,
                message=(
                    f"{filename} pins all {len(report.lines)} direct dependency(ies) "
                    "to exact versions but carries no hashes, so transitive dependencies "
                    "resolve at install time and are not pinned. A lock file or "
                    "hash-pinned requirements would close this." + lock_note
                ),
                confidence=0.8,
                evidence=evidence,
            )

        if classification is FileClassification.UNPINNED:
            evidence["unpinned_examples"] = _sample(report.unpinned)
            evidence["unpinned_count"] = len(report.unpinned)
            shown = ", ".join(_sample(report.unpinned)[:3])
            return HandlerResult(
                status=HandlerResultStatus.FAIL,
                message=(
                    f"{filename} has {len(report.unpinned)} unpinned requirement(s), including: {shown}{lock_note}"
                ),
                confidence=0.8,
                evidence=evidence,
            )

        # NO_REQUIREMENTS: the file declares no dependencies, so it is evidence
        # of neither good nor bad pinning practice (feature 037, FR-011).
        # Not inspectable: contents we could not read are not proof that the
        # dependencies are unpinned -- an unresolved `-r` include may be
        # hash-pinned (feature 044, FR-010). Either way the file decides
        # nothing; treat it as absent and let any other loose manifest decide.
        found_loose = [f for f in found_loose if not f.endswith(" (pip requirements)")]
        evidence["loose_manifests_found"] = found_loose

    if found_loose:
        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message=(
                f"Dependency manifests found but no {'committed ' if lock_note else ''}lock files: "
                f"{', '.join(found_loose)}{lock_note}"
            ),
            confidence=0.8,
            evidence=evidence,
        )

    if not_inspectable is not None:
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message=f"{not_inspectable} -- cannot determine if deps are pinned{lock_note}",
            confidence=0.0,
            evidence=evidence,
        )

    if uncommitted_locks:
        # The project has dependencies, and no one who clones it gets them pinned.
        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message=f"Lock file(s) not committed: {', '.join(evidence['uncommitted_lock_files'])}",
            confidence=0.8,
            evidence=evidence,
        )

    return HandlerResult(
        status=HandlerResultStatus.INCONCLUSIVE,
        message="No dependency files found \u2014 cannot determine if deps are pinned",
        confidence=0.0,
        evidence=evidence,
    )


def repro_build_env_declared_handler(
    config: dict[str, Any],
    ctx: HandlerContext,
) -> HandlerResult:
    """Check that the build environment is explicitly declared AND pinned.

    Declarations come in two kinds. A Nix flake or a version file pins by
    construction -- that is what they are for. A container build file pins only
    if its `FROM` lines do, so it is read rather than merely noticed (feature
    038, issue #431): `FROM alpine:latest` declares an environment that resolves
    differently on every build, which is the opposite of what this control
    claims to establish.

    A stronger declaration wins: a repository with a flake and a floating
    Dockerfile passes on the flake.
    """
    from .container_pinning import (
        ACCEPTABLE_PINS,
        ContainerClassification,
        classify,
        classify_reference,
        extract_documented_containers,
    )

    path = Path(ctx.local_path)

    # Pinned by construction -- contents cannot weaken them.
    inherently_pinned = {
        "flake.nix": "Nix flake",
        "shell.nix": "Nix shell",
        ".tool-versions": "asdf version manager",
        ".nvmrc": "Node version manager",
        ".python-version": "pyenv",
    }
    # Pinned only if their contents pin. Read.
    container_files = {
        "Dockerfile": "Docker",
        "Containerfile": "Docker",
    }
    # Content-dependent in principle; not inspected in v0. A `.devcontainer`
    # usually delegates to a Dockerfile or an image reference and a Vagrantfile
    # names a box with an optional version, so both deserve the same treatment
    # as Dockerfile eventually. Widening is detection work of the same shape as
    # #433 and #446 and is deliberately not bundled here.
    deferred = {
        ".devcontainer": "Dev container",
        "Vagrantfile": "Vagrant",
    }

    def _present(names: dict[str, str]) -> list[str]:
        return [f"{n} ({label})" for n, label in names.items() if (path / n).exists()]

    present_pinned = [n for n in inherently_pinned if (path / n).exists()]
    uncommitted_env = _uncommitted_files(path, present_pinned)
    found_pinned = [f"{n} ({inherently_pinned[n]})" for n in present_pinned if n not in uncommitted_env]
    env_note = "".join(f"; {name} exists but is not committed ({why})" for name, why in uncommitted_env.items())
    found_container = _present(container_files)
    found_deferred = _present(deferred)
    found = found_pinned + found_container + found_deferred

    evidence: dict[str, Any] = {"env_files_found": found}
    if uncommitted_env:
        evidence["uncommitted_env_files"] = [f"{name} ({why})" for name, why in uncommitted_env.items()]

    # Message construction is unchanged from before feature 038 on every PASS
    # path, so repositories that still pass produce byte-identical output
    # (SC-003, SC-006).
    def _pass() -> HandlerResult:
        return HandlerResult(
            status=HandlerResultStatus.PASS,
            message=f"Build environment declared via: {', '.join(found)}",
            confidence=0.85,
            evidence=evidence,
        )

    if found_pinned:
        return _pass()

    # Inspect all discovered container build files before accepting any of them.
    container_paths: list[Path] = []

    def _find_containers(directory: Path, depth: int) -> None:
        for entry in sorted(directory.iterdir()):
            if entry.is_symlink():
                continue
            if entry.is_file() and entry.name.startswith(tuple(container_files)):
                container_paths.append(entry)
            elif (
                depth < 2
                and entry.is_dir()
                and not entry.name.startswith(".")
                and entry.name not in _SKIP_DIRS
                and entry.name not in {"docs", "examples"}
            ):
                _find_containers(entry, depth + 1)

    try:
        _find_containers(path, 0)
    except OSError as exc:
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message=f"Could not search build environment files: {exc}",
            confidence=0.0,
            evidence=evidence,
        )

    found_container = [f"{target.relative_to(path).as_posix()} (Docker)" for target in container_paths]
    found[:] = found_pinned + found_container + found_deferred

    if found_container:
        unpinned: list[str] = []
        inspected: list[str] = []
        unreadable: list[str] = []
        for target in container_paths:
            name = target.relative_to(path).as_posix()
            try:
                report = classify(read_repository_text(path, target))
            except (OSError, UnicodeDecodeError) as exc:
                logger.debug("could not read %s: %s", target, exc)
                unreadable.append(name)
                continue
            if report.classification is ContainerClassification.NO_IMAGES:
                # Declares no base image, so it is evidence of neither good nor
                # bad pinning. Treat it as absent and let another declaration
                # decide (contract BE-11).
                continue
            inspected.append(name)
            if report.classification is ContainerClassification.UNPINNED:
                unpinned.extend(f"{name}: {ref}" for ref in report.unpinned)

        evidence["containers_inspected"] = inspected
        if unpinned:
            evidence["unpinned_images"] = unpinned
            # Feature 044 (FR-011): not WARN, for the same reason as a
            # version-pinned requirements.txt in repro_deps_pinned.
            return HandlerResult(
                status=HandlerResultStatus.INCONCLUSIVE,
                message=(
                    "Build environment is declared but not pinned: "
                    f"{'; '.join(unpinned)} -- a tag is mutable, so the "
                    "environment resolves differently on different builds. "
                    f"Pin by digest (image@sha256:...){env_note}"
                ),
                confidence=0.85,
                evidence=evidence,
            )
        if unreadable:
            evidence["containers_unreadable"] = unreadable
            return HandlerResult(
                status=HandlerResultStatus.INCONCLUSIVE,
                message=f"Could not inspect container build file(s): {', '.join(unreadable)}{env_note}",
                confidence=0.0,
                evidence=evidence,
            )
        if inspected:
            return _pass()

    if found_deferred:
        return _pass()

    # When no container build files or deferred files are present (or all have
    # NO_IMAGES), check root documentation for container image candidates (#535).
    # Do not add documentation files to env_files_found: documented containers
    # could be test databases or auxiliary tools rather than the build environment.
    doc_candidates: list[Path] = []
    try:
        doc_candidates = sorted(
            [
                entry
                for entry in path.iterdir()
                if entry.is_file() and not entry.is_symlink() and entry.name.lower().startswith("readme")
            ],
            key=lambda p: p.name,
        )
    except OSError as exc:
        logger.debug("could not search documentation files in %s: %s", path, exc)

    documented: list[dict[str, Any]] = []
    doc_unpinned: list[tuple[str, str, str]] = []
    for doc_path in doc_candidates:
        doc_name = doc_path.relative_to(path).as_posix()
        try:
            content = read_repository_text(path, doc_path)
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("could not read %s: %s", doc_path, exc)
            continue

        for snippet, image in extract_documented_containers(content):
            kind = classify_reference(image)
            documented.append(
                {
                    "file": doc_name,
                    "command": snippet,
                    "image": image,
                    "classification": kind.value,
                }
            )
            if kind not in ACCEPTABLE_PINS:
                doc_unpinned.append((doc_name, snippet, image))

    if documented:
        evidence["documented_containers"] = documented
        doc_files = ", ".join(dict.fromkeys(entry["file"] for entry in documented))

        def _preview(commands: list[str]) -> str:
            if len(commands) <= 2:
                return "; ".join(commands)
            return f"{'; '.join(commands[:2])}; +{len(commands) - 2} more"

        if doc_unpinned:
            unpinned_images = [f"{doc_name}: {img}" for doc_name, _, img in doc_unpinned]
            evidence["unpinned_images"] = unpinned_images
            cmd_preview = _preview([cmd for _, cmd, _ in doc_unpinned])
            return HandlerResult(
                status=HandlerResultStatus.INCONCLUSIVE,
                message=(
                    f"{doc_files} mentions container images ({cmd_preview}) "
                    f"that are not pinned ({'; '.join(unpinned_images)}); "
                    "if one of them is the build environment, pin it by digest "
                    "(image@sha256:...)"
                ),
                confidence=0.85,
                evidence=evidence,
            )

        cmd_preview = _preview([entry["command"] for entry in documented])
        return HandlerResult(
            status=HandlerResultStatus.PASS,
            message=(
                f"{doc_files} mentions container images pinned by digest "
                f"({cmd_preview}); confirm whether one of them is the "
                "build environment"
            ),
            confidence=0.85,
            evidence=evidence,
        )

    searched = list(inherently_pinned.keys()) + list(container_files.keys()) + list(deferred.keys()) + ["README*"]
    evidence["searched"] = searched
    return HandlerResult(
        status=HandlerResultStatus.INCONCLUSIVE,
        message=f"No build environment declaration found{env_note}",
        confidence=0.0,
        evidence=evidence,
    )


def _strip_comment(line: str) -> str:
    """Strip # comments from a shell/YAML/Makefile line (best-effort).

    Handles full-line comments (``# …``) and inline suffixes (`` # …``).
    Not quote-aware, but accurate enough for the suspicious-pattern heuristic.
    """
    stripped = line.strip()
    if stripped.startswith("#"):
        return ""
    idx = line.find(" #")
    if idx != -1:
        return line[:idx]
    return line


# Patterns that suggest live network fetches during a build step
_SUSPICIOUS_PATTERNS: tuple[str, ...] = (
    "curl ",
    "wget ",
    "pip install ",
    "npm install",
    "yarn install",
    "apt-get install",
    "brew install",
    # Feature 038 (#430): language-level installers fetch at build time exactly
    # as the Python and Node ones above do. A version-pinned `go install
    # pkg@v1.2.3` is still a fetch -- this control's subject is hermeticity, not
    # determinism -- but the message names the pin so the two are distinguishable.
    "go install ",
    "go get ",
    "cargo install ",
    "gem install ",
)

# Known-safe: lock-file-based installs that do not fetch live deps
_SAFE_PATTERNS: tuple[str, ...] = (
    "uv sync",
    "uv pip install",
    "pip install --no-index",
    "pip install -e ",  # editable install of local source
    "npm ci",  # uses package-lock.json
    "yarn --frozen-lockfile",
    "yarn install --frozen-lockfile",
    "yarn --immutable",  # Yarn 2+ name for --frozen-lockfile
    "yarn install --immutable",
    "pnpm install --frozen-lockfile",
)

# Compiler flags that make output depend on the build host (feature 038, #432).
# `-O3` is deliberately absent: at a fixed toolchain it is deterministic, and the
# non-determinism #432 describes comes from the unpinned toolchain rather than
# the flag. Flagging it would fire on a large share of legitimate builds.
_NONDETERMINISTIC_FLAGS: tuple[str, ...] = (
    "-ffast-math",
    "-march=native",
    "-mtune=native",
)

# Inside a Dockerfile/Containerfile, system-package installs build the *image*
# environment (not the software artifact), so they are DEFERRED rather than
# violations.
_DOCKERFILE_DEFERRED_PATTERNS: tuple[str, ...] = (
    "apt-get install",
    "apt install",
    "apk add",
    "yum install",
    "dnf install",
    "zypper install",
)


# Feature 038 (#432): `nondeterminism` is a separate kind from `violation`
# so the two findings can carry separate messages. Reporting a compiler
# flag through "Possible live network fetches" would be a false statement
# about what was found.
_ScanKind = Literal["safe", "deferred", "violation", "nondeterminism"]


_INSTALLER_VERSION = re.compile(r"@(v?\d[\w.\-+]*|[0-9a-f]{40})\b")


def _pinned_suffix(line: str, pattern: str | None) -> str:
    """Name the pinned version on an installer violation (feature 038, FR-011).

    `go install pkg@v1.2.3` is still a build-time fetch and still a violation --
    this control's subject is hermeticity, not determinism. But a pinned fetch
    is a smaller problem than a floating one, and the operator should be able to
    see which they have without opening the file.
    """
    if not pattern or not pattern.startswith(("go install", "go get", "cargo install", "gem install")):
        return ""
    match = _INSTALLER_VERSION.search(_strip_comment(line))
    return f" (pinned to {match.group(1)})" if match else ""


_COMMAND_SEPARATOR = re.compile(r"&&|\|\||[;|]")


def _scan_line(line: str, *, is_dockerfile: bool = False) -> tuple[str | None, _ScanKind]:
    """Classify one line for hermeticity-relevant patterns.

    Strips comments first, then returns ``(pattern, kind)`` where *kind* is:

    - ``"safe"``      — known-good pattern, blank line, or comment; ignore
    - ``"deferred"``  — acceptable in this file type (e.g. apt-get in Dockerfile)
    - ``"violation"`` — suspicious live network fetch
    - ``"nondeterminism"`` — compiler flag that depends on the build host

    Chained commands (``a && b``) are classified one by one, and the most
    serious result is returned: a safe or deferred command says nothing about
    the next one on its line.
    """
    clean = _strip_comment(line)
    results = [_scan_command(command, is_dockerfile=is_dockerfile) for command in _COMMAND_SEPARATOR.split(clean)]
    for kind in ("violation", "nondeterminism", "deferred"):
        for result in results:
            if result[1] == kind:
                return result
    return None, "safe"


def _scan_command(clean: str, *, is_dockerfile: bool) -> tuple[str | None, _ScanKind]:
    """Classify one command, without its comment, for ``_scan_line``."""
    if not clean.strip():
        return None, "safe"

    if any(s in clean for s in _SAFE_PATTERNS):
        return None, "safe"

    if is_dockerfile:
        for pat in _DOCKERFILE_DEFERRED_PATTERNS:
            if pat in clean:
                return pat.strip(), "deferred"

    for pat in _SUSPICIOUS_PATTERNS:
        if pat in clean:
            return pat.strip(), "violation"

    # Feature 038 (#432). Checked after the suspicious patterns so a command doing
    # both is reported as the fetch, which is the larger problem. Comments were
    # already stripped by the caller, so a flag mentioned in one cannot reach here.
    for flag in _NONDETERMINISTIC_FLAGS:
        if flag in clean:
            return flag, "nondeterminism"

    return None, "safe"


# Directories whose contents must never be scanned (vendored / generated code)
_SKIP_DIRS: frozenset[str] = frozenset(
    {
        "vendor",
        "node_modules",
        ".venv",
        "venv",
        ".git",
        "__pycache__",
        ".tox",
        "dist",
        "build",
    }
)

# Bounds per-repo scan cost — monorepos can have hundreds of Makefiles/Dockerfiles.
_FILE_SCAN_LIMIT = 30


def _iter_workflow_files(path: Path) -> list[Path]:
    """GitHub Actions workflow files under .github/workflows/."""
    wf_dir = path / ".github" / "workflows"
    if not wf_dir.is_dir() or not within_repository(path, wf_dir):
        return []
    candidates = list(wf_dir.glob("*.yml")) + list(wf_dir.glob("*.yaml"))
    return [f for f in candidates if f.is_file() and within_repository(path, f)]


def _iter_composite_action_files(path: Path) -> list[Path]:
    """Composite action.yml files under .github/actions/*/."""
    actions_dir = path / ".github" / "actions"
    if not actions_dir.is_dir() or not within_repository(path, actions_dir):
        return []
    results: list[Path] = []
    for entry in actions_dir.iterdir():
        if entry.is_symlink() or not entry.is_dir():
            continue
        for name in ("action.yml", "action.yaml"):
            f = entry / name
            if f.is_file() and within_repository(path, f):
                results.append(f)
    return results


def _iter_other_ci_files(path: Path) -> list[Path]:
    """CI config files from non-GitHub systems."""
    candidates = [
        ".gitlab-ci.yml",
        ".circleci/config.yml",
        ".circleci/config.yaml",
        "Jenkinsfile",
        "azure-pipelines.yml",
        "azure-pipelines.yaml",
        ".drone.yml",
        ".drone.yaml",
        ".buildkite/pipeline.yml",
        ".buildkite/pipeline.yaml",
    ]
    return [path / c for c in candidates if (path / c).is_file() and within_repository(path, path / c)]


def _iter_build_files(path: Path) -> list[Path]:
    """Makefiles, build scripts, and setup.py (limited-depth scan)."""
    results: list[Path] = []

    for name in ("Makefile", "GNUmakefile", "makefile", "setup.py"):
        p = path / name
        if p.is_file() and within_repository(path, p):
            results.append(p)

    def _find_nested(directory: Path, depth: int) -> None:
        if depth > 3 or len(results) >= _FILE_SCAN_LIMIT:
            return
        try:
            for entry in directory.iterdir():
                if entry.is_symlink() or entry.name in _SKIP_DIRS:
                    continue
                if entry.is_dir():
                    _find_nested(entry, depth + 1)
                elif entry.name in ("Makefile", "GNUmakefile", "makefile") and entry not in results:
                    results.append(entry)
        except PermissionError:
            pass

    _find_nested(path, 0)

    for scripts_dir in (path / "scripts", path / "script"):
        if scripts_dir.is_symlink() or not scripts_dir.is_dir() or not within_repository(path, scripts_dir):
            continue
        for f in scripts_dir.iterdir():
            if f.is_symlink() or not f.is_file() or not within_repository(path, f):
                continue
            lower = f.name.lower()
            if any(lower.startswith(pfx) for pfx in ("build", "install", "setup", "deps", "bootstrap")):
                results.append(f)

    return results[:_FILE_SCAN_LIMIT]


def _iter_container_files(path: Path) -> list[Path]:
    """Dockerfile and Containerfile paths at the root and two directory levels below it, .docker/ included."""
    patterns = ("Dockerfile*", "Containerfile*")
    found = _iter_evidence_files(path, patterns)
    hidden = path / ".docker"
    if hidden.is_dir() and not hidden.is_symlink():
        found += [f for f in _iter_evidence_files(hidden, patterns) if hidden in (f.parent, f.parent.parent)]
    return found[:_FILE_SCAN_LIMIT]


# Bazel network sandbox flags — current name, negated shorthand, and the
# deprecated pre-rename name (still honored by Bazel as an alias).
_BAZEL_NETWORK_BLOCK_FLAGS: tuple[str, ...] = (
    "--sandbox_default_allow_network=false",
    "--nosandbox_default_allow_network",
    "--experimental_sandbox_default_allow_network=false",
)


_NIX_CI_COMMANDS: tuple[str, ...] = ("nix build", "nix develop", "nix run", "nix flake")


def _nix_signal_withheld(path: Path, ci_files: list[Path], dependency_results: dict[str, Any]) -> bool:
    """True when a Nix build is present but RE-01.02 did not pass.

    Feature 038 (FR-010). The Nix strong signal is gated on RE-01.02 having
    PASSED, and #431 makes that verdict harder to earn. A repository with a
    flake and a floating Dockerfile therefore loses a hermeticity PASS without
    its flake having changed.

    That propagation is intended -- the gate's premise is that RE-01.02
    confirmed the declared environment, and it no longer does -- but it must be
    visible. Without this, the operator sees a PASS disappear and has no way to
    tell whether the flake stopped being detected.
    """
    if dependency_results.get("RE-01.02") == "PASS":
        return False
    if not (path / "flake.nix").exists():
        return False
    for f in ci_files:
        try:
            content = read_repository_text(path, f)
        except (OSError, UnicodeDecodeError):
            continue
        if any(cmd in content for cmd in _NIX_CI_COMMANDS):
            return True
    return False


def _detect_strong_hermeticity_signal(
    path: Path,
    ci_files: list[Path],
    dependency_results: dict[str, Any],
) -> str | None:
    """Return a signal description, or None if no build-system-enforced
    hermeticity guarantee was found.

    Witness runtime attestations are not checked here: that is the separate
    ``repro_witness_attestation`` step (#553), and a mention of "witness run"
    in CI text proves only that the tool ran, not what it observed.

    Checks in priority order:
    1. Nix flake used in CI — fixed-output derivations run network-isolated by default.
       Gated on RE-01.02 (BuildEnvDeclared) having PASSED: a bare flake.nix that isn't
       the project's confirmed, declared build environment isn't a strong signal on its
       own. If RE-01.02 hasn't run (e.g. this control invoked standalone), the signal is
       withheld rather than assumed — conservative-by-default.
    2. Bazel with explicit network sandbox — Bazel allows network by default, so the
       blocking flag must be present to count as a strong signal. Checked in both CI
       files (where "bazel" must also appear, to avoid matching an unrelated tool that
       happens to share a flag name) and .bazelrc (the canonical place to set it, where
       the file itself is the bazel signal).

    Comments are stripped before matching (same as ``_scan_line``) so a
    commented-out reference (e.g. ``# TODO: nix build``) can't be
    mistaken for the real thing.
    """
    # Keyed by path, not name: every composite action's file is called action.yml.
    ci_content: dict[str, str] = {}
    for f in ci_files:
        try:
            raw = read_repository_text(path, f)
        except Exception:
            continue
        ci_content[f.relative_to(path).as_posix()] = "\n".join(_strip_comment(line) for line in raw.splitlines())

    if (path / "flake.nix").exists() and dependency_results.get("RE-01.02") == "PASS":
        nix_hits = sorted(
            name for name, content in ci_content.items() if any(cmd in content for cmd in _NIX_CI_COMMANDS)
        )
        if nix_hits:
            return f"Nix flake build in CI ({', '.join(nix_hits)})"

    has_bazel = any((path / f).exists() for f in ("WORKSPACE", "WORKSPACE.bazel", "MODULE.bazel", "BUILD.bazel"))
    if has_bazel:
        bazel_hits: list[str] = [
            name
            for name, content in ci_content.items()
            if "bazel" in content.lower() and any(flag in content for flag in _BAZEL_NETWORK_BLOCK_FLAGS)
        ]

        bazelrc = path / ".bazelrc"
        if bazelrc.exists():
            try:
                raw = read_repository_text(path, bazelrc)
            except Exception:
                raw = ""
            bazelrc_content = "\n".join(_strip_comment(line) for line in raw.splitlines())
            if any(flag in bazelrc_content for flag in _BAZEL_NETWORK_BLOCK_FLAGS):
                bazel_hits.append(".bazelrc")

        if bazel_hits:
            return f"Bazel with network sandbox ({', '.join(sorted(bazel_hits))})"

    return None


def repro_hermetic_build_handler(
    config: dict[str, Any],
    ctx: HandlerContext,
) -> HandlerResult:
    """Check that CI and build files do not fetch dependencies at build time.

    v0.2: Scans GitHub Actions workflows, composite actions, non-GitHub CI
    files (GitLab CI, CircleCI, Jenkins, Azure Pipelines, Drone, Buildkite),
    Makefiles, build scripts, and Dockerfiles/Containerfiles.  Strips comments
    before pattern matching to reduce false positives.  System-package installs
    inside Dockerfiles are DEFERRED — building the image environment is fine;
    fetching application dependencies at build time is not.

    Reads only the local checkout: Witness runtime attestations are checked by
    the separate ``repro_witness_attestation`` step (#553), which runs before
    this one in RE-02.01.

    Result semantics (conservative-by-default):
    - PASS:           strong hermeticity signal (Nix flake CI, Bazel sandbox).
                      Evidence only: this step type's ceiling is `{fail}`
                      (feature 044, FR-010)
    - FAIL:           suspicious live network-fetch pattern in any scanned file
    - INCONCLUSIVE:   files scanned, no violations, no strong signal
                      (grep absence ≠ proof of hermeticity)
    - INCONCLUSIVE
      (confidence 0): no CI or build files found at all
    """
    path = Path(ctx.local_path)

    workflow_files = _iter_workflow_files(path)
    composite_files = _iter_composite_action_files(path)
    other_ci_files = _iter_other_ci_files(path)
    build_files = _iter_build_files(path)
    try:
        container_files = _iter_container_files(path)
    except OSError as exc:
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message=f"Could not search container build files: {exc}",
            confidence=0.0,
        )

    all_ci_files = workflow_files + composite_files + other_ci_files
    all_files = all_ci_files + build_files + container_files

    if not all_files:
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message="No CI or build files found to check",
            confidence=0.0,
            evidence={
                "files_scanned": [],
                "violations_found": [],
                "deferred_found": [],
                "strong_signal": None,
            },
        )

    strong_signal = _detect_strong_hermeticity_signal(path, all_ci_files, ctx.dependency_results)
    if strong_signal:
        return HandlerResult(
            status=HandlerResultStatus.PASS,
            message=f"Strong hermeticity signal detected: {strong_signal}",
            confidence=0.9,
            evidence={
                "files_scanned": [str(f.relative_to(path)) for f in all_files],
                "violations_found": [],
                "deferred_found": [],
                "strong_signal": strong_signal,
            },
        )

    container_file_set = set(container_files)
    violations: list[str] = []
    deferred: list[str] = []
    nondeterministic: list[str] = []
    files_scanned: list[str] = []

    for f in all_files:
        is_dockerfile = f in container_file_set
        try:
            lines = read_repository_text(path, f).splitlines()
            rel = str(f.relative_to(path))
        except Exception as exc:
            logger.debug("skipped %s: %s", f, exc)
            continue

        files_scanned.append(rel)
        file_violation: str | None = None
        for line in lines:
            pattern, kind = _scan_line(line, is_dockerfile=is_dockerfile)
            if kind == "violation":
                file_violation = f"{rel}: '{pattern}'{_pinned_suffix(line, pattern)}"
                break  # one violation per file is enough to flag it
            elif kind == "nondeterminism" and pattern:
                nondeterministic.append(f"{rel}: '{pattern}'")
            elif kind == "deferred" and pattern:
                deferred.append(f"{rel}: '{pattern}' (image build context)")

        if file_violation:
            violations.append(file_violation)

    evidence = {
        "files_scanned": files_scanned,
        "violations_found": violations,
        "deferred_found": deferred,
        "nondeterministic_flags_found": nondeterministic,
        "strong_signal": None,
    }

    if violations:
        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message=f"Possible live network fetches in build files: {'; '.join(violations)}",
            confidence=0.7,
            evidence=evidence,
        )

    # Feature 038 (#432): reported separately from network fetches. Sharing the
    # message above would tell the operator a compiler flag was a network fetch.
    if nondeterministic:
        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message=(
                "Non-deterministic compiler flags in build files: "
                f"{'; '.join(nondeterministic)} -- these make output depend on the "
                "build host, so the build cannot be reproducible"
            ),
            confidence=0.7,
            evidence=evidence,
        )

    # Clean scan but no strong signal. Per the conservative-by-default principle,
    # grep absence is not proof of hermeticity — INCONCLUSIVE until a strong signal
    # or manual review confirms the build is hermetic.
    withheld = _nix_signal_withheld(path, all_ci_files, ctx.dependency_results)
    if withheld:
        evidence["nix_signal_withheld"] = "RE-01.02 did not pass"
    nix_note = (
        " A Nix build was found in CI but is not counted as a strong signal "
        "because RE-01.02 (BuildEnvDeclared) did not pass -- a flake that is not "
        "the project's confirmed build environment is not conclusive on its own."
        if withheld
        else ""
    )

    return HandlerResult(
        status=HandlerResultStatus.INCONCLUSIVE,
        message=(
            f"No suspicious patterns found in {len(files_scanned)} scanned file(s) — "
            "grep absence alone cannot confirm hermeticity; "
            "a strong signal (Nix flake build, Bazel network sandbox) or manual review is needed."
            f"{nix_note}"
        ),
        confidence=0.4,
        evidence=evidence,
    )


def repro_witness_attestation_handler(
    config: dict[str, Any],
    ctx: HandlerContext,
) -> HandlerResult:
    """Check the verified Witness attestations of the audited commit's recorded runs for network access (#553).

    Reads the `darnit-amber run`s of the audited commit in the repository's bundle (`.amber/`), each
    checked by `rerun.verify` against the signer it names (see witness_attestation.py), and from their
    Witness attestations only the runtime-trace predicate's ``monitorLog.network`` and the command-run
    process command lines.

    Registered with the ceiling ``{fail}``: a verified trace can show that the
    run accessed the network, but an empty or absent network log is also what
    a monitor that does not trace sockets records, so it cannot show the
    opposite. A run checked against the signer it names may be anyone's: it
    can only add FAIL evidence, never PASS.

    ``verify_witness_attestations = false`` skips the check.

    Result semantics:
    - FAIL:          a verified attestation recorded network events, or a
                     verified command-run process matched an installer pattern
    - INCONCLUSIVE:  everything else, including a verified clean trace (evidence
                     only) and every missing prerequisite (disabled, no commit,
                     no bundle, no run of the commit, no run that verifies).
                     Never ERROR: this step can only add FAIL evidence, so a
                     missing optional source must not turn the control's WARN
                     into ERROR.
    """
    if not config.get("verify_witness_attestations", True):
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message="Witness attestation check is disabled (verify_witness_attestations = false)",
            confidence=0.0,
            evidence={"witness_attestation": {"verified": False, "detail": "verification disabled via config"}},
        )

    try:
        result = check_witness_attestation(ctx)
    except Exception as exc:  # every known failure degrades inside the check; an unknown one must not fail the audit
        logger.warning("witness attestation check failed unexpectedly: %s", exc)
        result = WitnessCheckResult(attempted=True, detail=f"attestation check failed unexpectedly: {exc}")

    evidence = {
        "witness_attestation": {
            "verified": result.verified,
            "network_recorded": result.network_recorded,
            "detail": result.detail,
            **result.evidence,
        }
    }
    artifact = result.evidence.get("artifact", "?")
    commit = str(result.evidence.get("commit", ""))[:12] or "?"

    if result.verified and result.network_recorded:
        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message=(
                f"Verified Witness attestation of run {artifact} shows network access during the run of "
                f"commit {commit}: {result.detail}"
            ),
            confidence=0.9,
            evidence=evidence,
        )

    if result.verified:
        monitors = ", ".join(result.evidence.get("monitor_types") or []) or "unknown"
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message=(
                f"Verified Witness attestation of run {artifact} (monitor: {monitors}) for commit {commit}: "
                f"{result.detail}. A clean runtime trace is recorded as evidence but cannot by itself "
                "establish that the build had no network access: what a monitor records depends on its "
                "type and trace policy."
            ),
            confidence=0.4,
            evidence=evidence,
        )

    return HandlerResult(
        status=HandlerResultStatus.INCONCLUSIVE,
        message=f"No verified Witness attestation evidence: {result.detail}",
        confidence=0.0,
        evidence=evidence,
    )


def repro_provenance_exists_handler(
    config: dict[str, Any],
    ctx: HandlerContext,
) -> HandlerResult:
    """Check that the project generates provenance attestations.

    Looks for sigstore/cosign or SLSA provenance steps in CI.
    PASS if found, INCONCLUSIVE if not.

    A signal is a string in a workflow file, which a comment satisfies as
    well as a signing step, so this step type's ceiling is `{fail}` (feature
    044, FR-010): its PASS is evidence for the control's later steps, never
    the verdict.
    """
    path = Path(ctx.local_path)
    workflows_dir = path / ".github" / "workflows"

    provenance_signals = [
        "sigstore/cosign",
        "slsa-framework/slsa-github-generator",
        "actions/attest-build-provenance",
        "cosign sign",
        "cosign attest",
        ".intoto.jsonl",
    ]

    found_signals = []
    files_checked = []

    # Check workflow files
    if workflows_dir.exists():
        for wf_file in list(workflows_dir.glob("*.yml")) + list(workflows_dir.glob("*.yaml")):
            files_checked.append(wf_file.name)
            try:
                content = read_repository_text(path, wf_file)
                for signal in provenance_signals:
                    if signal in content:
                        found_signals.append(f"{wf_file.name}: {signal}")
            except Exception as exc:
                logger.debug("skipped workflow %s: %s", wf_file.name, exc)
                continue

    evidence = {
        "files_checked": files_checked,
        "provenance_signals": found_signals,
    }

    if found_signals:
        return HandlerResult(
            status=HandlerResultStatus.PASS,
            message=f"Provenance generation found: {'; '.join(found_signals)}",
            confidence=0.9,
            evidence=evidence,
        )

    return HandlerResult(
        status=HandlerResultStatus.INCONCLUSIVE,
        message="No provenance attestation steps found in CI workflows",
        confidence=0.0,
        evidence=evidence,
    )


def repro_bit_for_bit_handler(
    config: dict[str, Any],
    ctx: HandlerContext,
) -> HandlerResult:
    """Check for signals that the build is bit-for-bit reproducible.

    Looks for SOURCE_DATE_EPOCH, reprotest and diffoscope in CI.

    These are evidence of INTENT, not of achievement (feature 038, #445): a
    build can set SOURCE_DATE_EPOCH and still embed absolute paths,
    non-deterministic ordering, or a timestamp from elsewhere. Confirming the
    control's actual claim -- that output is identical across independent
    builds -- means building twice and comparing, which this scan does not do.

    Signals found are INCONCLUSIVE, carried as evidence to the control's later
    steps (feature 044, FR-011). No signals found is INCONCLUSIVE too: a
    workflow-only scan cannot show that their absence means a
    non-reproducible build.
    """
    path = Path(ctx.local_path)
    workflows_dir = path / ".github" / "workflows"

    # Positive signals only. A workflow-only scan can show that good
    # reproducibility practices are present but cannot prove that their
    # absence means a non-reproducible build, so we return INCONCLUSIVE rather
    # than FAIL when nothing is found. (Dropped __DATE__/__TIME__/"date +":
    # those are C-source macros / routine log timestamps that this
    # workflow-only scan can't attribute to build artifacts — they only ever
    # produced false signals.)
    good_signals = [
        "SOURCE_DATE_EPOCH",  # Normalizes timestamps — required for repro builds
        "reprotest",  # Tool that builds twice and compares
        "diffoscope",  # Tool that diffs build artifacts
    ]

    found_good = []
    files_checked = []

    if workflows_dir.exists():
        for wf_file in list(workflows_dir.glob("*.yml")) + list(workflows_dir.glob("*.yaml")):
            files_checked.append(wf_file.name)
            try:
                content = read_repository_text(path, wf_file)
                for signal in good_signals:
                    if signal in content:
                        found_good.append(f"{wf_file.name}: {signal}")
            except Exception as exc:
                logger.debug("skipped workflow %s: %s", wf_file.name, exc)
                continue

    evidence = {
        "files_checked": files_checked,
        "reproducibility_signals": found_good,
    }

    if found_good:
        # Feature 038 (#445): not PASS, which would assert a property nobody
        # checked. Feature 044 (FR-011): not WARN either. WARN concludes the
        # control under the `{fail}` ceiling, so the later steps (model
        # judgment, human review) would never see the signal. The control
        # still ends non-compliant, and the signal stays in its evidence and
        # this step's message in the pass history.
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message=(
                f"Reproducibility signals found ({'; '.join(found_good)}), but "
                "bit-for-bit reproducibility was not verified -- confirming it "
                "requires building twice and comparing the output"
            ),
            confidence=0.8,
            evidence=evidence,
        )

    return HandlerResult(
        status=HandlerResultStatus.INCONCLUSIVE,
        message="No reproducibility signals found — manual verification required",
        confidence=0.0,
        evidence=evidence,
    )


def repro_run_verified_handler(
    config: dict[str, Any],
    ctx: HandlerContext,
) -> HandlerResult:
    """
    Check that the experiment's run at the audited commit is recorded by `darnit-amber run` and verifies.

    Reads the bundle in the repository (`bundle`, default `.amber/`), and checks each run whose subject is
    the audited commit with `rerun.verify`, against the signer the run names. That shows the record was not
    changed since it was signed; who signed it is trusted only when the operator lists them:

      trusted_keys:        sha256 key fingerprints, for runs signed with a key
      trusted_identities:  [identity, issuer] pairs, for runs signed keyless (e.g. an email address and
                           https://github.com/login/oauth, or a GitHub Actions workflow URI and
                           https://token.actions.githubusercontent.com)

    Registered with the ceiling {pass, fail}: the result is a cryptographic check, not a text signal.

    - FAIL:          a run of this commit does not verify (its record was changed, or was never signed)
    - PASS:          every run of this commit verifies, and one of them exited 0 with a trusted signer
    - INCONCLUSIVE:  no bundle, no run of this commit, or verified runs that exited non-zero or whose
                     signer the operator has not listed
    """
    root = Path(ctx.local_path).resolve()
    bundle_cfg = config.get("bundle", ".amber")
    trusted_keys = set(config.get("trusted_keys") or [])
    trusted_identities = {tuple(pair) for pair in config.get("trusted_identities") or []}

    def inconclusive(message: str, **evidence: Any) -> HandlerResult:
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE, message=message, confidence=0.0, evidence={"amber_runs": evidence}
        )

    if (
        not isinstance(bundle_cfg, str)
        or not bundle_cfg
        or "\x00" in bundle_cfg
        or PurePosixPath(bundle_cfg).is_absolute()
        or PureWindowsPath(bundle_cfg).is_absolute()
        or bool(PureWindowsPath(bundle_cfg).drive)
    ):
        return inconclusive(f"Configured bundle path {bundle_cfg!r} is not inside the audited repository")
    bundle = root / bundle_cfg
    try:
        bundle_resolved = bundle.resolve()
    except (OSError, ValueError):
        return inconclusive(f"Configured bundle path {bundle_cfg!r} is not inside the audited repository")
    if not bundle_resolved.is_relative_to(root):
        return inconclusive(f"Configured bundle path {bundle_cfg!r} is not inside the audited repository")

    # 1. The audited commit, and the bundle's runs of it, each verified against the signer it names.
    commit = head_commit(root)
    if not commit:
        return inconclusive("The audited repository has no commit to match runs against")
    runs = verify_commit_runs(bundle, commit)
    if not runs:
        return inconclusive(f"No darnit-amber run of the audited commit {commit[:12]} in {bundle.name}/", commit=commit)

    # 2. Every run of this commit must verify; one that does not concludes FAIL.
    summary = {
        run_id[:12]: {"verified": r["report"]["verified"], "failed": failed(r["report"]) or r["report"].get("error")}
        | {"signer": r["signer"]}
        for run_id, r in runs.items()
    }
    broken = [run_id for run_id, r in runs.items() if not r["report"]["verified"]]
    if broken:
        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message=f"A recorded run of commit {commit[:12]} does not verify: {', '.join(r[:12] for r in broken)}",
            confidence=1.0,
            evidence={"amber_runs": {"commit": commit, "runs": summary}},
        )

    # 3. A verified run that succeeded, by a signer the operator trusts.
    def trusted(signer: dict[str, Any]) -> bool:
        if "key_fingerprint" in signer:
            return signer["key_fingerprint"] in trusted_keys
        return (signer["identity"], signer["issuer"]) in trusted_identities

    succeeded = [r for r in runs.values() if r["statement"]["predicate"]["exit_code"] == 0]
    evidence = {"commit": commit, "runs": summary}
    if not succeeded:
        return inconclusive(f"Every recorded run of commit {commit[:12]} verifies, but none exited 0", **evidence)
    if not any(trusted(r["signer"]) for r in succeeded):
        return inconclusive(
            f"A recorded run of commit {commit[:12]} verifies, but its signer is not in trusted_keys or "
            "trusted_identities: the record was not changed, but who made it is not established",
            **evidence,
        )
    return HandlerResult(
        status=HandlerResultStatus.PASS,
        message=f"A recorded run of commit {commit[:12]} verifies, exited 0, and is signed by a trusted signer",
        confidence=1.0,
        evidence={"amber_runs": evidence},
    )
