"""CNCF .project/ specification reader and writer.

This module implements reading and writing of .project/project.yaml files
following the CNCF .project/ specification.

Specification: https://github.com/cncf/automation/tree/main/utilities/dot-project
Schema version written to new files: 1.0.0 (upstream's `schema_version`; issue #502)
Reader reconciled against the upstream `types.go` recorded in `.github/dot-project-spec-hash.txt`

The reader is tolerant of unknown fields for forward compatibility with
spec evolution. Required fields are validated per the CNCF types.go struct.

Example:
    from darnit.context.dot_project import DotProjectReader, DotProjectWriter

    # Read project metadata
    reader = DotProjectReader("/path/to/repo")
    if reader.exists():
        config = reader.read()
        print(config.name)
        print(config.maintainers)

    # Write updates (preserving comments)
    writer = DotProjectWriter("/path/to/repo")
    writer.update({"security": {"policy": {"path": "SECURITY.md"}}})

Reconciliation history
----------------------
- 1.1.0 -> 1.2.0 (feature 030-dot-project-spec-sync, 2026-08-15):
    * `project_lead`: accepts scalar or list per upstream `StringOrSlice`;
      collapses to the first non-empty string element for the existing
      scalar attribute on `ProjectConfig`.
    * `package_managers[*]`: accepts scalar or list per upstream
      `StringOrSlice`; collapses to the first non-empty string element per
      registry key.
    * `cncf_slack_channel`: deprecated upstream; darnit still populates the
      existing scalar attribute from the old YAML key and emits
      `DeprecationWarning` naming the replacement `slack_channels` and the
      version (1.2.0) that carries the alias. Alias will be removed in the
      release immediately following 1.2.0 (feature 030 Q2).
    * `slack_channels`: new upstream field. Parsed via the existing
      unknown-field catch-all into `ProjectConfig._extra["slack_channels"]`.
      Not projected onto any `ProjectConfig` attribute (feature 030 Q1:
      parse-only scope).
- 1.3.0 -> 1.4.0 (issue #397, 2026-08-26):
    * `maintainers.yaml` `teams[*].managed`: new upstream `Team.Managed
      *bool` (nil defaults to managed; false excludes from CNCF resource
      automation). Darnit does not consume this attribute today; parsed
      via the existing unknown-field catch-all in
      `_parse_maintainer_teams` into `MaintainerTeam._extra["managed"]`
      (NEW-IGNORED). No new attribute on `MaintainerTeam`.
- 1.4.0 -> 1.0.0 (issue #502, 2026-09):
    * `DOT_PROJECT_SPEC_VERSION` is now upstream's own `schema_version`
      (`1.0.0`), the value a new `project.yaml` declares, so files darnit
      writes validate against upstream tooling. The earlier values
      (1.1.0 -> 1.4.0) were darnit-internal reconcile counters; the
      tracked-hash file alone records which upstream `types.go` the reader
      was reconciled against (feature 030, FR-004 as amended).
"""

from __future__ import annotations

import logging
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from darnit.core.repo_files import open_in_repository

if TYPE_CHECKING:
    from darnit.stores.protocols import ProjectStateStore

logger = logging.getLogger(__name__)

# The schema_version a new project.yaml declares: upstream CNCF dot-project's own
# version (issue #502). It changes only when upstream publishes a new schema version;
# reconciliations of the reader against upstream's types.go update the tracked-hash
# file (.github/dot-project-spec-hash.txt), not this value.
DOT_PROJECT_SPEC_VERSION = "1.0.0"
DOT_PROJECT_SPEC_URL = "https://github.com/cncf/automation/tree/main/utilities/dot-project"

