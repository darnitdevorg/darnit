"""Auto-detection of factual project context from the filesystem.

Detects platform (github/gitlab/bitbucket), CI provider, and primary language
by inspecting git remotes and checking for manifest/config files. No API calls,
no subprocess calls other than `git remote get-url`.

These are factual, non-sensitive values safe to auto-detect without user
confirmation. They feed into `when` clause evaluation so the right checks
run in the right environments.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tokenize
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from darnit.core.executables import program_argv
from darnit.core.logging import get_logger
from darnit.core.repo_files import read_repository_text
from darnit.core.utils import resolve_case_exact_path

if TYPE_CHECKING:
    from darnit.config.context_schema import ContextDefinition

logger = get_logger("context.auto_detect")


def detect_platform(local_path: str, target: str | None = None) -> str | None:
    """Detect the hosting platform of the audited repository.

    The platform is that of the repository the audit names (#1272):
    ``target``'s host (``host/namespace/name``) when the operator or the
    caller named one, otherwise the host of the remote the repository's
    owner and name come from, ``origin`` before ``upstream`` as in
    :func:`darnit.core.utils.detect_repo_from_git`. Another remote never
    decides it.

    Returns:
        "github", "gitlab", "bitbucket", or None if unknown.
    """
    if target:
        return _platform_for_host(target.split("/", 1)[0])

    for remote in ("origin", "upstream"):
        url = _get_remote_url(remote, local_path)
        if not url:
            continue

        hostname = _extract_hostname(url)
        if hostname:
            return _platform_for_host(hostname)

    return None


def _platform_for_host(hostname: str) -> str | None:
    """The platform a repository host serves, or None if unknown."""
    hostname = hostname.lower()
    if "github.com" in hostname:
        return "github"
    if "gitlab.com" in hostname or "gitlab" in hostname:
        return "gitlab"
    if "bitbucket.org" in hostname or "bitbucket" in hostname:
        return "bitbucket"
    return None


def detect_ci_provider(local_path: str) -> str | None:
    """Detect CI provider from config file presence.

    Returns:
        "github", "gitlab", "jenkins", "circleci", "azure", "travis", or None.
    """
    checks: list[tuple[str, str]] = [
        (".github/workflows", "github"),
        (".gitlab-ci.yml", "gitlab"),
        ("Jenkinsfile", "jenkins"),
        (".circleci/config.yml", "circleci"),
        (".circleci/config.yaml", "circleci"),
        ("azure-pipelines.yml", "azure"),
        ("azure-pipelines.yaml", "azure"),
        (".travis.yml", "travis"),
    ]

    for path_fragment, provider in checks:
        full_path = os.path.join(local_path, path_fragment)
        if os.path.exists(full_path):
            # For directories (e.g. .github/workflows), check it has files
            if os.path.isdir(full_path):
                try:
                    # sorted() so a repo with multiple workflow files always
                    # scans them in the same order across runs. Determinism
                    # Tier 1 (#418).
                    entries = sorted(os.listdir(full_path))
                    if any(
                        e.endswith((".yml", ".yaml")) for e in entries
                    ):
                        return provider
                except OSError:
                    continue
            else:
                return provider

    return None


def detect_primary_language(local_path: str) -> str | None:
    """Detect primary language from manifest files at the repo root.

    Only checks the root directory — nested manifests (e.g. in monorepo
    service directories) are not scanned.  Check order favours more specific
    indicators (go.mod, Cargo.toml) over common ones (package.json).

    Returns:
        "python", "go", "rust", "javascript", "typescript", "java", or None.
    """
    # Order matters: check more specific indicators first
    checks: list[tuple[str, str]] = [
        ("go.mod", "go"),
        ("Cargo.toml", "rust"),
        ("pyproject.toml", "python"),
        ("setup.py", "python"),
        ("setup.cfg", "python"),
        ("pom.xml", "java"),
        ("build.gradle", "java"),
        ("build.gradle.kts", "java"),
        ("package.json", "javascript"),  # May be overridden by tsconfig
    ]

    detected = None
    for filename, language in checks:
        if os.path.isfile(os.path.join(local_path, filename)):
            detected = language
            break

    # Refine: if package.json detected, check for TypeScript
    if detected == "javascript" and os.path.isfile(
        os.path.join(local_path, "tsconfig.json")
    ):
        detected = "typescript"

    return detected


# Shared manifest-to-language mapping used by both detection functions
_MANIFEST_CHECKS: list[tuple[str, str]] = [
    ("go.mod", "go"),
    ("Cargo.toml", "rust"),
    ("pyproject.toml", "python"),
    ("setup.py", "python"),
    ("setup.cfg", "python"),
    ("pom.xml", "java"),
    ("build.gradle", "java"),
    ("build.gradle.kts", "java"),
    ("package.json", "javascript"),  # May be refined to typescript
]


def detect_languages(local_path: str) -> list[str]:
    """Detect all programming languages present in the repository.

    Unlike ``detect_primary_language()`` which stops at the first match,
    this scans all manifest files and returns every detected language.
    Deduplicates results (e.g., pyproject.toml and setup.py both → "python").

    Returns:
        List of language strings, e.g. ``["go", "typescript"]``. Empty if none found.
    """
    seen: set[str] = set()
    languages: list[str] = []

    for filename, language in _MANIFEST_CHECKS:
        if os.path.isfile(os.path.join(local_path, filename)):
            # TypeScript refinement
            if language == "javascript" and os.path.isfile(
                os.path.join(local_path, "tsconfig.json")
            ):
                language = "typescript"

            if language not in seen:
                seen.add(language)
                languages.append(language)

    return languages


def detect_license_type(local_path: str) -> str | None:
    """Detect license type from LICENSE file content.

    Reads the first 1000 characters of the LICENSE file and pattern-matches
    against known license headers.

    Returns:
        "apache-2.0", "mit", "bsd-3-clause", "gpl", "isc", "mpl-2.0",
        "lgpl", "unlicense", or None if unknown.
    """
    candidates = (
        "LICENSE",
        "LICENSE.md",
        "LICENSE.txt",
        "LICENCE",
        "LICENCE.md",
        "LICENCE.txt",
        "COPYING",
        "COPYING.md",
        "COPYING.txt",
        "license",
        "license.md",
        "license.txt",
        "licence",
        "licence.md",
        "licence.txt",
        "copying",
        "copying.md",
        "copying.txt",
    )
    license_path: Path | None = None
    for candidate in candidates:
        exact = resolve_case_exact_path(candidate, local_path)
        if exact and os.path.isfile(exact):
            license_path = Path(exact)
            break
    if license_path is None:
        return None

    try:
        content = read_repository_text(local_path, license_path, errors="replace")[:1000]
    except OSError:
        return None

    content_lower = content.lower()
    if "apache license" in content_lower:
        return "apache-2.0"
    if "mit license" in content_lower or "permission is hereby granted, free of charge" in content_lower:
        return "mit"
    if "bsd 3-clause" in content_lower or "bsd-3-clause" in content_lower:
        return "bsd-3-clause"
    if "isc license" in content_lower:
        return "isc"
    if "mozilla public license" in content_lower:
        return "mpl-2.0"
    if "gnu lesser general public license" in content_lower:
        return "lgpl"
    if "gnu general public license" in content_lower:
        return "gpl"
    if "the unlicense" in content_lower or "this is free and unencumbered software" in content_lower:
        return "unlicense"

    return None


# Package-manager support (OSPS-QA-02.01 applicability)
#
# The control only applies "when the package management system supports it",
# so a project written only in a language with no package manager (shell
# scripts) has nothing to list.  The detection below is deliberately
# conservative: it concludes "unsupported" only when the scan was complete and
# every file it saw is a shell script or a known non-code file (documentation,
# licenses, CI and editor configuration, images).  Anything else, including an
# empty repository, a file in a language nobody listed, or a scan that hit
# either of its limits (entry count or directory depth), is left undetected so
# the control runs and can FAIL.

# Manifests whose presence means a package manager is in use.
_PACKAGE_MANIFEST_NAMES: frozenset[str] = frozenset(
    {
        "package.json",
        "requirements.txt",
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "Pipfile",
        "Cargo.toml",
        "go.mod",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "Gemfile",
        "composer.json",
        "mix.exs",
        "pubspec.yaml",
        "Package.swift",
    }
)

# Source files in languages that have a package manager.
_PACKAGE_MANAGED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs",
        ".java", ".kt", ".kts", ".scala", ".rb", ".php", ".cs", ".csproj",
        ".swift", ".dart", ".ex", ".exs",
    }
)  # fmt: skip

# Files that are not source code in any language.  A script-only conclusion
# requires every file to be a shell script or one of these; any other file
# might be code in a language with a package manager, so it leaves darnit
# uncertain.
_NON_CODE_EXTENSIONS: frozenset[str] = frozenset(
    {
        # documentation
        ".md", ".markdown", ".rst", ".txt", ".adoc", ".asciidoc",
        # images
        ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".bmp",
        # CI, editor and tool configuration, shell completion definitions
        ".yml", ".yaml", ".json", ".toml", ".ini", ".cfg", ".conf", ".completion",
    }
)  # fmt: skip

# Whole file names (lower-cased) that carry no extension of their own.
_NON_CODE_NAMES: frozenset[str] = frozenset(
    {
        "license", "licence", "copying", "notice", "authors", "contributors",
        "maintainers", "codeowners", "changelog", "readme", "dockerfile",
        "makefile", ".gitignore", ".gitattributes", ".editorconfig",
        ".dockerignore", "allowed_signers",
    }
)  # fmt: skip

# Shell scripts: the evidence that a project is script-only.
_SCRIPT_EXTENSIONS: frozenset[str] = frozenset({".sh", ".bash", ".zsh", ".bats"})

_SKIPPED_DIRS: frozenset[str] = frozenset(
    {
        ".git", ".hg", ".svn", "node_modules", "vendor", "venv", ".venv",
        "__pycache__", ".tox", "site-packages", "dist", "build", "target",
    }
)  # fmt: skip

_PACKAGE_SCAN_MAX_DEPTH = 4
_PACKAGE_SCAN_MAX_ENTRIES = 5000


def _python_import_status(path: Path, root: Path, python_files: list[Path]) -> bool | None:
    """Return True for external imports, False for known-local imports, or None if uncertain."""
    try:
        with tokenize.open(path) as source:
            tree = ast.parse(source.read(), filename=str(path))
    except (OSError, SyntaxError, UnicodeDecodeError, LookupError):
        return None

    local_roots = {root}
    parent = path.parent
    while parent != root:
        local_roots.add(parent)
        parent = parent.parent

    def is_local(module: str) -> bool:
        top_level = module.partition(".")[0]
        for base in local_roots:
            package = base / top_level
            if (base / f"{top_level}.py").is_file() or (package / "__init__.py").is_file():
                return True
            if package.is_dir() and any(source.is_relative_to(package) for source in python_files):
                return True
        return False

    def is_external(module: str) -> bool:
        top_level = module.partition(".")[0]
        return top_level not in sys.stdlib_module_names and not is_local(module)

    importlib_aliases = {"importlib"}
    builtins_aliases = {"builtins"}
    import_module_aliases = {"import_module"}
    import_aliases = {"__import__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "importlib":
                    importlib_aliases.add(alias.asname or "importlib")
                elif alias.name == "builtins":
                    builtins_aliases.add(alias.asname or "builtins")
        elif isinstance(node, ast.ImportFrom):
            if node.module == "importlib":
                import_module_aliases.update(
                    alias.asname or alias.name for alias in node.names if alias.name == "import_module"
                )
            elif node.module == "builtins":
                import_aliases.update(alias.asname or alias.name for alias in node.names if alias.name == "__import__")

    dynamic_import_aliases = import_aliases | import_module_aliases
    while True:
        discovered_aliases: set[str] = set()
        for node in ast.walk(tree):
            assignment_value: ast.expr | None
            if isinstance(node, ast.Assign):
                assignment_value = node.value
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                assignment_value = node.value
                targets = [node.target]
            else:
                continue
            dynamic_reference = isinstance(assignment_value, ast.Name) and assignment_value.id in dynamic_import_aliases
            dynamic_reference = dynamic_reference or (
                isinstance(assignment_value, ast.Attribute)
                and (
                    (
                        assignment_value.attr == "import_module"
                        and isinstance(assignment_value.value, ast.Name)
                        and assignment_value.value.id in importlib_aliases
                    )
                    or (
                        assignment_value.attr == "__import__"
                        and isinstance(assignment_value.value, ast.Name)
                        and assignment_value.value.id in builtins_aliases
                    )
                )
            )
            if dynamic_reference:
                discovered_aliases.update(
                    name.id for target in targets for name in ast.walk(target) if isinstance(name, ast.Name)
                )
        new_aliases = discovered_aliases - dynamic_import_aliases
        if not new_aliases:
            break
        dynamic_import_aliases.update(new_aliases)

    uncertain = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(is_external(alias.name) for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module and is_external(node.module):
                return True
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                uncertain = True
                continue
            dynamic_import = isinstance(node.func, ast.Name) and node.func.id in dynamic_import_aliases
            dynamic_import = dynamic_import or (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in {"import_module", "__import__"}
                and isinstance(node.func.value, ast.Name)
                and (
                    (node.func.attr == "import_module" and node.func.value.id in importlib_aliases)
                    or (node.func.attr == "__import__" and node.func.value.id in builtins_aliases)
                )
            )
            if isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) > 1:
                target, name = node.args[:2]
                if (
                    isinstance(name, ast.Constant)
                    and isinstance(name.value, str)
                    and (
                        (
                            name.value == "import_module"
                            and isinstance(target, ast.Name)
                            and target.id in importlib_aliases
                        )
                        or (
                            name.value == "__import__"
                            and isinstance(target, ast.Name)
                            and target.id in builtins_aliases
                        )
                    )
                ):
                    uncertain = True
            if not dynamic_import:
                continue

            module = node.args[0] if node.args else None
            if not isinstance(module, ast.Constant) or not isinstance(module.value, str):
                uncertain = True
                continue
            if module.value.startswith("."):
                continue
            if is_external(module.value):
                return True

    return None if uncertain else False


def _is_non_code_file(name: str, suffix: str) -> bool:
    """True for documentation, licenses, configuration and images."""
    return suffix in _NON_CODE_EXTENSIONS or name.lower() in _NON_CODE_NAMES


def detect_package_manager_support(local_path: str) -> str | None:
    """Detect whether the project is written in something a package manager covers.

    Returns:
        ``"supported"`` if a package manifest, an external Python import, or
        other package-managed source file is present; ``"unsupported"`` if the
        scan was complete and every source file is a shell script or uses only
        the standard library and project-local Python modules; ``None`` if
        uncertain. Only ``"unsupported"`` can make a control not applicable.
    """
    root = Path(local_path)
    if not root.is_dir():
        return None

    seen_script_or_stdlib_python = False
    seen_unclassified = False
    depth_limited = False
    entries = 0
    python_files: list[Path] = []

    for current, dirnames, filenames in os.walk(root):
        depth = len(Path(current).relative_to(root).parts)
        # Sorted so the scan, and a scan that hits the limit, is deterministic.
        descend = sorted(d for d in dirnames if d not in _SKIPPED_DIRS and not d.startswith("."))
        if descend and depth >= _PACKAGE_SCAN_MAX_DEPTH:
            # Directories below the depth limit are never read, so the scan is
            # incomplete: a manifest could be down there.
            depth_limited = True
            descend = []
        dirnames[:] = descend
        for name in sorted(filenames):
            entries += 1
            if entries > _PACKAGE_SCAN_MAX_ENTRIES:
                return None
            if name in _PACKAGE_MANIFEST_NAMES:
                return "supported"
            suffix = Path(name).suffix.lower()
            if suffix == ".py":
                python_files.append(Path(current) / name)
            elif suffix in _PACKAGE_MANAGED_EXTENSIONS:
                return "supported"
            elif suffix in _SCRIPT_EXTENSIONS:
                seen_script_or_stdlib_python = True
            elif not _is_non_code_file(name, suffix):
                seen_unclassified = True

    for source in python_files:
        import_status = _python_import_status(source, root, python_files)
        if import_status is True:
            return "supported"
        if import_status is False:
            seen_script_or_stdlib_python = True
        else:
            seen_unclassified = True

    if seen_script_or_stdlib_python and not seen_unclassified and not depth_limited:
        return "unsupported"
    return None


# Map primary_language to ecosystem names used in TOML when clauses
_LANGUAGE_TO_ECOSYSTEM: dict[str, str] = {
    "python": "python",
    "javascript": "node",
    "typescript": "node",
    "go": "go",
    "rust": "rust",
    "java": "java",
    "ruby": "ruby",
}


def collect_auto_context(
    local_path: str,
    *,
    include_stored: bool = True,
    definitions: Mapping[str, ContextDefinition] | None = None,
    target: str | None = None,
) -> dict[str, Any]:
    """Collect all auto-detectable context. Returns flat dict with canonical keys.

    Only includes keys where detection succeeded. Keys use the same names
    as ``when`` clause keys (e.g. ``platform``, ``ci_provider``). A
    detection of a key its definition marks as requiring judgment
    (``auto_detect = false``) is dropped: detection never concludes such a
    key (feature 042, FR-004).

    With ``include_stored`` (the default), usable values from the context
    resolver (confirmed values) take precedence over detection. Stored
    values without a confirmation are candidates and are never returned
    (feature 042, FR-006). With ``include_stored=False`` only this run's
    detections are returned (feature 040, FR-013a).

    Args:
        local_path: Repository root.
        include_stored: Overlay the resolver's usable values.
        definitions: Context definitions (default: the framework's).
        target: The audited repository (``host/namespace/name``) when the
            operator or the caller named one; it decides ``platform``.
    """
    if definitions is None:
        from darnit.config.context_storage import get_context_definitions

        definitions = get_context_definitions(local_path)

    context: dict[str, Any] = {}
    if include_stored:
        from darnit.config.context_resolve import resolve_context

        context.update(resolve_context(local_path, definitions, detect=False).usable())

    detected: dict[str, Any] = {}
    platform = detect_platform(local_path, target)
    if platform:
        detected["platform"] = platform

    ci_provider = detect_ci_provider(local_path)
    if ci_provider:
        detected["ci_provider"] = ci_provider

    primary_language = detect_primary_language(local_path)
    if primary_language:
        detected["primary_language"] = primary_language
        ecosystem = _LANGUAGE_TO_ECOSYSTEM.get(primary_language)
        if ecosystem:
            detected["detected_ecosystem"] = ecosystem

    # Absent when uncertain: a missing key leaves controls that depend on it
    # running, so only a positive "unsupported" can mark one not applicable.
    package_manager_support = detect_package_manager_support(local_path)
    if package_manager_support:
        detected["package_manager_support"] = package_manager_support

    # Always include languages (even empty list) so when clauses can evaluate
    detected["languages"] = detect_languages(local_path)

    license_type = detect_license_type(local_path)
    if license_type:
        detected["license_type"] = license_type

    for key, value in detected.items():
        definition = definitions.get(key)
        if key not in context and (definition is None or definition.auto_detect):
            context[key] = value

    if context:
        logger.debug("Auto-detected context: %s", context)

    return context


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _get_remote_url(remote_name: str, cwd: str) -> str | None:
    """Get the URL of a named git remote.

    Returns None both when the remote does not exist and when git could not
    be consulted at all -- but only the second case logs. Feature 036: a
    non-zero exit here is git's legitimate answer ("no such remote"), which
    is different in kind from git timing out or not being installed. Warning
    on the former would make every single-remote repo noisy; staying silent
    on the latter is what made a broken git install invisible.
    """
    try:
        result = subprocess.run(
            program_argv(["git", "remote", "get-url", remote_name], cwd),
            capture_output=True,
            text=True,
            cwd=cwd,
            timeout=5,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except subprocess.TimeoutExpired:
        logger.warning(
            "context.platform: git remote lookup for %r timed out "
            "(error_class=timeout); platform detection degraded",
            remote_name,
        )
    except FileNotFoundError:
        logger.warning(
            "context.platform: git binary not found on PATH "
            "(error_class=not_found); platform detection degraded",
        )
    except (subprocess.SubprocessError, OSError) as err:
        logger.warning(
            "context.platform: git remote lookup for %r failed "
            "(error_class=network): %s: %s; platform detection degraded",
            remote_name,
            type(err).__name__,
            err,
        )
    return None


def _extract_hostname(url: str) -> str | None:
    """Extract hostname from a git remote URL (HTTPS or SSH)."""
    # HTTPS: https://github.com/owner/repo.git
    https_match = re.match(r"https?://([^/]+)", url)
    if https_match:
        return https_match.group(1).lower()

    # SSH: git@github.com:owner/repo.git
    ssh_match = re.match(r"[^@]+@([^:]+):", url)
    if ssh_match:
        return ssh_match.group(1).lower()

    return None
