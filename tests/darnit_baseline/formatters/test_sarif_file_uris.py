from urllib.parse import unquote, urlsplit

import pytest

from darnit_baseline.formatters.sarif import get_location_for_control


@pytest.mark.parametrize(
    ("filename", "encoded"),
    [
        ("build.yml", "build.yml"),
        ("build linux.yml", "build%20linux.yml"),
        ("build#linux.yml", "build%23linux.yml"),
        ("build%20linux.yml", "build%2520linux.yml"),
        ("构建.yml", "%E6%9E%84%E5%BB%BA.yml"),
    ],
)
def test_sarif_file_uri(tmp_path, filename, encoded):
    workflow = tmp_path / ".github/workflows" / filename
    workflow.parent.mkdir(parents=True)
    workflow.touch()

    location = get_location_for_control("OSPS-BR-01.01", str(tmp_path))
    uri = location["physicalLocation"]["artifactLocation"]["uri"]

    assert uri == f".github/workflows/{encoded}"
    assert tmp_path / unquote(urlsplit(uri).path) == workflow
