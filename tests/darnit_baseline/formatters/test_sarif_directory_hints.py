import pytest

from darnit_baseline.formatters.sarif import get_location_for_control


@pytest.mark.parametrize("readme", [False, True])
def test_sarif_issue_template_location(tmp_path, readme):
    template = tmp_path / ".github/ISSUE_TEMPLATE/bug_report.md"
    template.parent.mkdir(parents=True)
    template.touch()
    if readme:
        (tmp_path / "README.md").touch()

    location = get_location_for_control("OSPS-DO-02.01", str(tmp_path))

    assert location["physicalLocation"]["artifactLocation"]["uri"] == ".github/ISSUE_TEMPLATE/bug_report.md"


@pytest.mark.parametrize(
    ("files", "expected"),
    [([], "README.md"), (["notes.md"], ".github/workflows/notes.md"),
     (["z.yml", "a.yml", "README.md"], ".github/workflows/a.yml")],
)
def test_sarif_directory_selects_regular_file(tmp_path, monkeypatch, files, expected):
    workflows = tmp_path / ".github/workflows"
    workflows.mkdir(parents=True)
    (workflows / "0.yml").mkdir()
    (tmp_path / "README.md").touch()
    for name in files:
        (workflows / name).touch()
    monkeypatch.setattr("darnit_baseline.formatters.sarif.os.listdir", lambda _: ["0.yml", *files])

    location = get_location_for_control("OSPS-BR-01.01", str(tmp_path))

    assert location["physicalLocation"]["artifactLocation"]["uri"] == expected