# Reconciliation history
#  - 1.1.0 -> 1.2.0 (feature 030-dot-project-spec-sync, 2026-08-14):
#      * project_lead: accepts scalar or list; collapses to first.
#      * package_managers[*]: accepts scalar or list; collapses to first.
#      * cncf_slack_channel: deprecated upstream, alias with warning until 1.3.0.
#      * slack_channels: parsed and ignored (NEW-IGNORED).
#  - 1.2.0 -> 1.3.0 (issue #385, 2026-08-23):
#      * repositories[*]: accepts either a plain string OR the new
#        {url, tags, primary} object form (upstream commit
#        cncf/automation@bd7fec94, feat: add RepositoryEntry). Reader
#        collapses to the URL (str) so `ProjectConfig.repositories`
#        stays `list[str]`; tags/primary metadata is dropped for now
#        and can be promoted to a structured RepositoryEntry dataclass
#        in a future reconcile once a control needs it.
#      * `cncf_slack_channel` deprecation alias retained (removal is
#        tracked for a later reconcile, not yet scheduled).
#  - 1.3.0 -> 1.4.0 (issue #397, 2026-08-26):
#      * maintainers.yaml `teams[*].managed`: new upstream `Team.Managed
#        *bool` field. Nil means managed; false excludes from CNCF
#        resource automation. Darnit does not consume this today, so
#        it is parsed by `_parse_maintainer_teams`'s existing unknown-
#        field catch-all into `MaintainerTeam._extra["managed"]`
#        (NEW-IGNORED). Adds no attribute to `MaintainerTeam`.
#      * `cncf_slack_channel` deprecation alias retained.
#  - 1.4.0 -> 1.0.0 (issue #502, 2026-09):
#      * DOT_PROJECT_SPEC_VERSION is upstream's schema_version from here on;
#        earlier values were darnit-internal reconcile counters. Upstream
#        drift is tracked by .github/dot-project-spec-hash.txt only.


@dataclass
class FileReference:
    """Reference to a file path within the repository."""

    path: str


@dataclass
class MaintainerEntry:
    """Individual maintainer with optional structured fields.

    Supports both simple handles and the CNCF structured format
    with handle, email, role, and title.
    """

    handle: str = ""
    email: str = ""
    role: str = ""
    title: str = ""
    name: str = ""

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class MaintainerTeam:
    """Team-based maintainer grouping from CNCF teams format.

    Used in maintainers.yaml with the structure:
    teams:
      - name: "maintainers"
        members:
          - handle: "@alice"
            email: "alice@example.com"
    """

    name: str = ""
    members: list[MaintainerEntry] = field(default_factory=list)

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class MaintainerLifecycle:
    """Maintainer lifecycle configuration."""

    onboarding_doc: FileReference | None = None
    progression_ladder: FileReference | None = None
    offboarding_policy: FileReference | None = None
    mentoring_program: list[str] = field(default_factory=list)

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class IdentityType:
    """Identity/contributor agreement type configuration."""

    has_dco: bool = False
    has_cla: bool = False
    dco_url: FileReference | None = None
    cla_url: FileReference | None = None

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class LandscapeConfig:
    """CNCF Landscape placement configuration."""

    category: str = ""
    subcategory: str = ""

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class SecurityContact:
    """Security contact information.

    Supports both the CNCF struct format (email + advisory_url)
    and the legacy plain-string format for backward compatibility.
    """

    email: str = ""
    advisory_url: str = ""

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class SecurityConfig:
    """Security section of .project/project.yaml."""

    policy: FileReference | None = None
    threat_model: FileReference | None = None
    contact: SecurityContact | str | None = None

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class GovernanceConfig:
    """Governance section of .project/project.yaml."""

    contributing: FileReference | None = None
    codeowners: FileReference | None = None
    governance_doc: FileReference | None = None
    gitvote_config: FileReference | None = None
    vendor_neutrality_statement: FileReference | None = None
    decision_making_process: FileReference | None = None
    roles_and_teams: FileReference | None = None
    code_of_conduct: FileReference | None = None
    sub_project_list: FileReference | None = None
    sub_project_docs: FileReference | None = None
    contributor_ladder: FileReference | None = None
    change_process: FileReference | None = None
    comms_channels: FileReference | None = None
    community_calendar: FileReference | None = None
    contributor_guide: FileReference | None = None
    maintainer_lifecycle: MaintainerLifecycle | None = None

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class LegalConfig:
    """Legal section of .project/project.yaml."""

    license: FileReference | None = None
    identity_type: IdentityType | None = None

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class DocumentationConfig:
    """Documentation section of .project/project.yaml."""

    readme: FileReference | None = None
    support: FileReference | None = None
    architecture: FileReference | None = None
    api: FileReference | None = None

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Audit:
    """Audit record in .project/project.yaml."""

    date: str | None = None
    url: str | None = None
    type: str | None = None

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class MaturityEntry:
    """Maturity log entry in .project/project.yaml."""

    phase: str | None = None
    date: str | None = None
    issue: str | None = None

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExtensionConfig:
    """Extension configuration for third-party tools."""

    metadata: dict[str, Any] = field(default_factory=dict)
    config: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProjectConfig:
    """Complete .project/project.yaml configuration.

    This dataclass maps to the CNCF .project/ specification types.go struct.
    All fields except name and repositories are optional.
    Unknown fields are preserved in _extra for forward compatibility.
    """

    # Required fields
    name: str = ""
    repositories: list[str] = field(default_factory=list)

    # Optional core fields
    description: str = ""
    schema_version: str = ""
    type: str = ""
    slug: str = ""
    project_lead: str = ""
    cncf_slack_channel: str = ""
    website: str = ""
    artwork: str = ""

    # Optional file reference fields
    adopters: FileReference | None = None

    # Optional list fields
    mailing_lists: list[str] = field(default_factory=list)
    maturity_log: list[MaturityEntry] = field(default_factory=list)
    audits: list[Audit] = field(default_factory=list)

    # Optional map fields
    social: dict[str, str] = field(default_factory=dict)
    package_managers: dict[str, str] = field(default_factory=dict)

    # Optional structured sections
    security: SecurityConfig | None = None
    governance: GovernanceConfig | None = None
    legal: LegalConfig | None = None
    documentation: DocumentationConfig | None = None
    landscape: LandscapeConfig | None = None

    # Extensions (PR #131)
    extensions: dict[str, ExtensionConfig] = field(default_factory=dict)

    # Maintainers (from project.yaml or maintainers.yaml)
    maintainers: list[str] = field(default_factory=list)

    # Structured maintainer data (teams format from CNCF)
    maintainer_teams: list[MaintainerTeam] = field(default_factory=list)
    maintainer_entries: list[MaintainerEntry] = field(default_factory=list)
    maintainer_org: str = ""
    maintainer_project_id: str = ""

    # Allow unknown fields for forward compatibility
    _extra: dict[str, Any] = field(default_factory=dict)

    # Track source file for write-back
    _source_path: Path | None = None

    def is_valid(self) -> tuple[bool, list[str]]:
        """Check if required fields are present.

        Returns:
            Tuple of (is_valid, list of missing field names)
        """
        missing = []
        if not self.name:
            missing.append("name")
        if not self.repositories:
            missing.append("repositories")
        return len(missing) == 0, missing


