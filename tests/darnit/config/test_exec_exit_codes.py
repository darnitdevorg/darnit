"""Exec steps reject contradictory or malformed exit-code declarations at load time."""

from __future__ import annotations

import pytest

from darnit.config.control_loader import validate_remediation_steps, validate_step_authority
from darnit.config.framework_schema import HandlerInvocation
from darnit.core.errors import AuthorityViolation


def _validate(**step: object) -> None:
    validate_step_authority("exit-codes-fw", "EXEC-01", [HandlerInvocation(handler="exec", **step)])


@pytest.mark.unit
class TestExecExitCodes:
    def test_overlapping_pass_and_fail_codes_fail_loading(self) -> None:
        with pytest.raises(AuthorityViolation, match="EXEC-01.*pass\\[0\\]:exec.*both declare"):
            _validate(command=["true"], pass_exit_codes=[0, 1], fail_exit_codes=[1])

    def test_default_pass_code_zero_cannot_also_be_a_fail_code(self) -> None:
        with pytest.raises(AuthorityViolation, match=r"both declare exit code\(s\) \[0\]"):
            _validate(command=["false"], fail_exit_codes=[0])

    def test_remediation_exec_rejects_overlap_too(self) -> None:
        inv = HandlerInvocation(
            handler="exec",
            command=["true"],
            pass_exit_codes=[0, 2],
            fail_exit_codes=[2],
        )
        with pytest.raises(AuthorityViolation, match="remediation\\[0\\]:exec.*both declare"):
            validate_remediation_steps("exit-codes-fw", "EXEC-01", [inv])

    @pytest.mark.parametrize("key", ["pass_exit_codes", "fail_exit_codes"])
    @pytest.mark.parametrize("bad", ["0", 1, ["0"], [True], None])
    def test_non_integer_code_lists_fail_loading(self, key: str, bad: object) -> None:
        with pytest.raises(AuthorityViolation, match=f"{key} must be a list of integers"):
            _validate(command=["true"], **{key: bad})

    def test_distinct_codes_load(self) -> None:
        _validate(command=["true"], pass_exit_codes=[0, 2], fail_exit_codes=[1])
        _validate(command=["true"], pass_exit_codes=[], fail_exit_codes=[0])
