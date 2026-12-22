"""Missing severity must not match numeric severity filters."""

from types import SimpleNamespace

import pytest

from darnit.filtering.filters import matches_filter, parse_filter


@pytest.mark.parametrize("operator", ["<", "<=", "=", "!=", ">=", ">"])
@pytest.mark.parametrize(
    "control",
    [
        SimpleNamespace(metadata={}),
        SimpleNamespace(metadata={"security_severity": None}),
        SimpleNamespace(security_severity=None),
    ],
)
def test_missing_severity_never_matches(control, operator):
    assert not matches_filter(control, parse_filter(f"severity{operator}3"))


@pytest.mark.parametrize(
    "control",
    [SimpleNamespace(metadata={"security_severity": 0.0}), SimpleNamespace(security_severity=0.0)],
)
def test_zero_severity_remains_comparable(control):
    assert matches_filter(control, parse_filter("severity<3"))


def test_recorded_severity_remains_comparable():
    control = SimpleNamespace(metadata={"security_severity": 7.5})
    assert matches_filter(control, parse_filter("severity>=7"))
    assert not matches_filter(control, parse_filter("severity<3"))
