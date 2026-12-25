"""Regenerating the threat model removes the findings pages of classes that are gone (#1411)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from darnit.cli import _remediation_lines
from darnit.config.framework_schema import HandlerInvocation, RemediationConfig
from darnit.remediation import manifest
from darnit.remediation.executor import RemediationExecutor, WriteRefused
from darnit.remediation.plan import FileChange, content_digest
from darnit.remediation.platform.policy import describe_plan_item
from darnit_baseline.tools import commit_remediation_changes, generate_threat_model

TM = "docs/threatmodel"
SUMMARY = f"{TM}/SUMMARY.md"
STALE = f"{TM}/findings/python-info_disc-open_call.md"
SHELL = "import subprocess\n\n\ndef run(cmd):\n    return subprocess.run(cmd, shell=True)\n"
OPEN = "\n\ndef read(name):\n    return open(name).read()\n"


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "t")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "t@example.com")


@pytest.fixture(autouse=True, scope="module")
def _plugin_handlers() -> None:
    from darnit_baseline.implementation import OSPSBaselineImplementation

    OSPSBaselineImplementation().register_handlers()


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "init.defaultBranch=main", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout


def _commit(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--no-gpg-sign", "-m", "update")


def _generate(repo: Path) -> str:
    return generate_threat_model(local_path=str(repo), output_path=SUMMARY)


def _run(repo: Path) -> manifest.RunManifest:
    run = manifest.load_run(manifest.repository_identity(str(repo)), checkout=repo)
    assert run is not None
    return run


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A committed threat model with a page for ``open()``, whose only call was then removed."""
    path = tmp_path / "repo"
    path.mkdir()
    (path / "app.py").write_text(SHELL + OPEN, encoding="utf-8")
    _git(path, "init", "-q")
    _commit(path)
    _generate(path)
    assert (path / STALE).is_file()
    (path / "app.py").write_text(SHELL, encoding="utf-8")
    _commit(path)
    return path


def _remediation() -> RemediationConfig:
    return RemediationConfig(
        handlers=[HandlerInvocation(handler="generate_threat_model", path=SUMMARY, overwrite=True)]
    )


def _delete(repo: Path, path: str = STALE) -> FileChange:
    return FileChange(path=path, action="delete", before_digest=content_digest((repo / path).read_bytes()))


@pytest.mark.parametrize("staged", [False, True])
def test_page_of_a_removed_class_is_deleted_and_committed(repo: Path, staged: bool) -> None:
    output = _generate(repo)

    assert not (repo / STALE).exists()
    assert f"Deleted 1 page(s) of findings that no longer exist: {STALE}" in output
    raw = json.loads((repo / TM / "raw-findings.json").read_text(encoding="utf-8"))
    pages = {f["query_id"].replace(".", "-") + ".md" for f in raw["findings"]}
    assert pages and {p.name for p in (repo / TM / "findings").iterdir()} == pages
    assert {f.path: f.after_digest for f in _run(repo).files}[STALE] is None

    if staged:
        _git(repo, "add", "-A")
    committed = commit_remediation_changes(local_path=str(repo), run_id=_run(repo).run_id)

    assert "Changes committed successfully" in committed
    assert f"D\t{STALE}" in _git(repo, "show", "--name-status", "--format=", "HEAD").splitlines()
    assert _git(repo, "status", "--porcelain") == ""


def test_page_with_uncommitted_edits_is_kept_and_reported(repo: Path) -> None:
    (repo / STALE).write_text("# Under review\n", encoding="utf-8")

    output = _generate(repo)

    assert (repo / STALE).read_text(encoding="utf-8") == "# Under review\n"
    assert f"Kept: {STALE} (its finding class is gone, but it has uncommitted changes)" in output
    assert STALE not in {f.path for f in _run(repo).files}


def test_hand_written_page_is_kept_and_reported(repo: Path) -> None:
    notes = repo / TM / "findings" / "notes.md"
    notes.write_text("# Notes\n", encoding="utf-8")
    _commit(repo)

    output = _generate(repo)

    assert notes.read_text(encoding="utf-8") == "# Notes\n"
    assert f"Kept: {TM}/findings/notes.md (not a page darnit generated)" in output


