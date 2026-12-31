"""Composition resolution for darnit compliance implementations.

This module is the framework-internal entrypoint for the TOML-only composition
primitive defined in feature 013-plugin-composition. A composite implementation
declares ``[[compose]]`` blocks, ``[overrides."ID"]`` blocks, and an optional
``allow_conflicts`` flag in its TOML; this module resolves all of that into a
flat ``FrameworkConfig.controls`` dict that the rest of the framework can
consume without knowing composition exists. The ``[templates]`` and
``[context]`` definitions of the contributing sources are merged in by name,
because controls refer to them by name.

Canonical references:

- Spec:  ``specs/013-plugin-composition/spec.md``
- Plan:  ``specs/013-plugin-composition/plan.md``
- TOML schema contract:
  ``specs/013-plugin-composition/contracts/toml-schema.md``
- Resolver API contract:
  ``specs/013-plugin-composition/contracts/resolver-api.md``
- Data model + resolution algorithm:
  ``specs/013-plugin-composition/data-model.md``

This module MUST NOT import any implementation package (Constitution
Principle I: Plugin Separation). Source frameworks are resolved via the
``darnit.implementations`` entry-point group through a parse-only loader
helper (``darnit.config.merger._parse_framework_only``); composition
recursion is the resolver's exclusive responsibility so its
``_resolution_stack`` is the single source of truth for cycle detection
(F-1 fix; research.md R-002).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from darnit.config.framework_schema import (
        ComposeBlock,
        ContextDefinitionConfig,
        ControlConfig,
        FrameworkConfig,
        TemplateConfig,
    )

log = logging.getLogger("darnit.core.composition")


# =============================================================================
# Exception hierarchy
# =============================================================================


class CompositionError(Exception):
    """Base class for all composition-resolution errors.

    Concrete subclasses provide structured attributes; this base class
    exists so consumers can ``except CompositionError`` to catch every
    composition failure with a single clause.
    """


class CompositionMissingSourceError(CompositionError):
    """A ``[[compose]]`` block names a source slug not installed on the host.

    Attributes:
        source: The missing source slug.
    """

    def __init__(self, source: str) -> None:
        self.source = source
        super().__init__(
            f"Composition source not installed: {source!r}. "
            f"Install the package providing this source implementation, or "
            f"remove the [[compose]] block referencing it."
        )


class CompositionUnknownControlError(CompositionError):
    """A compose block lists control IDs its source does not provide."""

    def __init__(self, source: str, control_ids: set[str]) -> None:
        missing = ", ".join(sorted(control_ids))
        super().__init__(f"Unknown control IDs in include_controls for source {source!r}: {missing}")


class CompositionConflictError(CompositionError):
    """Two ``[[compose]]`` blocks contribute the same control ID in strict mode.

    Attributes:
        control_id: The conflicting control ID.
        sources: A 2-tuple ``(earlier_source, later_source)`` naming the two
            contributing slugs in TOML file order.
    """

    def __init__(self, control_id: str, sources: tuple[str, str]) -> None:
        self.control_id = control_id
        self.sources = sources
        earlier, later = sources
        super().__init__(
            f"Composition conflict on control {control_id!r}: contributed by "
            f"both {earlier!r} and {later!r}. Resolve explicitly by either "
            f"(a) adding `allow_conflicts = true` at the composition root "
            f"(later compose block wins by TOML file order; INFO log emitted), "
            f'or (b) adding an explicit `[overrides."{control_id}"]` block '
            f"(overrides always win and resolve conflicts in any mode)."
        )


class CompositionDefinitionConflictError(CompositionError):
    """Two sources define the same template or context key differently.

    Attributes:
        name: The TOML table, e.g. ``templates.security_policy``.
        sources: ``(earlier_source, later_source)`` in TOML file order.
    """

    def __init__(self, name: str, sources: tuple[str, str]) -> None:
        self.name = name
        self.sources = sources
        earlier, later = sources
        super().__init__(
            f"Composition conflict on [{name}]: {earlier!r} and {later!r} "
            f"define it differently. Resolve explicitly by either (a) declaring "
            f"[{name}] in the composite (the composite's own entry wins), or "
            f"(b) adding `allow_conflicts = true` at the composition root "
            f"(later compose block wins by TOML file order)."
        )


class CompositionOrphanOverrideError(CompositionError):
    """An ``[overrides."ID"]`` block targets an ID not in the resolved set.

    Attributes:
        orphan_id: The control ID the override targets.
    """

    def __init__(self, orphan_id: str) -> None:
        self.orphan_id = orphan_id
        super().__init__(
            f"Override targets control {orphan_id!r} but no [[compose]] block "
            f'or inline [controls."{orphan_id}"] entry contributes it. '
            f"Remove the orphan override, or add a compose block / inline "
            f"control that includes this ID."
        )


class CompositionUnknownFieldError(CompositionError):
    """An override block names a field not present on the ``ControlConfig`` schema.

    Attributes:
        control_id: The override target.
        field: The unknown field name.
    """

    def __init__(self, control_id: str, field: str) -> None:
        self.control_id = control_id
        self.field = field
        super().__init__(
            f"Override for control {control_id!r} names unknown field "
            f"{field!r}. Override field names match the real ControlConfig "
            f"schema exactly — common confusions: use `security_severity` "
            f"(not `severity`) and `docs_url` (not `help_url`)."
        )


class CompositionCycleError(CompositionError):
    """The composition graph contains a cycle.

    Attributes:
        chain: The full cycle chain in resolution order, ending with the
            slug that re-entered the stack. For example, ``["A", "B", "A"]``
            for an A→B→A cycle.
    """

    def __init__(self, chain: list[str]) -> None:
        self.chain = list(chain)
        rendered = " → ".join(self.chain)
        super().__init__(
            f"Composition cycle detected: {rendered}. Composites cannot "
            f"transitively include themselves; remove or rewire one of the "
            f"[[compose]] blocks in the chain."
        )


class CompositionVersionMismatchError(CompositionError):
    """A ``[[compose]]`` block's ``version_constraint`` is not satisfied.

    Attributes:
        source: The source slug.
        constraint: The PEP 440 specifier string from the composite's TOML.
        installed: The source's installed ``metadata.version``.
    """

    def __init__(self, source: str, constraint: str, installed: str) -> None:
        self.source = source
        self.constraint = constraint
        self.installed = installed
        super().__init__(
            f"Composition version mismatch for source {source!r}: "
            f"installed version {installed!r} does not satisfy constraint "
            f"{constraint!r}. Install a compatible source version or relax "
            f"the constraint in the [[compose]] block."
        )


__all__ = [
    "CompositionError",
    "CompositionMissingSourceError",
    "CompositionConflictError",
    "CompositionDefinitionConflictError",
    "CompositionOrphanOverrideError",
    "CompositionUnknownFieldError",
    "CompositionCycleError",
    "CompositionVersionMismatchError",
    "resolve_composition",
]


# =============================================================================
# Internal helpers
# =============================================================================


# Sentinel: framework-stamped tag keys carrying provenance. UI / serializer
# code can identify these because of the leading underscore. The override
# application path (US2 / T031) preserves them across `tags` merges.
_TAG_COMPOSED_FROM = "_composed_from"
_TAG_ORIGINAL_CONTROL_ID = "_original_control_id"
_TAG_PASSES_FROM = "_passes_from"


def _select_controls(
    block: ComposeBlock,
    source_controls: dict[str, ControlConfig],
) -> set[str]:
    """Apply a compose block's inclusion/exclusion filters to a source.

    Semantics per R-009 (intersection of all named inclusion expressions,
    then ``exclude_controls`` subtracted from the result):

    1. If ``include_all`` is True, start with every control ID in the source.
    2. Else start with the union of: controls matching ``include_levels``,
       controls matching ``include_controls`` by exact ID, controls whose
       ``tags`` satisfy every key/value pair in ``include_tags`` — but
       evaluated as the **intersection** across the named expressions (so
       ``include_levels = [1]`` AND ``include_controls = ["L1-X", "L3-Y"]``
       yields only ``L1-X``).
    3. Subtract ``exclude_controls`` from whatever set survived inclusion.

    An empty result is NOT an error — it is a no-op contribution and emits
    a DEBUG log so the composite author can spot accidental over-narrowing
    without the framework treating it as a failure.
    """
    if block.include_all:
        selected = set(source_controls.keys())
    else:
        # Start with "all" only if a specific filter is set; otherwise
        # each filter contributes its own narrowing. We compute every
        # individual filter as a set, then intersect.
        individual_sets: list[set[str]] = []

        if block.include_levels:
            levels = set(block.include_levels)
            individual_sets.append(
                {cid for cid, ctrl in source_controls.items() if ctrl.level is not None and ctrl.level in levels}
            )

        if block.include_controls:
            wanted = set(block.include_controls)
            missing = wanted - source_controls.keys()
            if missing:
                raise CompositionUnknownControlError(block.source, missing)
            individual_sets.append(wanted)

        if block.include_tags:
            tagged: set[str] = set()
            for cid, ctrl in source_controls.items():
                if all(ctrl.tags.get(key) == value for key, value in block.include_tags.items()):
                    tagged.add(cid)
            individual_sets.append(tagged)

        # ComposeBlock validators (V1.1, V1.2) guarantee at least one
        # inclusion expression is present and that include_all is exclusive
        # with the others — so `individual_sets` is non-empty here.
        selected = set.intersection(*individual_sets) if individual_sets else set()

    if block.exclude_controls:
        selected -= set(block.exclude_controls)

    if not selected:
        log.debug(
            "Compose block on source %s contributed 0 controls after filtering",
            block.source,
        )

    return selected


def _load_source_with_cache(
    slug: str,
    cache: dict[str, FrameworkConfig],
    loader: Callable[[str], FrameworkConfig | None],
) -> FrameworkConfig | None:
    """Memoize a parse-only source-loader call by slug.

    The cache is scoped to one top-level ``resolve_composition`` invocation
    (R-003), so diamonds (A → B → leaf and A → C → leaf) load the leaf
    exactly once. Returns ``None`` when the loader returns ``None``; the
    caller is responsible for raising :class:`CompositionMissingSourceError`.

    IMPORTANT: ``loader`` MUST be a parse-only function (e.g.
    ``darnit.config.merger._parse_framework_only``). The default loader
    constructed by :func:`_default_source_loader` honors this; tests that
    inject custom loaders MUST also honor it (see
    ``tests/darnit/conftest.py``). Cycle detection (FR-012) is broken if
    the loader re-enters composition with a fresh ``_resolution_stack``.
    """
    if slug in cache:
        return cache[slug]
    cfg = loader(slug)
    if cfg is not None:
        cache[slug] = cfg
    return cfg


def _clone_with_provenance(
    ctrl: ControlConfig,
    composed_from: str,
    original_id: str,
) -> ControlConfig:
    """Return a copy of ``ctrl`` with framework-stamped provenance tags.

    The two stamped tags are:

    - ``_composed_from``: the slug of the source the control originated in
      (the ULTIMATE non-composite source for recursive composition — see
      :func:`resolve_composition`'s handling of the recursive case).
    - ``_original_control_id``: the control's ID as it appears in the
      originating source.

    These travel inside the existing ``ControlConfig.tags`` dict, so any
    downstream consumer that serializes ``tags`` (audit results,
    list-controls output, SARIF formatters) inherits provenance for free.
    """
    new_tags = {
        **ctrl.tags,
        _TAG_COMPOSED_FROM: composed_from,
        _TAG_ORIGINAL_CONTROL_ID: original_id,
    }
    return ctrl.model_copy(update={"tags": new_tags})


# Context fields that only word the question. Sources may differ on these.
_CONTEXT_WORDING = {"affects", "hint", "no_detect_hint", "presentation_hint", "examples"}


def _inherit_definitions(
    composite: FrameworkConfig,
    sources: list[tuple[str, FrameworkConfig]],
) -> tuple[dict[str, TemplateConfig], dict[str, ContextDefinitionConfig]]:
    """Merge the contributing sources' templates and context keys by name.

    Controls refer to both by name, so a composite that inherits a control
    needs them too. The composite's own entry wins. Two sources that define
    a name differently conflict, like control IDs (FR-009 / FR-010). A
    context key's ``affects`` list is the union of every definition's list
    and never conflicts.
    """
    templates: dict[str, TemplateConfig] = {}
    keys: dict[str, ContextDefinitionConfig] = {}
    owner: dict[str, str] = {}

    def claim(name: str, source: str, differs: bool) -> None:
        if differs:
            if not composite.allow_conflicts:
                raise CompositionDefinitionConflictError(name, (owner[name], source))
            log.warning(
                "Composition conflict on [%s]: %s overrides %s (allow_conflicts=true)",
                name,
                source,
                owner[name],
            )
        owner[name] = source

    def replaced(name: str, source: str) -> None:
        log.info("The composite's own [%s] replaces the one from %s", name, source)

    for slug, source in sources:
        source_dir = None
        for name, template in source.templates.items():
            if name in composite.templates:
                replaced(f"templates.{name}", slug)
                continue
            if template.file and source._source_path is not None:
                if source_dir is None:
                    source_dir = Path(source._source_path).parent.resolve()
                template = _inline_template_file(slug, name, template, source_dir)
            earlier = templates.get(name)
            differs = earlier is not None and (earlier.content, earlier.file) != (template.content, template.file)
            claim(f"templates.{name}", slug, differs)
            templates[name] = template

        for name, defn in source.context.definitions.items():
            own = composite.context.definitions.get(name)
            earlier = keys.get(name)
            if own is not None:
                replaced(f"context.{name}", slug)
            else:
                differs = earlier is not None and earlier.model_dump(exclude=_CONTEXT_WORDING) != defn.model_dump(
                    exclude=_CONTEXT_WORDING
                )
                claim(f"context.{name}", slug, differs)
            seen = earlier or own
            affects = [*(seen.affects if seen else []), *defn.affects]
            keys[name] = (own or defn).model_copy(update={"affects": list(dict.fromkeys(affects))})

    return {**templates, **composite.templates}, {**composite.context.definitions, **keys}


def _inline_template_file(slug: str, name: str, template: TemplateConfig, source_dir: Path) -> TemplateConfig:
    """Read a source's ``file =`` template from the source's own folder.

    Downstream readers resolve ``file`` against the composite's folder, so
    the composite carries the content instead.
    """
    from darnit.config.merger import _template_path

    assert template.file
    try:
        path = _template_path(name, template.file, source_dir, strict=True)
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise CompositionError(
            f"Source {slug!r}: [templates.{name}] file {template.file!r} cannot be read: {err}"
        ) from err
    return template.model_copy(update={"content": content, "file": None})


def _default_source_loader(slug: str) -> FrameworkConfig | None:
    """Default ``source_loader`` for :func:`resolve_composition`.

    Looks up the source slug via the existing ``PluginRegistry``
    (slug → TOML path), then loads the TOML through
    :func:`darnit.config.merger._parse_framework_only` — NOT through
    :func:`darnit.config.merger.load_framework_config`, which would
    re-enter composition with a fresh ``_resolution_stack`` and break
    cycle detection (F-1 fix; research.md R-002).
    """
    # Late imports keep this module free of import-time dependencies on
    # config.merger and core.registry.
    from darnit.config.merger import _parse_framework_only

    try:
        from darnit.core.registry import get_plugin_registry
    except ImportError:
        return None

    registry = get_plugin_registry()
    path = registry.get_framework_path(slug)
    if path is None:
        return None
    return _parse_framework_only(path, use_cache=True)


def _check_version_constraint(
    block: ComposeBlock,
    source_config: FrameworkConfig,
) -> None:
    """Enforce ``[[compose]].version_constraint`` against the loaded source.

    No-op when the block has no constraint (FR-014: default-floating).
    Raises :class:`CompositionVersionMismatchError` on miss.

    Specifier syntax was already validated by
    :func:`ComposeBlock._validate_version_constraint_syntax` at TOML parse
    time, so we can construct the ``SpecifierSet`` here without a
    try/except for ``InvalidSpecifier``. The PEP 440 ``Version`` of the
    source's ``metadata.version``, however, may not parse — we surface
    that as a clear ``CompositionVersionMismatchError`` describing the
    problem rather than letting ``InvalidVersion`` propagate.
    """
    if block.version_constraint is None:
        return

    from packaging.specifiers import SpecifierSet
    from packaging.version import InvalidVersion, Version

    spec = SpecifierSet(block.version_constraint)
    installed = source_config.metadata.version
    try:
        installed_v = Version(installed)
    except InvalidVersion as exc:
        raise CompositionVersionMismatchError(
            source=block.source,
            constraint=block.version_constraint,
            installed=installed,
        ) from exc

    if installed_v not in spec:
        raise CompositionVersionMismatchError(
            source=block.source,
            constraint=block.version_constraint,
            installed=installed,
        )


def _validate_override_fields(
    control_id: str,
    override,
) -> None:
    """Validate every field set on an ``OverrideBlock`` against ``ControlConfig``.

    Raises :class:`CompositionUnknownFieldError` for any field name that
    does NOT appear on the real ``ControlConfig.model_fields``. This is
    the load-bearing guarantee from F-2: there are no friendly aliases —
    ``severity`` and ``help_url`` are unknown fields, not silently mapped
    onto ``security_severity`` / ``docs_url``.

    Both the declared override fields (``model_fields_set``) and any
    extras the author wrote (``model_extra``) are checked, because the
    ``OverrideBlock`` model uses ``extra="allow"`` to keep the
    "unknown field" detection here rather than in pydantic.
    """
    from darnit.config.framework_schema import ControlConfig

    known = set(ControlConfig.model_fields.keys())

    # Fields explicitly declared on OverrideBlock (e.g., `passes`,
    # `remediation`, `security_severity`, `description`, `docs_url`,
    # `tags`). Every declared name is checked, but a field only counts
    # as "set" if the author actually provided it.
    for field in override.model_fields_set:
        if field not in known:
            raise CompositionUnknownFieldError(control_id=control_id, field=field)

    # Extras that the author wrote which aren't declared on OverrideBlock
    # (because of `extra="allow"`). Any such name that isn't on
    # ControlConfig is rejected — this is how the alias-rejection
    # guarantee from F-2 (e.g., a user typing `severity = 8.5`) is
    # enforced at resolution time.
    for field in override.model_extra or {}:
        if field not in known:
            raise CompositionUnknownFieldError(control_id=control_id, field=field)


def _apply_override(
    control_id: str,
    ctrl: ControlConfig,
    override,
    owner: str | None = None,
) -> ControlConfig:
    """Layer an ``OverrideBlock`` onto a resolved ``ControlConfig``.

    Fields explicitly set on ``override`` (per ``model_fields_set`` and
    ``model_extra``) replace the corresponding fields on ``ctrl``:

    - Scalar fields (``remediation``, ``security_severity``,
      ``description``, ``docs_url``) and ``passes`` are replaced
      wholesale (FR-006).
    - ``tags`` is shallow-merged with the override's keys winning,
    **except** the reserved framework-stamped keys (``_composed_from``,
    ``_original_control_id``, and ``_passes_from``) — if the override redefines
    those,
      the resolver silently drops them and emits a WARNING log.
      Provenance is non-overridable so audit reviewers can always
      trace results back to the originating source.
    - Any extras the author wrote that ARE valid ``ControlConfig``
      fields (e.g., overriding ``security_severity`` via the extras
      route rather than the declared scalar — pydantic's ``model_extra``
      catches anything ``OverrideBlock`` doesn't explicitly declare)
      are also applied.

    Field-name validation has already run upstream via
    :func:`_validate_override_fields`, so this function trusts that
    every name it iterates is a real ``ControlConfig`` field.
    """
    from darnit.config.framework_schema import ControlConfig

    update: dict[str, Any] = {}

    # Declared, set fields.
    for field in override.model_fields_set:
        if field == "tags":
            # Special-cased below; handle after the loop so both declared
            # and extras-routed tags are merged consistently.
            continue
        update[field] = getattr(override, field)

    # Extras (e.g., an author who typed a real ControlConfig field name
    # that OverrideBlock doesn't explicitly declare). _validate_override_fields
    # already ruled out unknown names, so every extra here is safe.
    for field, value in (override.model_extra or {}).items():
        if field == "tags":
            continue
        update[field] = value

    # Tags merge — last, so the merge result is consistent regardless of
    # whether tags came via declared or extras routes.
    override_tags: dict[str, Any] = {}
    if "tags" in override.model_fields_set:
        override_tags.update(override.tags or {})
    if override.model_extra and "tags" in override.model_extra:
        override_tags.update(override.model_extra["tags"] or {})

    merged_tags = dict(ctrl.tags)
    if override_tags:
        # Provenance keys are reserved; drop any author attempts to redefine
        # them and warn. Composite authors who want their own custom tags
        # use ANY OTHER key; these two are framework-stamped only.
        for reserved in (_TAG_COMPOSED_FROM, _TAG_ORIGINAL_CONTROL_ID, _TAG_PASSES_FROM):
            if reserved in override_tags:
                log.warning(
                    "Override on %s defined a reserved tag key (%s); ignoring",
                    control_id,
                    reserved,
                )
                del override_tags[reserved]

        merged_tags.update(override_tags)
        # Re-stamp provenance so the override's tag merge can never erase
        # them even if the user attempted to (already filtered above, but
        # belt-and-suspenders).
        merged_tags[_TAG_COMPOSED_FROM] = ctrl.tags.get(_TAG_COMPOSED_FROM)
        merged_tags[_TAG_ORIGINAL_CONTROL_ID] = ctrl.tags.get(_TAG_ORIGINAL_CONTROL_ID)
        # Synchronize tag-level attributes into update if not explicitly overridden
        if "level" in override_tags and "level" not in update:
            update["level"] = override_tags["level"]
        if "domain" in override_tags and "domain" not in update:
            update["domain"] = override_tags["domain"]
        if "security_severity" in override_tags and "security_severity" not in update:
            update["security_severity"] = override_tags["security_severity"]

    # If top-level attributes were overridden without explicit tags, sync back into tags
    for attr in ("level", "domain", "security_severity"):
        if attr in update and attr not in override_tags:
            merged_tags[attr] = update[attr]

    if "passes" in update:
        if update["passes"] is None:
            merged_tags.pop(_TAG_PASSES_FROM, None)
        elif owner is not None:
            merged_tags[_TAG_PASSES_FROM] = owner

    update["tags"] = merged_tags

    # Dump and re-validate from a plain dict rather than passing a model_copy
    # instance to model_validate(): in Pydantic v2, model_validate() on an
    # existing instance skips field validation and nested-model coercion
    # (leaving overridden `passes`, `remediation`, `locator`, etc. as raw dicts).
    merged_data = ctrl.model_dump(mode="python")
    merged_data.update(update)
    return ControlConfig.model_validate(merged_data)


# =============================================================================
# Resolver
# =============================================================================


def resolve_composition(
    composite: FrameworkConfig,
    *,
    source_loader: Callable[[str], FrameworkConfig | None] | None = None,
    _source_cache: dict[str, FrameworkConfig] | None = None,
    _resolution_stack: list[str] | None = None,
) -> FrameworkConfig:
    """Resolve a composite ``FrameworkConfig`` into a flat control set.

    See ``specs/013-plugin-composition/contracts/resolver-api.md`` for the
    full surface contract and ``specs/013-plugin-composition/data-model.md``
    §Resolution algorithm for the canonical pseudocode this implements.

    US1 (this commit) fills the compose-block iteration loop, source
    loading, memoization, and provenance stamping for both inline and
    composed-in controls. Override application (US2 / T032) and
    strict-conflict detection (US3 / T038) land in subsequent PRs; until
    then the resolver raises :class:`NotImplementedError` if those
    branches would be entered, so partial-composition is impossible.
    """
    if _source_cache is None:
        _source_cache = {}
    if _resolution_stack is None:
        _resolution_stack = []
    if source_loader is None:
        source_loader = _default_source_loader

    # Idempotence (invariant I3.3): a non-composite config returns unchanged.
    # This is also what makes the resolver safe to call twice on the same
    # already-resolved config — and what lets the recursive case below
    # short-circuit when a source happens to have its composition cleared
    # already.
    if not composite.compose and not composite.overrides:
        return composite

    composite_slug = composite.metadata.name

    # Cycle detection (FR-012) — check BEFORE pushing onto the stack so a
    # self-cycle (A → A) is caught on the first repeat. See R-004.
    if composite_slug in _resolution_stack:
        raise CompositionCycleError(chain=_resolution_stack + [composite_slug])

    new_stack = _resolution_stack + [composite_slug]

    # -------------------------------------------------------------------------
    # Stage 1: seed `resolved` with the composite's INLINE controls, each
    # stamped with provenance pointing at the composite itself. They are
    # treated as if they came from a `compose source = <composite>` block
    # so conflict-detection tracking (US3) sees a uniform shape.
    # -------------------------------------------------------------------------
    resolved: dict[str, ControlConfig] = {}
    contributor: dict[str, str] = {}
    sources: list[tuple[str, FrameworkConfig]] = []
    for cid, ctrl in composite.controls.items():
        resolved[cid] = _clone_with_provenance(
            ctrl,
            composed_from=composite_slug,
            original_id=cid,
        )
        contributor[cid] = composite_slug

    # -------------------------------------------------------------------------
    # Stage 2: walk `[[compose]]` blocks in TOML file order.
    # -------------------------------------------------------------------------
    for block in composite.compose:
        # Source resolution. The loader is parse-only by contract, so the
        # returned config still has its own `compose`/`overrides` set if
        # the source is itself a composite — that gets resolved on the
        # recursive call below, under the SHARED `_resolution_stack`.
        raw_source = _load_source_with_cache(block.source, _source_cache, source_loader)
        if raw_source is None:
            raise CompositionMissingSourceError(source=block.source)

        # Version-constraint check runs against the SOURCE's own metadata,
        # not its (eventually) resolved version. This matches what the
        # composite author can reason about — the package they installed.
        _check_version_constraint(block, raw_source)

        # Recursive composition (FR-018). If the source has composition
        # state, recursion drives it under our shared stack; idempotence
        # short-circuits the non-composite case so this is a cheap call.
        source_config = resolve_composition(
            raw_source,
            source_loader=source_loader,
            _source_cache=_source_cache,
            _resolution_stack=new_stack,
        )

        # Apply this block's filters against the source's RESOLVED control
        # set (per FR-018 — composing on effective behavior, not raw config).
        selected_ids = _select_controls(block, source_config.controls)
        sources.append((block.source, source_config))

        # Source file order, not set order: remediation runs in control order,
        # so it decides which control creates a file two of them share.
        for cid in (c for c in source_config.controls if c in selected_ids):
            src_ctrl = source_config.controls[cid]
            # Preserve ultimate-source provenance across recursion (R-006 /
            # FR-018): if the source's control is already stamped, those
            # tags identify the ULTIMATE non-composite origin, so don't
            # overwrite them. Otherwise stamp this block's source slug as
            # the origin.
            effective_from = src_ctrl.tags.get(_TAG_COMPOSED_FROM, block.source)
            effective_id = src_ctrl.tags.get(_TAG_ORIGINAL_CONTROL_ID, cid)
            new_ctrl = _clone_with_provenance(
                src_ctrl,
                composed_from=effective_from,
                original_id=effective_id,
            )

            if cid in resolved:
                # Conflict decision tree (FR-009 / FR-010 / FR-011 + F-11
                # clarification on mode-independence). The checks run in
                # this order:
                #
                # 1. If an [overrides."ID"] block targets this ID, skip
                #    the later compose contribution silently — the
                #    override layers onto the EARLIEST compose block's
                #    contribution. This rule holds in BOTH modes (strict
                #    AND allow_conflicts) per the F-11 clarification:
                #    the override is a per-control acknowledgement of
                #    the conflict, so it always wins, and the base
                #    selection is always "earliest in TOML file order".
                # 2. Otherwise, if allow_conflicts is set on the
                #    composition root, the LATER compose block wins
                #    (last-wins by file order) and an INFO log is
                #    emitted naming both sources.
                # 3. Otherwise (strict-by-default), raise.
                if cid in composite.overrides:
                    # Override will replace the earliest contribution
                    # at stage 3; skip this later compose-block
                    # contribution entirely. No log — overrides resolve
                    # conflicts silently because the per-control
                    # acknowledgement is explicit.
                    continue

                if composite.allow_conflicts:
                    log.info(
                        "Composition conflict on %s: %s overrides %s (allow_conflicts=true)",
                        cid,
                        block.source,
                        contributor[cid],
                    )
                    resolved[cid] = new_ctrl
                    contributor[cid] = block.source
                    continue

                raise CompositionConflictError(
                    control_id=cid,
                    sources=(contributor[cid], block.source),
                )

            resolved[cid] = new_ctrl
            contributor[cid] = block.source

    # -------------------------------------------------------------------------
    # Stage 3: override application. Runs AFTER all compose blocks have
    # populated `resolved`. Per FR-011 (and the F-11 clarification), an
    # override layers onto whatever the compose phase produced for that ID —
    # which, by stage 2's `if cid in resolved: ... raise` placeholder until
    # US3 lands, is the EARLIEST compose block's contribution.
    #
    # Three rejection paths run before any field is applied:
    #
    # - V2.1 / FR-007: `[overrides."ID"]` targeting an ID not in `resolved`
    #   → CompositionOrphanOverrideError. No silent acceptance of dead
    #   overrides.
    # - V2.2 / FR-008: override fields that aren't on the real
    #   `ControlConfig` schema → CompositionUnknownFieldError. This is the
    #   "no friendly aliases" guarantee from F-2 (a user typing
    #   `severity = 8.5` hits this, not a silent rename to
    #   `security_severity`).
    # - V2.4: override redefinitions of provenance keys (`_composed_from`,
    #   `_original_control_id`) are silently dropped with a WARNING. The
    #   compose-block recursion already established the correct ultimate
    #   source; an override should not be able to disguise it.
    # -------------------------------------------------------------------------
    override_count = 0
    for override_id, override in composite.overrides.items():
        if override_id not in resolved:
            raise CompositionOrphanOverrideError(orphan_id=override_id)
        _validate_override_fields(override_id, override)
        resolved[override_id] = _apply_override(override_id, resolved[override_id], override, composite_slug)
        override_count += 1

    # Stage 4: the templates and context keys of every source that has at
    # least one control in the resolved set.
    contributing = set(contributor.values())
    templates, definitions = _inherit_definitions(
        composite, [(slug, config) for slug, config in sources if slug in contributing]
    )

    log.debug(
        "Resolved composite %s: %d controls (%d inline + %d composed, %d overrides applied)",
        composite_slug,
        len(resolved),
        len(composite.controls),
        len(resolved) - len(composite.controls),
        override_count,
    )

    return composite.model_copy(
        update={
            "controls": resolved,
            "templates": templates,
            "context": composite.context.model_copy(update={"definitions": definitions}),
            "compose": [],
            "overrides": {},
        }
    )


# Re-export for callers that need to introspect provenance tags by name
# rather than hard-coding strings.
__all__ += [
    "_TAG_COMPOSED_FROM",
    "_TAG_ORIGINAL_CONTROL_ID",
    "_TAG_PASSES_FROM",
]