class DotProjectReader:
    """Reader for .project/ directory files.

    Implements tolerant parsing that preserves unknown fields for
    forward compatibility with spec evolution.

    Feature 033: accepts an optional :class:`~darnit.stores.protocols.ProjectStateStore`.
    When a store is provided, ``read()`` delegates to the store's
    ``read_project()``. When None, the reader falls back to direct filesystem
    I/O on ``<repo_path>/.project/`` (the pre-feature behavior). The filesystem
    default store's own ``read_project()`` constructs a ``DotProjectReader``
    with ``store=None`` to break the recursion.
    """

    def __init__(self, repo_path: str | Path, store: ProjectStateStore | None = None):
        """Initialize reader with repository path.

        Args:
            repo_path: Path to the repository root
            store: Optional ProjectStateStore. When provided, reads route
                through the store; when None, direct filesystem I/O.
        """
        self.repo_path = Path(repo_path)
        self.project_dir = self.repo_path / ".project"
        self.project_yaml = self.project_dir / "project.yaml"
        self.maintainers_yaml = self.project_dir / "maintainers.yaml"
        self._store: ProjectStateStore | None = store

    def exists(self) -> bool:
        """Check if .project/project.yaml exists."""
        return self.project_yaml.exists()

    def read(self) -> ProjectConfig:
        """Read and parse .project/project.yaml.

        Returns:
            ProjectConfig with parsed data, or empty config if file doesn't exist

        Raises:
            ValueError: If YAML parsing fails
        """
        # Feature 033: store-first path. When a store is bound, delegate.
        if self._store is not None:
            config = self._store.read_project()
            if config is None:
                return ProjectConfig()
            return config

        if not self.exists():
            logger.debug("No .project/project.yaml found at %s", self.repo_path)
            return ProjectConfig()

        try:
            # Use ruamel.yaml for round-trip preservation
            from ruamel.yaml import YAML

            yaml = YAML()
            yaml.preserve_quotes = True

            with open_in_repository(self.repo_path, self.project_yaml, encoding="utf-8") as f:
                data = yaml.load(f)

            if data is None:
                data = {}

            config = self._parse_config(data)
            config._source_path = self.project_yaml

            # Also check for maintainers.yaml
            if self.maintainers_yaml.exists():
                self._read_maintainers_into(config)

            # Validate and log warnings for missing required fields
            is_valid, missing = config.is_valid()
            if not is_valid:
                logger.warning(
                    ".project/project.yaml missing required fields: %s",
                    ", ".join(missing),
                )

            return config

        except ImportError:
            logger.error("ruamel.yaml not installed. Install with: pip install ruamel.yaml")
            raise
        except Exception as e:
            logger.error("Failed to parse .project/project.yaml: %s", e)
            raise ValueError(f"Failed to parse .project/project.yaml: {e}") from e

    def _read_maintainers_into(self, config: ProjectConfig) -> None:
        """Read maintainers from maintainers.yaml into config.

        Populates both the flat maintainers list (handles) and structured
        fields (maintainer_entries, maintainer_teams, maintainer_org,
        maintainer_project_id) when available.
        """
        try:
            from ruamel.yaml import YAML

            yaml = YAML()
            with open_in_repository(self.repo_path, self.maintainers_yaml, encoding="utf-8") as f:
                data = yaml.load(f)

            if data is None:
                return

            # Format 1: Plain list of strings or dicts
            if isinstance(data, list):
                handles, entries = self._extract_maintainer_entries(data)
                if handles:
                    config.maintainers = handles
                if entries:
                    config.maintainer_entries = entries
                return

            if not isinstance(data, dict):
                return

            # Format 2: CNCF teams-based format
            # {project_id, org, teams: [{name, members: [{handle, ...}]}]}
            if "teams" in data:
                config.maintainer_project_id = str(data.get("project_id") or "")
                config.maintainer_org = str(data.get("org") or "")
                raw_teams = data.get("teams")
                teams = (
                    self._parse_maintainer_teams(raw_teams)
                    if isinstance(raw_teams, list)
                    else []
                )
                config.maintainer_teams = teams
                # Also flatten to handles list for backward compat
                all_handles = []
                all_entries = []
                for team in teams:
                    for member in team.members:
                        if member.handle and member.handle not in all_handles:
                            all_handles.append(member.handle)
                        all_entries.append(member)
                if all_handles:
                    config.maintainers = all_handles
                if all_entries:
                    config.maintainer_entries = all_entries
                return

            # Format 3: Dict with nested maintainers list
            if "maintainers" in data:
                handles, entries = self._extract_maintainer_entries(data["maintainers"])
                if handles:
                    config.maintainers = handles
                if entries:
                    config.maintainer_entries = entries
                return
            if "project-maintainers" in data:
                handles, entries = self._extract_maintainer_entries(
                    data["project-maintainers"]
                )
                if handles:
                    config.maintainers = handles
                if entries:
                    config.maintainer_entries = entries
                return

        except Exception as e:
            logger.warning("Failed to read maintainers.yaml: %s", e)

    def _extract_maintainer_entries(
        self, data: Any
    ) -> tuple[list[str], list[MaintainerEntry]]:
        """Extract maintainer handles and entries from a list.

        Returns:
            Tuple of (flat handles list, structured entries list)
        """
        handles: list[str] = []
        entries: list[MaintainerEntry] = []
        if not isinstance(data, list):
            return handles, entries

        for item in data:
            if isinstance(item, str):
                handle = self._normalize_handle(item)
                handles.append(handle)
                entries.append(MaintainerEntry(handle=handle))
            elif isinstance(item, dict):
                entry = self._parse_maintainer_entry(item)
                if entry.handle:
                    handles.append(entry.handle)
                entries.append(entry)
        return handles, entries

    def _parse_maintainer_entry(self, data: dict[str, Any]) -> MaintainerEntry:
        """Parse a single maintainer entry from a dict."""
        known = {"handle", "email", "role", "title", "name", "github"}
        handle = data.get("handle", "") or data.get("github", "")
        entry = MaintainerEntry(
            handle=self._normalize_handle(handle) if handle else "",
            email=data.get("email", ""),
            role=data.get("role", ""),
            title=data.get("title", ""),
            name=data.get("name", ""),
        )
        for key, value in data.items():
            if key not in known:
                entry._extra[key] = value
        return entry

    def _parse_maintainer_teams(self, data: list) -> list[MaintainerTeam]:
        """Parse teams array from CNCF teams-based maintainers format."""
        teams: list[MaintainerTeam] = []
        for team_data in data:
            if not isinstance(team_data, dict):
                continue
            known = {"name", "members"}
            members: list[MaintainerEntry] = []
            raw_members = team_data.get("members")
            if isinstance(raw_members, list):
                for member_data in raw_members:
                    if isinstance(member_data, dict):
                        members.append(self._parse_maintainer_entry(member_data))
                    elif isinstance(member_data, str):
                        handle = self._normalize_handle(member_data)
                        members.append(MaintainerEntry(handle=handle))
            team = MaintainerTeam(
                name=team_data.get("name") or "",
                members=members,
            )
            for key, value in team_data.items():
                if key not in known:
                    team._extra[key] = value
            teams.append(team)
        return teams

    def _normalize_handle(self, handle: str) -> str:
        """Normalize a maintainer handle (strip @ and whitespace)."""
        return handle.strip().lstrip("@")

    @staticmethod
    def _coerce_scalar_or_list(value: Any) -> str:
        """Coerce the CNCF `StringOrSlice` YAML shape to a single scalar string.

        Feature 030 (parse-only): upstream `types.go` introduced a
        `StringOrSlice` helper allowing `project_lead` and each
        `package_managers[*]` value to be either a plain string or a list of
        strings. Darnit still exposes the scalar-shape attribute on
        `ProjectConfig`; multi-value support is a separate feature. This
        helper returns the input verbatim when it's a scalar, the first
        element when it's a non-empty list of strings, and ``""`` for None
        or an empty list. Any other shape yields ``""``.
        """
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str) and item:
                    return item
            return ""
        return ""

    @staticmethod
    def _coerce_repository_entry(value: Any) -> str:
        """Coerce the CNCF `RepositoryEntry` YAML shape to a scalar URL.

        Spec bump 1.2.0 -> 1.3.0 (issue #385): upstream commit
        cncf/automation@bd7fec94 changed `Project.Repositories` from
        ``[]string`` to ``[]RepositoryEntry`` where each item is either
        a plain string (backward-compatible) or an object of shape
        ``{url, tags?, primary?}``. Darnit still exposes
        ``ProjectConfig.repositories`` as ``list[str]``; tags and primary
        metadata are dropped at parse time. This helper returns the input
        verbatim for a scalar string, the ``url`` key for a mapping, and
        ``""`` for anything else (including missing / empty ``url``).
        """
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            url = value.get("url")
            if isinstance(url, str):
                return url
        return ""

    def _parse_config(self, data: dict[str, Any]) -> ProjectConfig:
        """Parse raw YAML data into ProjectConfig."""
        config = ProjectConfig()

        # Known fields
        known_fields = {
            "name",
            "description",
            "schema_version",
            "type",
            "slug",
            "project_lead",
            "cncf_slack_channel",
            "website",
            "artwork",
            "repositories",
            "mailing_lists",
            "social",
            "package_managers",
            "maturity_log",
            "audits",
            "security",
            "governance",
            "legal",
            "documentation",
            "landscape",
            "adopters",
            "extensions",
        }

        # Parse known fields
        config.name = data.get("name", "")
        config.description = data.get("description", "")
        config.schema_version = data.get("schema_version", "")
        config.type = data.get("type", "")
        config.slug = data.get("slug", "")
        config.project_lead = self._coerce_scalar_or_list(data.get("project_lead", ""))
        if "cncf_slack_channel" in data:
            warnings.warn(
                (
                    "The .project/ specification field `cncf_slack_channel` is "
                    "deprecated upstream. This alias is still accepted by "
                    "darnit and will be removed in a future release. "
                    "Migrate to the `slack_channels` list form defined in the "
                    "CNCF spec: "
                    "https://github.com/cncf/automation/tree/main/utilities/dot-project"
                ),
                DeprecationWarning,
                stacklevel=2,
            )
        config.cncf_slack_channel = data.get("cncf_slack_channel", "")
        config.website = data.get("website", "")
        config.artwork = data.get("artwork", "")
        # Feature 033 (issue #385): each repositories[*] item may now be a
        # scalar string OR a {url, tags?, primary?} object. Collapse to
        # the URL string per _coerce_repository_entry docstring; drop
        # empty results so a malformed entry doesn't pollute the list.
        config.repositories = [
            url
            for url in (
                self._coerce_repository_entry(item)
                for item in (data.get("repositories") or [])
            )
            if url
        ]
        raw_mailing_lists = data.get("mailing_lists")
        config.mailing_lists = raw_mailing_lists if isinstance(raw_mailing_lists, list) else []
        raw_social = data.get("social")
        config.social = raw_social if isinstance(raw_social, dict) else {}
        raw_pkg_managers = data.get("package_managers")
        config.package_managers = (
            {
                registry: self._coerce_scalar_or_list(value)
                for registry, value in raw_pkg_managers.items()
            }
            if isinstance(raw_pkg_managers, dict)
            else {}
        )

        # Parse adopters file reference
        if "adopters" in data:
            config.adopters = self._parse_file_reference(data["adopters"])

        # Parse maturity log
        if isinstance(data.get("maturity_log"), list):
            config.maturity_log = [
                self._parse_maturity_entry(entry)
                for entry in data["maturity_log"]
                if isinstance(entry, dict)
            ]

        # Parse audits
        if isinstance(data.get("audits"), list):
            config.audits = [
                self._parse_audit(entry)
                for entry in data["audits"]
                if isinstance(entry, dict)
            ]

        # Parse structured sections (empty YAML keys parse as None; skip gracefully)
        if isinstance(data.get("security"), dict):
            config.security = self._parse_security(data["security"])

        if isinstance(data.get("governance"), dict):
            config.governance = self._parse_governance(data["governance"])

        if isinstance(data.get("legal"), dict):
            config.legal = self._parse_legal(data["legal"])

        if isinstance(data.get("documentation"), dict):
            config.documentation = self._parse_documentation(data["documentation"])

        if isinstance(data.get("landscape"), dict):
            config.landscape = self._parse_landscape(data["landscape"])

        # Parse extensions
        if isinstance(data.get("extensions"), dict):
            config.extensions = self._parse_extensions(data["extensions"])

        # Preserve unknown fields
        for key, value in data.items():
            if key not in known_fields:
                config._extra[key] = value
                logger.debug("Preserving unknown .project field: %s", key)

        return config

    def _parse_file_reference(self, data: Any) -> FileReference | None:
        """Parse a file reference from various formats."""
        if data is None:
            return None
        if isinstance(data, str):
            return FileReference(path=data)
        if isinstance(data, dict) and "path" in data:
            return FileReference(path=data["path"])
        return None

    def _parse_security(self, data: dict[str, Any]) -> SecurityConfig:
        """Parse security section."""
        known = {"policy", "threat_model", "contact"}
        config = SecurityConfig(
            policy=self._parse_file_reference(data.get("policy")),
            threat_model=self._parse_file_reference(data.get("threat_model")),
            contact=self._parse_security_contact(data.get("contact")),
        )
        for key, value in data.items():
            if key not in known:
                config._extra[key] = value
        return config

    def _parse_security_contact(self, data: Any) -> SecurityContact | str | None:
        """Parse security contact from various formats.

        Supports:
        - Plain string: "security@example.com"
        - CNCF struct: {email: "...", advisory_url: "..."}
        """
        if data is None:
            return None
        if isinstance(data, str):
            return data
        if isinstance(data, dict):
            known = {"email", "advisory_url"}
            contact = SecurityContact(
                email=data.get("email", ""),
                advisory_url=data.get("advisory_url", ""),
            )
            for key, value in data.items():
                if key not in known:
                    contact._extra[key] = value
            return contact
        return None

    def _parse_governance(self, data: dict[str, Any]) -> GovernanceConfig:
        """Parse governance section."""
        known = {
            "contributing",
            "codeowners",
            "governance_doc",
            "gitvote_config",
            "vendor_neutrality_statement",
            "decision_making_process",
            "roles_and_teams",
            "code_of_conduct",
            "sub_project_list",
            "sub_project_docs",
            "contributor_ladder",
            "change_process",
            "comms_channels",
            "community_calendar",
            "contributor_guide",
            "maintainer_lifecycle",
        }
        config = GovernanceConfig(
            contributing=self._parse_file_reference(data.get("contributing")),
            codeowners=self._parse_file_reference(data.get("codeowners")),
            governance_doc=self._parse_file_reference(data.get("governance_doc")),
            gitvote_config=self._parse_file_reference(data.get("gitvote_config")),
            vendor_neutrality_statement=self._parse_file_reference(
                data.get("vendor_neutrality_statement")
            ),
            decision_making_process=self._parse_file_reference(
                data.get("decision_making_process")
            ),
            roles_and_teams=self._parse_file_reference(data.get("roles_and_teams")),
            code_of_conduct=self._parse_file_reference(data.get("code_of_conduct")),
            sub_project_list=self._parse_file_reference(data.get("sub_project_list")),
            sub_project_docs=self._parse_file_reference(data.get("sub_project_docs")),
            contributor_ladder=self._parse_file_reference(data.get("contributor_ladder")),
            change_process=self._parse_file_reference(data.get("change_process")),
            comms_channels=self._parse_file_reference(data.get("comms_channels")),
            community_calendar=self._parse_file_reference(data.get("community_calendar")),
            contributor_guide=self._parse_file_reference(data.get("contributor_guide")),
        )

        # Parse nested maintainer_lifecycle
        if "maintainer_lifecycle" in data and isinstance(data["maintainer_lifecycle"], dict):
            config.maintainer_lifecycle = self._parse_maintainer_lifecycle(
                data["maintainer_lifecycle"]
            )

        for key, value in data.items():
            if key not in known:
                config._extra[key] = value
        return config

    def _parse_legal(self, data: dict[str, Any]) -> LegalConfig:
        """Parse legal section."""
        known = {"license", "identity_type"}
        config = LegalConfig(
            license=self._parse_file_reference(data.get("license")),
        )

        # Parse nested identity_type
        if "identity_type" in data and isinstance(data["identity_type"], dict):
            config.identity_type = self._parse_identity_type(data["identity_type"])

        for key, value in data.items():
            if key not in known:
                config._extra[key] = value
        return config

    def _parse_documentation(self, data: dict[str, Any]) -> DocumentationConfig:
        """Parse documentation section."""
        known = {"readme", "support", "architecture", "api"}
        config = DocumentationConfig(
            readme=self._parse_file_reference(data.get("readme")),
            support=self._parse_file_reference(data.get("support")),
            architecture=self._parse_file_reference(data.get("architecture")),
            api=self._parse_file_reference(data.get("api")),
        )
        for key, value in data.items():
            if key not in known:
                config._extra[key] = value
        return config

    def _parse_extensions(self, data: dict[str, Any]) -> dict[str, ExtensionConfig]:
        """Parse extensions section."""
        extensions = {}
        for name, ext_data in data.items():
            if isinstance(ext_data, dict):
                raw_meta = ext_data.get("metadata")
                raw_cfg = ext_data.get("config")
                extensions[name] = ExtensionConfig(
                    metadata=raw_meta if isinstance(raw_meta, dict) else {},
                    config=raw_cfg if isinstance(raw_cfg, dict) else {},
                )
        return extensions

    def _parse_maturity_entry(self, data: dict[str, Any]) -> MaturityEntry:
        """Parse a maturity log entry."""
        known = {"phase", "date", "issue"}
        entry = MaturityEntry(
            phase=data.get("phase"),
            date=data.get("date"),
            issue=data.get("issue"),
        )
        for key, value in data.items():
            if key not in known:
                entry._extra[key] = value
        return entry

    def _parse_maintainer_lifecycle(self, data: dict[str, Any]) -> MaintainerLifecycle:
        """Parse maintainer lifecycle nested struct."""
        known = {"onboarding_doc", "progression_ladder", "offboarding_policy", "mentoring_program"}
        raw_mentoring = data.get("mentoring_program")
        lifecycle = MaintainerLifecycle(
            onboarding_doc=self._parse_file_reference(data.get("onboarding_doc")),
            progression_ladder=self._parse_file_reference(data.get("progression_ladder")),
            offboarding_policy=self._parse_file_reference(data.get("offboarding_policy")),
            mentoring_program=raw_mentoring if isinstance(raw_mentoring, list) else [],
        )
        for key, value in data.items():
            if key not in known:
                lifecycle._extra[key] = value
        return lifecycle

    def _parse_identity_type(self, data: dict[str, Any]) -> IdentityType:
        """Parse identity type nested struct."""
        known = {"has_dco", "has_cla", "dco_url", "cla_url"}
        identity = IdentityType(
            has_dco=bool(data.get("has_dco", False)),
            has_cla=bool(data.get("has_cla", False)),
            dco_url=self._parse_file_reference(data.get("dco_url")),
            cla_url=self._parse_file_reference(data.get("cla_url")),
        )
        for key, value in data.items():
            if key not in known:
                identity._extra[key] = value
        return identity

    def _parse_landscape(self, data: dict[str, Any]) -> LandscapeConfig:
        """Parse landscape nested struct."""
        known = {"category", "subcategory"}
        landscape = LandscapeConfig(
            category=data.get("category", ""),
            subcategory=data.get("subcategory", ""),
        )
        for key, value in data.items():
            if key not in known:
                landscape._extra[key] = value
        return landscape

    def _parse_audit(self, data: dict[str, Any]) -> Audit:
        """Parse an audit entry."""
        known = {"date", "url", "type"}
        audit = Audit(
            date=data.get("date"),
            url=data.get("url"),
            type=data.get("type"),
        )
        for key, value in data.items():
            if key not in known:
                audit._extra[key] = value
        return audit


