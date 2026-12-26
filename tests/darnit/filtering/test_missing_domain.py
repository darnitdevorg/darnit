"""Domain filters exclude controls with no known domain."""

from types import SimpleNamespace

import pytest

from darnit.filtering import matches_filter, parse_filter


@pytest.mark.parametrize("operator", ["=", "!="])
def test_missing_domain_does_not_match(operator):
    control = SimpleNamespace(control_id="HELLO", domain=None)
    assert not matches_filter(control, parse_filter(f"domain{operator}AC"))


@pytest.mark.parametrize(
    ("control", "filter_text", "expected"),
    [
        (SimpleNamespace(control_id="HELLO", domain="AC"), "domain=AC", True),
        (SimpleNamespace(control_id="HELLO", domain="AC"), "domain!=AC", False),
        (SimpleNamespace(control_id="HELLO", domain="VM"), "domain!=AC", True),
        (SimpleNamespace(control_id="OSPS-AC-01.01", domain=None), "domain=AC", True),
    ],
)
def test_known_domain_still_matches(control, filter_text, expected):
    assert matches_filter(control, parse_filter(filter_text)) is expected
