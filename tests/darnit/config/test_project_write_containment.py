"""Writes to ``.project/`` never follow a symlink outside the repository (framework-design 3.0.4)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from darnit.config.context_schema import ContextDefinition, ContextType
from darnit.config.context_writes import create_extension_file, record_value_confirmation
from darnit.config.loader import (
    ProjectFilesInvalid,
    load_project_config_checked,
    render_project_config_update,
    save_project_config,
)
from darnit.config.operator.migrate import MigrationError, migrate_baseline_toml
from darnit.config.operator.schema import OperatorConfig
from darnit.config.schema import ProjectConfig
from darnit.context.dot_project import DotProjectWriter
from darnit.core.repo_files import OutsideRepositoryError

TARGET = "github.com/example-org/project"
NOW = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)


def _symlink(link: Path, target: Path, *, directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")


def _operator() -> OperatorConfig:
    return OperatorConfig.model_validate({"schema_version": 1, "trust": {"repos": [TARGET]}})


def _definitions() -> dict[str, ContextDefinition]:
    return {"maintainers": ContextDefinition(type=ContextType.LIST, prompt="?")}


def _confirm(repo: Path):
    return record_value_confirmation(
        str(repo),
        "maintainers",
        ["@alice"],
        target=TARGET,
        operator=_operator(),
        definitions=_definitions(),
        now=NOW,
        env={},
    )


@pytest.mark.unit
class TestEscapingProjectDirectory:
    @pytest.mark.parametrize("write_kind", ["confirmation", "save", "render", "writer", "sidecar"])
    def test_no_writer_follows_a_project_symlink_outside(self, tmp_path: Path, write_kind: str) -> None:
        repo = tmp_path / "repo"
        outside = tmp_path / "outside"
        repo.mkdir()
        outside.mkdir()
        _symlink(repo / ".project", outside, directory=True)

        if write_kind == "confirmation":
            result = _confirm(repo)
            assert result.outcome == "refused"
            assert any("outside" in error for error in result.errors)
        elif write_kind == "save":
            with pytest.raises(OutsideRepositoryError):
                save_project_config(ProjectConfig(name="example"), str(repo))
        elif write_kind == "render":
            with pytest.raises(ProjectFilesInvalid, match="outside"):
                render_project_config_update(str(repo), ["security.contact"], lambda config: None)
        elif write_kind == "writer":
            with pytest.raises(OutsideRepositoryError):
                DotProjectWriter(repo).update({"security": {"policy": {"path": "SECURITY.md"}}})
        else:
            from darnit_baseline.threat_model.discovery_models import MitigationSidecar
            from darnit_baseline.threat_model.sidecar import save_sidecar

            with pytest.raises(OutsideRepositoryError):
                save_sidecar(repo, MitigationSidecar(entries=[]))

        assert list(outside.iterdir()) == []

    def test_checked_files_report_the_escaping_entry(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        outside = tmp_path / "outside"
        repo.mkdir()
        outside.mkdir()
        _symlink(repo / ".project", outside, directory=True)

        files = load_project_config_checked(str(repo))

        assert files.invalid
        assert any(".project resolves outside the repository" in error for error in files.errors)

    def test_migration_refuses_before_writing(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        outside = tmp_path / "outside"
        repo.mkdir()
        outside.mkdir()
        (repo / ".baseline.toml").write_text(
            '[controls."OSPS-BR-02.01"]\nstatus = "n/a"\nreason = "No releases yet"\n',
            encoding="utf-8",
        )
        _symlink(repo / ".project", outside, directory=True)

        with pytest.raises(MigrationError, match="outside"):
            migrate_baseline_toml(repo)

        assert list(outside.iterdir()) == []


@pytest.mark.unit
class TestDanglingSymlink:
    def test_confirmation_does_not_create_a_file_outside(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        outside = tmp_path / "outside"
        (repo / ".project").mkdir(parents=True)
        outside.mkdir()
        target = outside / "new.yaml"
        _symlink(repo / ".project" / "darnit.yaml", target)

        result = _confirm(repo)

        assert result.outcome == "refused"
        assert not target.exists()

    def test_create_extension_file_does_not_create_a_directory_outside(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        outside = tmp_path / "outside"
        repo.mkdir()
        outside.mkdir()
        target = outside / "new-project-dir"
        _symlink(repo / ".project", target, directory=True)

        result = create_extension_file(str(repo))

        assert result.outcome == "refused"
        assert not target.exists()


@pytest.mark.unit
class TestDirectLoaderWrites:
    def test_update_extension_file_requires_containment(self, tmp_path: Path) -> None:
        from darnit.config.loader import update_extension_file

        repo = tmp_path / "repo"
        outside = tmp_path / "outside"
        (repo / ".project").mkdir(parents=True)
        outside.mkdir()
        target = outside / "new.yaml"
        _symlink(repo / ".project" / "darnit.yaml", target)

        with pytest.raises(OutsideRepositoryError):
            update_extension_file(str(repo), lambda data: data.update({"context": {}}))

        assert not target.exists()

    def test_update_yaml_file_without_root_keeps_its_direct_path_api(self, tmp_path: Path) -> None:
        from darnit.config.loader import update_yaml_file

        path = tmp_path / "plain.yaml"
        path.write_text("a: 1\n", encoding="utf-8")

        assert update_yaml_file(str(path), lambda data: data.__setitem__("b", 2))
        assert path.read_text(encoding="utf-8") == "a: 1\nb: 2\n"
