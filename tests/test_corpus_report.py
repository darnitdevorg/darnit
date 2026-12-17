from types import SimpleNamespace

import pytest

from scripts.corpus_report import measurement_errors


def make_report(unknown_labels=None, controls=None, measured_steps=None):
    return SimpleNamespace(
        unknown_labels=unknown_labels or [],
        controls=controls if controls is not None else [object()],
        steps=[
            SimpleNamespace(measured=measured)
            for measured in (measured_steps if measured_steps is not None else [True])
        ],
    )


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        (
            make_report(unknown_labels=["unknown"]),
            ["1 unknown label(s) do not match the selected framework"],
        ),
        (
            make_report(controls=[]),
            ["no labelled control measurements were produced"],
        ),
        (
            make_report(measured_steps=[False, False]),
            ["no step measurement rows were produced"],
        ),
        (
            make_report(unknown_labels=["a", "b"], controls=[]),
            [
                "2 unknown label(s) do not match the selected framework",
                "no labelled control measurements were produced",
            ],
        ),
        (
            make_report(unknown_labels=["a"], measured_steps=[False]),
            [
                "1 unknown label(s) do not match the selected framework",
                "no step measurement rows were produced",
            ],
        ),
        (
            make_report(
                unknown_labels=["a"],
                controls=[],
                measured_steps=[False],
            ),
            [
                "1 unknown label(s) do not match the selected framework",
                "no labelled control measurements were produced",
                "no step measurement rows were produced",
            ],
        ),
    ],
)
def test_invalid_measurements_fail(report, expected):
    assert measurement_errors(report) == expected


def test_valid_measurements_have_no_errors():
    assert measurement_errors(make_report()) == []
