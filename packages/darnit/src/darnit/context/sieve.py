"""Context detection sieve using progressive verification pattern.

This module implements a 4-phase progressive detection pipeline for
context values (maintainers, security contacts, etc.):

1. DETERMINISTIC: Check explicit sources (files, configs)
2. HEURISTIC: Pattern matching + signals (git history, manifests)
3. API: External API calls (GitHub collaborators)
4. COMBINE: Aggregate signals and calculate confidence

This follows the same sieve pattern used for control verification,
but applied to context detection. The goal is to auto-detect values
and show them to the user for confirmation, rather than showing
empty prompts.

Example:
    sieve = ContextSieve()
    result = sieve.detect("maintainers", "/path/to/repo", "owner", "repo")
    if result.confidence >= 0.9:
        # High confidence - can use directly
        maintainers = result.value
    else:
        # Lower confidence - show to user for confirmation
        suggested = result.value
        confidence = result.confidence  # 0.0-1.0 scale
"""

import json
import re
import subprocess
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from darnit.core.logging import get_logger
from darnit.core.repo_files import read_repository_text

from .confidence import (
    ContextSignal,
    SignalSource,
    calculate_confidence,
)
from .security_insights import find_security_insights, maintainers_from_insights, security_contact_from_insights

logger = get_logger("context.sieve")


def _load_security_insights(local_path: str) -> tuple[str, Any] | None:
    """The repository-relative name and parsed content of the Security Insights file.

    None when there is no file, or it cannot be read inside the repository
    or parsed as YAML.
    """
    name = find_security_insights(local_path)
    if name is None:
        return None
    try:
        return name, yaml.safe_load(read_repository_text(local_path, Path(local_path) / name))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        logger.debug(f"Error reading {name}: {e}")
        return None


@dataclass
class ContextDetectionResult:
    """Result from context detection sieve.

    Attributes:
        key: The context key (e.g., "maintainers")
        value: The detected value(s)
        confidence: Combined confidence score (0.0-1.0)
        signals: All detection signals
        needs_confirmation: Whether user should confirm
        auto_detected: True if value was auto-detected (not from storage)
        reasoning: Human-readable explanation
    """

    key: str
    value: Any
    confidence: float
    signals: list[ContextSignal] = field(default_factory=list)
    needs_confirmation: bool = True
    auto_detected: bool = True
    reasoning: str = ""

    @property
    def is_high_confidence(self) -> bool:
        """Check if confidence is high enough to use without confirmation."""
        return self.confidence >= 0.9

    @property
    def is_usable(self) -> bool:
        """Check if there's a usable value."""
        if self.value is None:
            return False
        if isinstance(self.value, (list, dict, str)):
            return len(self.value) > 0
        return True