class DotProjectWriter:
    """Writer for .project/ directory files.

    Implements comment-preserving YAML writing using ruamel.yaml's
    round-trip capabilities.
    """

    def __init__(self, repo_path: str | Path):
        """Initialize writer with repository path.

        Args:
            repo_path: Path to the repository root
        """
        self.repo_path = Path(repo_path)
        self.project_dir = self.repo_path / ".project"
        self.project_yaml = self.project_dir / "project.yaml"

    def update(self, updates: dict[str, Any]) -> None:
        """Update .project/project.yaml with new values.

        This method preserves existing content and comments while
        applying the specified updates.

        Args:
            updates: Dictionary of updates to apply (nested paths supported)

        Example:
            writer.update({"security": {"policy": {"path": "SECURITY.md"}}})
        """
        from ruamel.yaml import YAML

        yaml = YAML()
        yaml.preserve_quotes = True
        yaml.indent(mapping=2, sequence=4, offset=2)

        # Read existing content or create new
        if self.project_yaml.exists():
            with open(self.project_yaml, encoding="utf-8") as f:
                data = yaml.load(f)
            if data is None:
                data = {}
        else:
            # Create directory and new file
            self.project_dir.mkdir(parents=True, exist_ok=True)
            data = {"schema_version": DOT_PROJECT_SPEC_VERSION}

        # Apply updates recursively
        self._deep_update(data, updates)

        # Write back
        with open(self.project_yaml, "w", encoding="utf-8") as f:
            yaml.dump(data, f)

        logger.info("Updated .project/project.yaml")

    def _deep_update(self, target: dict, updates: dict) -> None:
        """Recursively update nested dictionaries."""
        for key, value in updates.items():
            if isinstance(value, dict) and isinstance(target.get(key), dict):
                self._deep_update(target[key], value)
            else:
                target[key] = value

    def set_security_policy_path(self, path: str) -> None:
        """Convenience method to set security.policy.path."""
        self.update({"security": {"policy": {"path": path}}})

    def set_codeowners_path(self, path: str) -> None:
        """Convenience method to set governance.codeowners.path."""
        self.update({"governance": {"codeowners": {"path": path}}})

    def set_contributing_path(self, path: str) -> None:
        """Convenience method to set governance.contributing.path."""
        self.update({"governance": {"contributing": {"path": path}}})