@pytest.mark.parametrize("raw", [None, "not json", "[]", '{"findings": [{"query_id": "../../../README"}, {}]}'])
def test_nothing_is_deleted_without_a_usable_committed_raw_findings(repo: Path, raw: str | None) -> None:
    target = repo / TM / "raw-findings.json"
    if raw is None:
        target.unlink()
    else:
        target.write_text(raw, encoding="utf-8")
    _commit(repo)

    output = _generate(repo)

    assert (repo / STALE).is_file()
    assert "Deleted" not in output


def test_query_id_that_is_a_path_deletes_nothing_outside_findings(repo: Path) -> None:
    (repo / TM / "raw-findings.json").write_text(
        json.dumps({"findings": [{"query_id": "../SUMMARY"}, {"query_id": "/etc/x"}]}), encoding="utf-8"
    )
    _commit(repo)

    assert "Deleted" not in _generate(repo)
    assert (repo / SUMMARY).is_file()


def test_first_run_deletes_nothing(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text(SHELL, encoding="utf-8")
    page = tmp_path / STALE
    page.parent.mkdir(parents=True)
    page.write_text("# Mine\n", encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _commit(tmp_path)

    _generate(tmp_path)

    assert page.read_text(encoding="utf-8") == "# Mine\n"


def test_preview_lists_the_deletion_and_the_apply_makes_it(repo: Path) -> None:
    preview = RemediationExecutor(local_path=str(repo)).execute("OSPS-SA-03.02", _remediation(), dry_run=True)

    [item] = preview.plan
    assert [c.path for c in item.file_changes if c.action == "delete"] == [STALE]
    assert (repo / STALE).is_file()
    lines = _remediation_lines([{"control_id": "C", "plan": [item.model_dump(mode="json")]}], applied=False)
    assert f"    delete {STALE}" in lines
    described = "\n".join(describe_plan_item(item, [], repo))
    assert f"  delete {STALE} (" in described
    assert "    - # " in described

    result = RemediationExecutor(local_path=str(repo)).execute("OSPS-SA-03.02", _remediation(), dry_run=False)

    assert result.success, result.message
    assert [c.path for c in result.file_changes if c.action == "delete"] == [STALE]
    assert not (repo / STALE).exists()


def test_without_overwrite_no_page_is_deleted(repo: Path) -> None:
    (repo / SUMMARY).unlink()
    _commit(repo)
    config = RemediationConfig(handlers=[HandlerInvocation(handler="generate_threat_model", path=SUMMARY)])

    RemediationExecutor(local_path=str(repo)).execute("OSPS-SA-03.02", config, dry_run=False)

    assert (repo / STALE).is_file()


class TestExecutorDeletion:
    def test_page_changed_between_plan_and_apply_is_not_deleted(self, repo: Path) -> None:
        change = _delete(repo)
        (repo / STALE).write_text("# Reviewed\n", encoding="utf-8")
        _commit(repo)

        with pytest.raises(WriteRefused, match="changed since it was planned"):
            RemediationExecutor(local_path=str(repo)).delete_file(change)

        assert (repo / STALE).read_text(encoding="utf-8") == "# Reviewed\n"

    def test_file_git_does_not_hold_is_not_deleted(self, repo: Path) -> None:
        (repo / ".gitignore").write_text("*.log\n", encoding="utf-8")
        _commit(repo)
        (repo / "a.log").write_text("x", encoding="utf-8")

        with pytest.raises(WriteRefused, match="not tracked by git"):
            RemediationExecutor(local_path=str(repo)).delete_file(_delete(repo, "a.log"))

        assert (repo / "a.log").is_file()

    def test_symbolic_link_is_not_followed(self, repo: Path) -> None:
        try:
            (repo / "link.md").symlink_to("app.py")
        except OSError:
            pytest.skip("symbolic links are not available")
        _commit(repo)

        with pytest.raises(WriteRefused, match="symbolic link"):
            RemediationExecutor(local_path=str(repo)).delete_file(_delete(repo, "link.md"))

        assert (repo / "app.py").is_file()

    def test_only_a_deletion_is_accepted(self, repo: Path) -> None:
        with pytest.raises(WriteRefused, match="not planned as a deletion"):
            RemediationExecutor(local_path=str(repo)).delete_file(FileChange(path="a", action="create", content="x"))

    def test_recreated_file_is_a_commit_conflict(self, repo: Path) -> None:
        _generate(repo)
        (repo / STALE).write_text("# Back\n", encoding="utf-8")

        output = commit_remediation_changes(local_path=str(repo), run_id=_run(repo).run_id)

        assert f"{STALE} (recreated since remediation deleted it)" in output
        assert "Nothing was committed" in output