class ContextSieve:
    """Progressive context detection using sieve pattern.

    Runs detection phases in order:
    1. Deterministic (explicit files)
    2. Heuristic (patterns, git history)
    3. API (GitHub)
    4. Combine signals

    If a deterministic source provides high-confidence data,
    later phases may be skipped.
    """

    # Confidence threshold to skip further phases
    HIGH_CONFIDENCE_THRESHOLD = 0.9

    def __init__(self):
        """Initialize the context sieve."""
        # Registry of detection methods by context key
        self._detectors: dict[str, dict[str, Callable]] = {
            "maintainers": {
                "deterministic": self._detect_maintainers_deterministic,
                "heuristic": self._detect_maintainers_heuristic,
                "api": self._detect_maintainers_api,
            },
            "security_contact": {
                "deterministic": self._detect_security_contact_deterministic,
                "heuristic": self._detect_security_contact_heuristic,
            },
            "governance_model": {
                "deterministic": self._detect_governance_deterministic,
            },
            "required_status_checks": {
                "api": self._detect_status_checks_api,
            },
        }

    @staticmethod
    def _api_is_github(local_path: str) -> bool:
        """Whether the checkout is on GitHub, or names no host at all.

        The API phase addresses ``/repos/{owner}/{repo}`` on GitHub. A
        checkout whose origin is on another host (or a lookalike) must not
        reach it (#1111).
        """
        from darnit.core.utils import detect_checkout_identity
        from darnit.trust.identity import is_github_identity

        hint = detect_checkout_identity(local_path)
        return hint is None or is_github_identity(hint.canonical)

    def detect(
        self,
        key: str,
        local_path: str,
        owner: str | None = None,
        repo: str | None = None,
    ) -> ContextDetectionResult:
        """Run the sieve pipeline for a context key.

        Args:
            key: Context key to detect (e.g., "maintainers")
            local_path: Path to the repository
            owner: GitHub owner (optional, needed for API phase)
            repo: GitHub repo name (optional, needed for API phase)

        Returns:
            ContextDetectionResult with detected value and confidence
        """
        logger.debug(f"Starting context detection for '{key}'")
        signals: list[ContextSignal] = []

        detectors = self._detectors.get(key, {})
        if not detectors:
            logger.warning(f"No detectors registered for context key '{key}'")
            return ContextDetectionResult(
                key=key,
                value=None,
                confidence=0.0,
                signals=[],
                needs_confirmation=True,
                reasoning=f"No detection methods available for '{key}'",
            )

        # Phase 1: Deterministic
        if "deterministic" in detectors:
            try:
                deterministic_signals = detectors["deterministic"](local_path)
                signals.extend(deterministic_signals)
                logger.debug(f"Deterministic phase: {len(deterministic_signals)} signals")

                # Check if we have high-confidence result
                if deterministic_signals:
                    combined = calculate_confidence(deterministic_signals)
                    if combined.confidence >= self.HIGH_CONFIDENCE_THRESHOLD:
                        logger.debug(
                            f"High-confidence deterministic result: {combined.confidence:.0%}"
                        )
                        return ContextDetectionResult(
                            key=key,
                            value=combined.value,
                            confidence=combined.confidence,
                            signals=deterministic_signals,
                            needs_confirmation=False,
                            reasoning=combined.reasoning,
                        )
            except Exception as e:
                logger.warning(f"Deterministic detection failed for '{key}': {e}")

        # Phase 2: Heuristic
        if "heuristic" in detectors:
            try:
                heuristic_signals = detectors["heuristic"](local_path)
                signals.extend(heuristic_signals)
                logger.debug(f"Heuristic phase: {len(heuristic_signals)} signals")
            except Exception as e:
                logger.warning(f"Heuristic detection failed for '{key}': {e}")

        # Phase 3: API (requires owner/repo addressing a GitHub repository)
        if "api" in detectors and owner and repo and self._api_is_github(local_path):
            try:
                api_signals = detectors["api"](local_path, owner, repo)
                signals.extend(api_signals)
                logger.debug(f"API phase: {len(api_signals)} signals")
            except Exception as e:
                logger.warning(f"API detection failed for '{key}': {e}")

        # Phase 4: Combine all signals
        if not signals:
            return ContextDetectionResult(
                key=key,
                value=None,
                confidence=0.0,
                signals=[],
                needs_confirmation=True,
                reasoning="No detection signals found",
            )

        combined = calculate_confidence(signals)

        return ContextDetectionResult(
            key=key,
            value=combined.value,
            confidence=combined.confidence,
            signals=signals,
            needs_confirmation=combined.confidence < self.HIGH_CONFIDENCE_THRESHOLD,
            reasoning=combined.reasoning,
        )

    # =========================================================================
    # Maintainers Detection
    # =========================================================================

    def _detect_maintainers_deterministic(self, local_path: str) -> list[ContextSignal]:
        """Detect maintainers from explicit files.

        Sources:
        - MAINTAINERS.md / MAINTAINERS
        - CODEOWNERS
        """
        signals = []
        path = Path(local_path)

        # Check MAINTAINERS.md or MAINTAINERS
        for filename in ["MAINTAINERS.md", "MAINTAINERS", "maintainers.md"]:
            filepath = path / filename
            if filepath.exists():
                try:
                    content = read_repository_text(local_path, filepath)
                    maintainers = self._parse_maintainers_file(content)
                    if maintainers:
                        signals.append(ContextSignal(
                            source=SignalSource.EXPLICIT_FILE,
                            value=maintainers,
                            raw_confidence=0.95,
                            method=f"Parsed {filename}",
                            evidence={"file": filename, "count": len(maintainers)},
                        ))
                        logger.debug(f"Found {len(maintainers)} maintainers in {filename}")
                except Exception as e:
                    logger.debug(f"Error reading {filename}: {e}")

        # Check CODEOWNERS
        for codeowners_path in [".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"]:
            filepath = path / codeowners_path
            if filepath.exists():
                try:
                    content = read_repository_text(local_path, filepath)
                    owners = self._parse_codeowners(content)
                    if owners:
                        signals.append(ContextSignal(
                            source=SignalSource.EXPLICIT_FILE,
                            value=owners,
                            raw_confidence=0.85,  # Slightly lower - CODEOWNERS may have specific paths
                            method=f"Parsed {codeowners_path}",
                            evidence={"file": codeowners_path, "count": len(owners)},
                        ))
                        logger.debug(f"Found {len(owners)} owners in {codeowners_path}")
                except Exception as e:
                    logger.debug(f"Error reading {codeowners_path}: {e}")

        signals.extend(self._maintainers_from_security_insights(local_path))
        return signals

    def _maintainers_from_security_insights(self, local_path: str) -> list[ContextSignal]:
        """Propose the maintainers an OpenSSF Security Insights file names (#497).

        Only entries naming a GitHub account unambiguously become handles
        (security_insights.maintainers_from_insights). Like the contact, the
        signal becomes a candidate labelled with the file, never the value.
        """
        loaded = _load_security_insights(local_path)
        if loaded is None:
            return []
        name, data = loaded
        maintainers = maintainers_from_insights(data)
        if not maintainers:
            return []
        return [
            ContextSignal(
                source=SignalSource.EXPLICIT_FILE,
                value=maintainers,
                # Below MAINTAINERS.md (0.95): the file is a project
                # declaration, but only its GitHub-linked members are read.
                raw_confidence=0.9,
                method=f"Parsed {name}",
                evidence={"file": name, "count": len(maintainers)},
            )
        ]

    def _detect_maintainers_heuristic(self, local_path: str) -> list[ContextSignal]:
        """Detect maintainers from heuristic sources.

        Sources:
        - package.json author/contributors
        - pyproject.toml authors
        - Git commit history (top contributors)
        """
        signals = []
        path = Path(local_path)

        # Check package.json
        package_json = path / "package.json"
        if package_json.exists():
            try:
                data = json.loads(read_repository_text(local_path, package_json))
                authors = []

                # Get author
                author = data.get("author")
                if author:
                    if isinstance(author, str):
                        # Parse "Name <email>" format
                        match = re.match(r"([^<]+)", author)
                        if match:
                            authors.append(match.group(1).strip())
                    elif isinstance(author, dict):
                        if author.get("name"):
                            authors.append(author["name"])

                # Get contributors
                contributors = data.get("contributors", [])
                for contrib in contributors:
                    if isinstance(contrib, str):
                        match = re.match(r"([^<]+)", contrib)
                        if match:
                            authors.append(match.group(1).strip())
                    elif isinstance(contrib, dict):
                        if contrib.get("name"):
                            authors.append(contrib["name"])

                if authors:
                    signals.append(ContextSignal(
                        source=SignalSource.PROJECT_MANIFEST,
                        value=authors,
                        raw_confidence=0.75,
                        method="Parsed package.json author/contributors",
                        evidence={"file": "package.json", "count": len(authors)},
                    ))
            except Exception as e:
                logger.debug(f"Error parsing package.json: {e}")

        # Check pyproject.toml
        pyproject = path / "pyproject.toml"
        if pyproject.exists():
            try:
                import tomllib
            except ImportError:
                try:
                    import tomli as tomllib
                except ImportError:
                    tomllib = None

            if tomllib:
                try:
                    data = tomllib.loads(read_repository_text(local_path, pyproject))
                    authors = []

                    # Get authors from [project] section
                    project = data.get("project", {})
                    for author in project.get("authors", []):
                        if isinstance(author, dict) and author.get("name"):
                            authors.append(author["name"])
                        elif isinstance(author, str):
                            authors.append(author)

                    # Get maintainers from [project] section
                    for maintainer in project.get("maintainers", []):
                        if isinstance(maintainer, dict) and maintainer.get("name"):
                            authors.append(maintainer["name"])
                        elif isinstance(maintainer, str):
                            authors.append(maintainer)

                    if authors:
                        signals.append(ContextSignal(
                            source=SignalSource.PROJECT_MANIFEST,
                            value=list(set(authors)),  # Dedupe
                            raw_confidence=0.75,
                            method="Parsed pyproject.toml authors/maintainers",
                            evidence={"file": "pyproject.toml", "count": len(authors)},
                        ))
                except Exception as e:
                    logger.debug(f"Error parsing pyproject.toml: {e}")

        # Get top contributors from git history
        try:
            contributors = self._get_git_contributors(local_path, limit=5)
            if contributors:
                signals.append(ContextSignal(
                    source=SignalSource.GIT_HISTORY,
                    value=contributors,
                    raw_confidence=0.65,
                    method="Top contributors from git log",
                    evidence={"count": len(contributors)},
                ))
        except Exception as e:
            logger.debug(f"Error getting git contributors: {e}")

        return signals

    def _detect_maintainers_api(
        self,
        local_path: str,
        owner: str,
        repo: str,
    ) -> list[ContextSignal]:
        """Detect maintainers from GitHub API.

        Sources:
        - Repository collaborators with admin/maintain permissions
        """
        signals = []

        try:
            result = subprocess.run(
                [
                    "gh", "api", f"/repos/{owner}/{repo}/collaborators",
                    "--jq",
                    '[.[] | select(.permissions.admin == true or .permissions.maintain == true) | .login] | unique',
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )

            if result.returncode == 0:
                maintainers = json.loads(result.stdout.strip())
                if maintainers:
                    # Format as @username
                    formatted = [f"@{m}" for m in maintainers]
                    signals.append(ContextSignal(
                        source=SignalSource.GITHUB_API,
                        value=formatted,
                        raw_confidence=0.7,
                        method="GitHub collaborators API (admin/maintain permissions)",
                        evidence={
                            "api": f"/repos/{owner}/{repo}/collaborators",
                            "count": len(formatted),
                        },
                    ))
        except subprocess.TimeoutExpired:
            logger.warning("GitHub API timed out")
        except (subprocess.SubprocessError, json.JSONDecodeError) as e:
            logger.debug(f"GitHub API call failed: {e}")

        return signals

    # =========================================================================
    # Security Contact Detection
    # =========================================================================

    def _detect_security_contact_deterministic(self, local_path: str) -> list[ContextSignal]:
        """Detect security contact from SECURITY.md."""
        signals = []
        path = Path(local_path)

        for filename in ["SECURITY.md", "security.md", ".github/SECURITY.md"]:
            filepath = path / filename
            if filepath.exists():
                try:
                    content = read_repository_text(local_path, filepath)
                    contact = self._parse_security_contact(content)
                    if contact:
                        signals.append(ContextSignal(
                            source=SignalSource.EXPLICIT_FILE,
                            value=contact,
                            raw_confidence=0.9,
                            method=f"Parsed {filename}",
                            evidence={"file": filename},
                        ))
                except Exception as e:
                    logger.debug(f"Error reading {filename}: {e}")

        signals.extend(self._security_contact_from_security_insights(local_path))
        return signals

    def _security_contact_from_security_insights(self, local_path: str) -> list[ContextSignal]:
        """Propose the contact an OpenSSF Security Insights file names (#497).

        A signal, like the SECURITY.md one: the resolver turns it into a
        candidate labelled with the repository-relative file name, never the
        key's value (framework-design.md 7.12).
        """
        loaded = _load_security_insights(local_path)
        if loaded is None:
            return []
        name, data = loaded
        contact = security_contact_from_insights(data)
        if not contact:
            return []
        return [
            ContextSignal(
                source=SignalSource.EXPLICIT_FILE,
                value=contact,
                raw_confidence=0.9,
                method=f"Parsed {name}",
                evidence={"file": name},
            )
        ]

    def _detect_security_contact_heuristic(self, local_path: str) -> list[ContextSignal]:
        """Detect security contact from README or other files."""
        signals = []
        path = Path(local_path)

        # Check README for security section
        for filename in ["README.md", "README", "readme.md"]:
            filepath = path / filename
            if filepath.exists():
                try:
                    content = read_repository_text(local_path, filepath)
                    # Look for security section
                    security_section = re.search(
                        r"(?:^|\n)#+\s*Security[^\n]*\n([\s\S]*?)(?=\n#+|\Z)",
                        content,
                        re.IGNORECASE,
                    )
                    if security_section:
                        section_content = security_section.group(1)
                        contact = self._parse_security_contact(section_content)
                        if contact:
                            signals.append(ContextSignal(
                                source=SignalSource.PATTERN_MATCH,
                                value=contact,
                                raw_confidence=0.6,
                                method=f"Security section in {filename}",
                                evidence={"file": filename},
                            ))
                except Exception as e:
                    logger.debug(f"Error reading {filename}: {e}")

        return signals

    # =========================================================================
    # Governance Model Detection
    # =========================================================================

    def _detect_governance_deterministic(self, local_path: str) -> list[ContextSignal]:
        """Detect governance model from GOVERNANCE.md."""
        signals = []
        path = Path(local_path)

        for filename in ["GOVERNANCE.md", "governance.md"]:
            filepath = path / filename
            if filepath.exists():
                try:
                    content = read_repository_text(local_path, filepath)
                    model = self._parse_governance_model(content)
                    if model:
                        signals.append(ContextSignal(
                            source=SignalSource.EXPLICIT_FILE,
                            value=model,
                            raw_confidence=0.9,
                            method=f"Detected from {filename}",
                            evidence={"file": filename},
                        ))
                except Exception as e:
                    logger.debug(f"Error reading {filename}: {e}")

        return signals

    # =========================================================================
    # Parsing Helpers
    # =========================================================================

    def _parse_maintainers_file(self, content: str) -> list[str]:
        """Parse maintainer handles from MAINTAINERS.md content.

        Returns only ``@username`` handles. Email addresses are stripped
        before matching so a domain (``realcorp`` in ``alice@realcorp.io``)
        is never read as a handle, and display names are left out: a bare
        name is not a GitHub handle, and GitHub rejects it as a code owner.
        """
        # Strip email addresses first: the @ in alice@example.com is never a
        # handle, and without this its domain would match the handle pattern.
        no_emails = re.sub(
            r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "", content
        )

        # Pattern for @username. The lookbehind keeps the @ of any surviving
        # address-like text (e.g. user@localhost) from matching as a handle.
        at_mentions = re.findall(r"(?<![\w.])@([a-zA-Z0-9][-a-zA-Z0-9]*)", no_emails)
        maintainers = [f"@{m}" for m in at_mentions]

        # Dedupe while preserving order
        seen = set()
        unique = []
        for m in maintainers:
            m_lower = m.lower().lstrip("@")
            if m_lower not in seen:
                seen.add(m_lower)
                unique.append(m)

        return unique

    def _parse_codeowners(self, content: str) -> list[str]:
        """Parse owners from CODEOWNERS file.

        Returns unique owners from all rules.
        """
        owners = set()

        for line in content.split("\n"):
            # Skip comments and empty lines
            line = line.strip()
            if not line or line.startswith("#"):
                continue

            # Split path from owners
            parts = line.split()
            if len(parts) >= 2:
                # All parts after the first are owners
                for owner in parts[1:]:
                    if owner.startswith("@"):
                        owners.add(owner)

        return sorted(owners)

    def _parse_security_contact(self, content: str) -> str | None:
        """Parse security contact from content.

        Looks for:
        - Email addresses (especially security@...)
        - Mailto links
        - "Report to" patterns
        """
        # Pattern for security-related emails
        security_emails = re.findall(
            r"security[@][-a-zA-Z0-9.]+\.[a-zA-Z]{2,}",
            content,
            re.IGNORECASE,
        )
        if security_emails:
            return security_emails[0]

        # Pattern for any email after "report" or "contact"
        report_emails = re.findall(
            r"(?:report|contact|email|notify)[^@]*?([-a-zA-Z0-9.]+@[-a-zA-Z0-9.]+\.[a-zA-Z]{2,})",
            content,
            re.IGNORECASE,
        )
        if report_emails:
            return report_emails[0]

        # Any email address
        any_emails = re.findall(
            r"[-a-zA-Z0-9.]+@[-a-zA-Z0-9.]+\.[a-zA-Z]{2,}",
            content,
        )
        if any_emails:
            return any_emails[0]

        return None

    def _parse_governance_model(self, content: str) -> str | None:
        """Detect governance model type from GOVERNANCE.md content."""
        content_lower = content.lower()

        # Check for common governance patterns
        if "bdfl" in content_lower or "benevolent dictator" in content_lower:
            return "bdfl"
        elif "steering committee" in content_lower or "technical committee" in content_lower:
            return "committee"
        elif "meritocracy" in content_lower or "meritocratic" in content_lower:
            return "meritocracy"
        elif "consensus" in content_lower:
            return "consensus"
        elif "founder" in content_lower and "lead" in content_lower:
            return "founder-led"

        return "documented"  # Has governance doc but unclear model

    def _get_git_contributors(self, local_path: str, limit: int = 5) -> list[str]:
        """Get top contributors from git history.

        Extracts GitHub usernames where possible (from noreply emails),
        otherwise returns 'Name <email>' for identification.
        """
        try:
            # Get top contributors by commit count
            result = subprocess.run(
                [
                    "git", "shortlog", "-sne", "--no-merges", "HEAD",
                ],
                cwd=local_path,
                capture_output=True,
                text=True,
                timeout=30,
            )

            if result.returncode != 0:
                return []

            bot_names = {"dependabot[bot]", "github-actions[bot]", "renovate[bot]"}
            contributors = []
            for line in result.stdout.strip().split("\n")[:limit * 2]:
                if not line.strip():
                    continue
                # Format: "   123\tName <email>"
                match = re.match(r"\s*\d+\s+(.+?)\s*<(.+?)>", line)
                if not match:
                    continue
                name = match.group(1).strip()
                email = match.group(2).strip()

                if name in bot_names or "[bot]" in name:
                    continue

                # Try to extract GitHub username from noreply email
                # Format: 12345+username@users.noreply.github.com
                # or:     username@users.noreply.github.com
                noreply_match = re.match(
                    r"(?:\d+\+)?([^@]+)@users\.noreply\.github\.com", email
                )
                if noreply_match:
                    username = f"@{noreply_match.group(1)}"
                    if username not in contributors:
                        contributors.append(username)
                else:
                    # Return name + email so the LLM has real data
                    entry = f"{name} <{email}>"
                    if entry not in contributors:
                        contributors.append(entry)

                if len(contributors) >= limit:
                    break

            return contributors
        except (subprocess.TimeoutExpired, subprocess.SubprocessError):
            return []

    # =========================================================================
    # Required Status Checks Detection
    # =========================================================================

    def _detect_status_checks_api(
        self,
        local_path: str,
        owner: str,
        repo: str,
    ) -> list[ContextSignal]:
        """Detect status check names seen on recent merged PRs via GitHub API.

        Queries recently updated closed PRs, sorts merged PRs by ``merged_at``
        newest first, inspects up to five of them, and collects all check names
        that ran (regardless of conclusion). Records per-check PR counts and how
        many inspected PRs had no check data in signal evidence. Falls back to the
        default branch's latest commit when no merged PR checks exist.
        """
        signals = []

        from darnit.core.utils import gh_api_with_status

        def _merged_at_key(pr: dict[str, Any]) -> tuple[datetime, int]:
            raw = str(pr.get("merged_at") or "")
            try:
                dt = datetime.fromisoformat(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
            except ValueError:
                dt = datetime.min.replace(tzinfo=UTC)
            num = pr.get("number")
            return (dt, num if isinstance(num, int) else 0)

        def _get_checks(sha: str) -> set[str]:
            checks: set[str] = set()
            page = 1
            seen_runs = 0
            while True:
                cr_endpoint = f"/repos/{owner}/{repo}/commits/{sha}/check-runs?per_page=100&page={page}"
                cr_body, cr_status, _ = gh_api_with_status(cr_endpoint)
                if cr_status != 200 or not isinstance(cr_body, dict):
                    break
                cr_list = cr_body.get("check_runs", [])
                for cr in cr_list:
                    if isinstance(cr, dict):
                        name = cr.get("name")
                        if name:
                            checks.add(name)
                total = cr_body.get("total_count", 0)
                seen_runs += len(cr_list)
                if not cr_list or seen_runs >= total or len(cr_list) < 100:
                    break
                page += 1
                if page > 5:
                    break

            st_endpoint = f"/repos/{owner}/{repo}/commits/{sha}/status?per_page=100"
            st_body, st_status, _ = gh_api_with_status(st_endpoint)
            if st_status == 200 and isinstance(st_body, dict):
                for st in st_body.get("statuses", []):
                    if isinstance(st, dict):
                        ctx = st.get("context")
                        if ctx:
                            checks.add(ctx)
            return checks

        try:
            endpoint = f"/repos/{owner}/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=100"
            body, status, error = gh_api_with_status(endpoint)
            merged_prs: list[dict[str, Any]] = []
            if status == 200 and isinstance(body, list):
                candidates = [
                    pr
                    for pr in body
                    if isinstance(pr, dict)
                    and pr.get("merged_at")
                    and isinstance(pr.get("head"), dict)
                    and pr["head"].get("sha")
                ]
                candidates.sort(key=_merged_at_key, reverse=True)
                merged_prs = candidates[:5]

            if merged_prs:
                all_checks: set[str] = set()
                pr_counts: Counter[str] = Counter()
                pr_numbers: list[int] = []
                prs_without_check_data = 0
                for pr in merged_prs:
                    head_sha = pr["head"]["sha"]
                    pr_num = pr.get("number")
                    checks_for_pr = _get_checks(head_sha)
                    if checks_for_pr:
                        if pr_num is not None:
                            pr_numbers.append(pr_num)
                        all_checks.update(checks_for_pr)
                        for c in checks_for_pr:
                            pr_counts[c] += 1
                    else:
                        prs_without_check_data += 1

                if all_checks:
                    checks_list = sorted(all_checks)
                    if len(pr_numbers) == 1:
                        method = f"Checks seen on PR #{pr_numbers[0]}"
                    else:
                        pr_nums_str = ", ".join(f"#{n}" for n in pr_numbers)
                        method = f"Checks seen on PRs {pr_nums_str}"
                    signals.append(
                        ContextSignal(
                            source=SignalSource.GITHUB_API,
                            value=checks_list,
                            raw_confidence=0.9,
                            method=method,
                            evidence={
                                "pr_numbers": pr_numbers,
                                "prs_without_check_data": prs_without_check_data,
                                "checks": checks_list,
                                "pr_counts": dict(pr_counts),
                                "count": len(checks_list),
                            },
                        )
                    )

            if not signals:
                c_endpoint = f"/repos/{owner}/{repo}/commits?per_page=1"
                c_body, c_status, _ = gh_api_with_status(c_endpoint)
                if c_status == 200 and isinstance(c_body, list) and c_body:
                    c_sha = c_body[0].get("sha")
                    if c_sha:
                        checks = _get_checks(c_sha)
                        if checks:
                            checks_list = sorted(checks)
                            signals.append(
                                ContextSignal(
                                    source=SignalSource.GITHUB_API,
                                    value=checks_list,
                                    raw_confidence=0.9,
                                    method="Checks seen on default branch",
                                    evidence={
                                        "commit_sha": c_sha,
                                        "checks": checks_list,
                                        "count": len(checks_list),
                                    },
                                )
                            )
        except Exception as e:
            logger.debug(f"GitHub API status check detection failed: {e}")

        return signals


# Singleton instance
_sieve_instance: ContextSieve | None = None


def get_context_sieve() -> ContextSieve:
    """Get the singleton context sieve instance."""
    global _sieve_instance
    if _sieve_instance is None:
        _sieve_instance = ContextSieve()
    return _sieve_instance


__all__ = [
    "ContextSieve",
    "ContextDetectionResult",
    "get_context_sieve",
]
