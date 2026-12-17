"""A project.yaml in the current upstream CNCF format is read, not rejected (#498)."""

from datetime import date
from pathlib import Path

import pytest
import yaml

from darnit.config.loader import load_project_config_checked, save_project_config
from darnit.config.schema import ProjectConfig

UPSTREAM_PROJECT = """\
schema_version: "1.0.0"
slug: widget
name: widget
description: A widget
maturity_log:
  - phase: sandbox
    date: 2026-03-18T14:41:43Z
  - phase: incubating
    date: "2026-11-02T03:31:40Z"
repositories:
  - url: https://github.com/acme/widget
    primary: true
  - https://github.com/acme/widget-docs
project_lead:
  - alice
  - bob
package_managers:
  docker:
    - ghcr.io/acme/widget
    - ghcr.io/acme/widget-arm
  pypi: widget
slack_channels:
  - name: "#widget"
    primary: true
security:
  policy:
    path: SECURITY.md
"""


@pytest.mark.unit
def test_upstream_shapes_are_read(tmp_path: Path) -> None:
    (tmp_path / ".project").mkdir()
    (tmp_path / ".project" / "project.yaml").write_text(UPSTREAM_PROJECT, encoding="utf-8")

    files = load_project_config_checked(str(tmp_path))

    assert files.project.state == "valid", files.project.errors
    config = files.config
    assert config.repositories == ["https://github.com/acme/widget", "https://github.com/acme/widget-docs"]
    assert config.project_lead == "alice"
    assert [entry.date for entry in config.maturity_log] == [date(2026, 3, 18), date(2026, 11, 2)]
    assert config.package_managers == {"docker": "ghcr.io/acme/widget", "pypi": "widget"}
    assert config.get_path("security", "policy") == "SECURITY.md"


@pytest.mark.unit
def test_upstream_fields_are_written_to_project_yaml(tmp_path: Path) -> None:
    config = ProjectConfig.model_validate(
        {
            "name": "widget",
            "slug": "widget",
            "project_lead": "alice",
            "package_managers": {"pypi": "widget"},
            "landscape": {"category": "Provisioning", "subcategory": "Security & Compliance"},
        }
    )

    save_project_config(config, str(tmp_path))

    project = yaml.safe_load((tmp_path / ".project" / "project.yaml").read_text(encoding="utf-8"))
    assert {"slug", "project_lead", "package_managers", "landscape"} <= set(project)
    extension = tmp_path / ".project" / "darnit.yaml"
    if extension.exists():
        written = yaml.safe_load(extension.read_text(encoding="utf-8")) or {}
        assert not {"slug", "project_lead", "package_managers", "landscape"} & set(written)
