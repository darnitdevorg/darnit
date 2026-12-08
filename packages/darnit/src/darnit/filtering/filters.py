"""Filter parsing and matching for CLI tag-based filtering.

Supports filtering controls by attributes like level, domain, tags, and severity.

Usage:
    # Parse filters from --tags arguments
    filters = parse_tags_arg(['level=1', 'domain=VM,security'])

    # Check if a control matches all filters
    if matches_filters(control, filters):
        ...

Grammar:
    filter := key_value | bare_tag
    key_value := key operator value
    key := "level" | "domain" | "severity" | <any_tag_key>
    operator := "=" | "<=" | ">=" | "<" | ">" | "!="
    bare_tag := string  # Matches against tags dict (key exists with truthy value)

Filter Logic:
    - Different fields: AND logic (level=1,domain=AC -> level=1 AND domain=AC)
    - Same field repeated with '=' or bare tag: OR logic (priority=low,priority=high -> priority=low OR priority=high)
    - Same field repeated with range ('<', '<=', '>', '>=') or '!=': AND logic
      (severity>=5.0,severity<=8.0 -> severity>=5.0 AND severity<=8.0;
       domain!=AC,domain!=VM -> domain!=AC AND domain!=VM)
    - Missing tags: Control is EXCLUDED (not included)

Examples:
    level=1                      # level equals 1
    level<=2                     # level <= 2
    domain=VM                    # domain equals VM
    security                     # 'security' key exists in tags with truthy value
    severity>=7.0                # security_severity >= 7.0
    priority=low,priority=high   # priority is low OR high
    level=1,priority=high        # level=1 AND priority=high
"""

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

# Operators in order of precedence (longer operators first to avoid partial matches)
OPERATORS = ["<=", ">=", "!=", "=", "<", ">"]


@dataclass
class ControlFilter:
    """A single filter condition."""

    field: str  # 'level', 'domain', 'tags', 'severity'
    operator: str  # '=', '<=', '>=', '<', '>', '!=', 'in'
    value: Any  # The value to compare


def parse_value(value_str: str) -> bool | int | float | str:
    """Parse a filter value string into appropriate type.

    Args:
        value_str: The string value to parse

    Returns:
        Parsed value as bool, int, float, or string. Lowercase true/false are booleans.
    """
    value_str = value_str.strip()

    if value_str in ("true", "false"):
        return value_str == "true"

    # Try integer
    try:
        return int(value_str)
    except ValueError:
        pass

    # Try float
    try:
        return float(value_str)
    except ValueError:
        pass

    # Return as string
    return value_str


def _validate_value(key: str, value: bool | int | float | str, filter_str: str) -> None:
    """Reject values that ``matches_filter`` could not compare for this field.

    ``level`` is compared as an integer and ``severity`` as a number, so a
    non-numeric value (or a fractional level) would otherwise only fail later,
    inside ``matches_filter``, with an uncaught ``ValueError``.

    Raises:
        ValueError: If the value is not valid for the field.
    """
    if key == "level" and (isinstance(value, bool) or not isinstance(value, int)):
        raise ValueError(f"Invalid filter '{filter_str}': level must be an integer, got '{value}'")
    if key == "severity" and (isinstance(value, bool) or not isinstance(value, (int, float))):
        raise ValueError(f"Invalid filter '{filter_str}': severity must be a number, got '{value}'")


def parse_filter(filter_str: str) -> ControlFilter:
    """Parse a filter string like 'level=1' or 'security'.

    Args:
        filter_str: The filter string to parse

    Returns:
        A ControlFilter instance

    Raises:
        ValueError: If ``level`` is not an integer or ``severity`` is not a number.

    Examples:
        >>> parse_filter('level=1')
        ControlFilter(field='level', operator='=', value=1)

        >>> parse_filter('level<=2')
        ControlFilter(field='level', operator='<=', value=2)

        >>> parse_filter('security')
        ControlFilter(field='tags', operator='in', value='security')
    """
    filter_str = filter_str.strip()

    # Handle comparison operators (check longer operators first)
    for op in OPERATORS:
        if op in filter_str:
            parts = filter_str.split(op, 1)
            if len(parts) == 2:
                key = parts[0].strip()
                value = parse_value(parts[1])
                _validate_value(key, value, filter_str)
                return ControlFilter(field=key, operator=op, value=value)

    # Bare value = tag filter (e.g., "security" matches controls with that tag)
    return ControlFilter(field="tags", operator="in", value=filter_str)


def parse_tags_arg(tags_args: list[str] | None) -> list[ControlFilter]:
    """Parse all --tags arguments into filters.

    Handles both multiple --tags args and comma-separated values within a single arg.

    Args:
        tags_args: List of --tags argument values

    Returns:
        List of ControlFilter instances

    Examples:
        >>> parse_tags_arg(['level=1', 'domain=VM'])
        [ControlFilter(...), ControlFilter(...)]

        >>> parse_tags_arg(['level=1,domain=VM,security'])
        [ControlFilter(...), ControlFilter(...), ControlFilter(...)]
    """
    if not tags_args:
        return []

    filters = []
    for arg in tags_args:
        # Handle comma-separated within single arg
        for part in arg.split(","):
            part = part.strip()
            if part:
                filters.append(parse_filter(part))

    return filters


