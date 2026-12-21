"""The ``[execution]`` operator policy (#824; framework-design 16.2)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from darnit.config.operator import loader
from darnit.config.operator.loader import OperatorConfigError, load_operator_config
from darnit.config.operator.schema import ExecutionSettings, OperatorConfig, RemediationSettings
from darnit.remediation.platform import resolve_policy


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


@pytest.mark.unit
def test_absent_section_means_prompt_for_both() -> None:
    cfg = OperatorConfig.model_validate({"schema_version": 1})

    assert cfg.execution == ExecutionSettings(container="prompt", host="prompt")


@pytest.mark.unit
@pytest.mark.parametrize("value", ["prompt", "manual", "auto"])
def test_container_accepts_every_policy(value: str) -> None:
    assert (
        OperatorConfig.model_validate({"schema_version": 1, "execution": {"container": value}}).execution.container
        == value
    )


@pytest.mark.unit
@pytest.mark.parametrize("value", ["prompt", "manual"])
def test_host_accepts_prompt_and_manual(value: str) -> None:
    assert OperatorConfig.model_validate({"schema_version": 1, "execution": {"host": value}}).execution.host == value


@pytest.mark.unit
@pytest.mark.parametrize(
    ("section", "loc"),
    [
        ({"host": "auto"}, ("execution", "host")),
        ({"host": "always"}, ("execution", "host")),
        ({"container": "yes"}, ("execution", "container")),
        ({"container": True}, ("execution", "container")),
        ({"batch": "auto"}, ("execution", "batch")),
        ({"client_approval": ["container"]}, ("execution", "client_approval")),
    ],
)
def test_host_auto_unknown_keys_and_values_are_rejected(section: dict, loc: tuple) -> None:
    with pytest.raises(ValidationError) as exc:
        OperatorConfig.model_validate({"schema_version": 1, "execution": section})

    assert loc in [e["loc"] for e in exc.value.errors()]


@pytest.mark.unit
def test_host_auto_in_the_file_stops_loading(tmp_path: Path) -> None:
    cfg = _write(tmp_path / "config.toml", 'schema_version = 1\n\n[execution]\nhost = "auto"\n')

    with pytest.raises(OperatorConfigError, match="execution.host"):
        load_operator_config(cfg)


@pytest.mark.unit
def test_the_policy_reaches_the_gate_from_operator_configuration(tmp_path: Path) -> None:
    cfg = _write(
        tmp_path / "operator" / "config.toml",
        'schema_version = 1\n\n[execution]\ncontainer = "auto"\nhost = "manual"\n\n[remediation]\nplatform = "manual"\n',
    )
    loader.set_launch_options(cfg)
    repo = tmp_path / "repo"
    repo.mkdir()

    resolved = resolve_policy(repo)

    assert resolved.execution == ExecutionSettings(container="auto", host="manual")
    assert resolved.settings == RemediationSettings(platform="manual", high_impact="prompt")
    assert resolved.operator_config_digest


@pytest.mark.unit
def test_an_execution_table_in_the_audited_repository_is_ignored(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".project").mkdir(parents=True)
    (repo / ".baseline.toml").write_text('[execution]\ncontainer = "auto"\nhost = "auto"\n')
    (repo / ".project" / "darnit.yaml").write_text("execution:\n  container: auto\n  host: auto\n")
    (repo / ".darnit.toml").write_text('schema_version = 1\n[execution]\ncontainer = "auto"\n')

    resolved = resolve_policy(repo)

    assert resolved.execution == ExecutionSettings(container="prompt", host="prompt")


@pytest.mark.unit
def test_an_operator_configuration_inside_the_repository_is_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    cfg = _write(repo / "darnit-config.toml", 'schema_version = 1\n\n[execution]\ncontainer = "auto"\n')
    loader.set_launch_options(cfg)

    with pytest.raises(OperatorConfigError):
        resolve_policy(repo)