def compare(actual: Any, operator: str, expected: Any) -> bool:
    """Compare two values using the specified operator.

    Args:
        actual: The actual value from the control
        operator: The comparison operator
        expected: The expected value from the filter

    Returns:
        True if the comparison succeeds
    """
    if actual is None:
        return False

    try:
        if operator == "=":
            return actual == expected
        elif operator == "!=":
            return actual != expected
        elif operator == "<=":
            return actual <= expected
        elif operator == ">=":
            return actual >= expected
        elif operator == "<":
            return actual < expected
        elif operator == ">":
            return actual > expected
    except TypeError:
        # Comparison failed (e.g., incompatible types)
        return False

    return False


def _has_tag(tags: Any, tag_name: Any) -> bool:
    """Return True if ``tag_name`` is present in ``tags`` (and truthy for dict tags)."""
    if isinstance(tags, dict):
        return bool(tags.get(tag_name))
    return tag_name in tags


def _control_tags(control: Any) -> Any:
    """Return a control's tags from ``metadata['tags']`` or ``control.tags``."""
    metadata = getattr(control, "metadata", None)
    if isinstance(metadata, dict) and "tags" in metadata and metadata["tags"] is not None:
        return metadata["tags"]
    tags = getattr(control, "tags", None)
    if tags is not None:
        return tags
    return []


def matches_filter(control: Any, f: ControlFilter) -> bool:
    """Check if a control matches a single filter.

    Args:
        control: A ControlSpec instance
        f: A ControlFilter to check against

    Returns:
        True if the control matches the filter
    """
    if f.field == "level":
        return compare(control.level, f.operator, int(f.value))

    elif f.field == "domain":
        # Domain is extracted from control_id (e.g., OSPS-AC-03.01 -> AC)
        domain = getattr(control, "domain", None)
        if domain is None and hasattr(control, "control_id"):
            # Extract domain from control_id pattern: OSPS-XX-NN.NN
            parts = control.control_id.split("-")
            if len(parts) >= 2:
                domain = parts[1]
        if f.operator in ("=", "!="):
            return compare(domain, f.operator, f.value)
        return False

    elif f.field == "tags":
        tags = _control_tags(control)
        if f.operator == "!=":
            return not _has_tag(tags, f.value)
        return _has_tag(tags, f.value)

    elif f.field == "severity":
        # Get severity from metadata
        severity = None
        if hasattr(control, "metadata") and isinstance(control.metadata, dict):
            severity = control.metadata.get("security_severity")
        elif hasattr(control, "security_severity"):
            severity = control.security_severity

        return compare(severity, f.operator, float(f.value))

    else:
        # Check if field exists in control's tags dict (for arbitrary tag filtering)
        tags = getattr(control, "tags", None) or {}
        if f.field in tags:
            return compare(tags[f.field], f.operator, f.value)

        # Also check metadata for backward compatibility
        metadata = getattr(control, "metadata", None) or {}
        if f.field in metadata:
            return compare(metadata[f.field], f.operator, f.value)

        # Field not found - exclude this control (user asked for a tag it doesn't have)
        return False


def group_filters_by_field(filters: list[ControlFilter]) -> dict[str, list[ControlFilter]]:
    """Group filters by field name.

    Args:
        filters: List of ControlFilter instances

    Returns:
        Dict mapping field names to lists of filters for that field
    """
    grouped: dict[str, list[ControlFilter]] = defaultdict(list)
    for f in filters:
        grouped[f.field].append(f)
    return dict(grouped)


def matches_filters(control: Any, filters: list[ControlFilter]) -> bool:
    """Check if a control matches filters using AND/OR logic.

    Logic:
        - Different fields: AND logic (all field groups must match)
        - Same field repeated with ``=`` or bare tag (``in``): OR logic
          (e.g., ``priority=low,priority=high`` -> low OR high)
        - Same field repeated with range operators (``<``, ``<=``, ``>``, ``>=``)
          or negation (``!=``): AND logic
          (e.g., ``severity>=5.0,severity<=8.0`` -> >= 5.0 AND <= 8.0;
           ``domain!=AC,domain!=VM`` -> != AC AND != VM)

    Args:
        control: A ControlSpec instance
        filters: List of ControlFilter instances

    Returns:
        True if the control matches the filter logic
    """
    if not filters:
        return True

    # Group filters by field
    grouped = group_filters_by_field(filters)

    for _field, field_filters in grouped.items():
        positive_eq = [f for f in field_filters if f.operator in ("=", "in")]
        conjunctive = [f for f in field_filters if f.operator not in ("=", "in")]

        # Positive equality / bare-tag filters on the same field use OR logic.
        if positive_eq and not any(matches_filter(control, f) for f in positive_eq):
            return False

        # Range bounds (<, <=, >, >=) and negations (!=) on the same field use AND logic.
        if conjunctive and not all(matches_filter(control, f) for f in conjunctive):
            return False

    return True


def filter_controls(
    controls: list[Any],
    filters: list[ControlFilter] | None = None,
    include_ids: set | None = None,
    exclude_ids: set | None = None,
) -> list[Any]:
    """Filter controls by filters and include/exclude lists.

    Args:
        controls: List of ControlSpec instances
        filters: Optional list of ControlFilter instances
        include_ids: Optional set of control IDs to include (if set, only these are included)
        exclude_ids: Optional set of control IDs to exclude

    Returns:
        Filtered list of controls
    """
    if not controls:
        return []

    filters = filters or []
    exclude_ids = exclude_ids or set()

    filtered = []
    for control in controls:
        control_id = getattr(control, "control_id", None)

        # Check include list (if specified, only include these)
        if include_ids and control_id not in include_ids:
            continue

        # Check exclude list
        if control_id in exclude_ids:
            continue

        # Check tag filters
        if not matches_filters(control, filters):
            continue

        filtered.append(control)

    return filtered
