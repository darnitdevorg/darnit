"""The executor writes through a symbolic link that resolves inside the repository (#1286).

The link stays a link; the file it points to is checked, written, recorded in
the run manifest, and committed.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from darnit.config.framework_schema import HandlerInvocation, RemediationConfig
from darnit.remediation import manifest
from darnit.remediation.executor import RemediationExecutor, WriteRefused
from darnit.remediation.plan import FileChange, content_digest
from darnit.server.tools import git_operations

OWNER, REPO = "example-org", "example"
IDENTITY = f"github.com/{OWNER}/{REPO}"
ORIGINAL = "# Original\n"
UPDATED = "# Updated\n"
OVERWRITE_README = RemediationConfig(
    handlers=[HandlerInvocation(handler="file_create", path="README.md", content=UPDATED, overwrite=True)]
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def _init(path: Path) -> Path:
    for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "T"]):
        _git(path, *args)
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "--no-gpg-sign", "-m", "init")
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """``README.md`` is a committed link to ``docs/README.md``."""
    path = tmp_path / "repo"
    (path / "docs").mkdir(parents=True)
    (path / "docs" / "README.md").write_text(ORIGINAL, encoding="utf-8")
    (path / "README.md").symlink_to("docs/README.md")
    return _init(path)


def _executor(repo: Path, run_id: str | None = None) -> RemediationExecutor:
    return RemediationExecutor(local_path=str(repo), owner=OWNER, repo=REPO, run_id=run_id)


def _modify(path: str, current: str = ORIGINAL) -> FileChange:
    return FileChange(path=path, action="modify", content=UPDATED, before_digest=content_digest(current.encode()))


@pytest.mark.integration
class TestWriteThroughLink:
    def test_apply_keeps_the_link_and_updates_its_target(self, repo: Path) -> None:
        executor = _executor(repo)
        result = executor.execute("C-1", OVERWRITE_README, dry_run=False)

        assert (repo / "README.md").is_symlink()
        assert (repo / "docs" / "README.md").read_text(encoding="utf-8") == UPDATED
        assert [(c.path, c.action) for c in result.file_changes] == [("docs/README.md", "modify")]
        run = manifest.load_run(IDENTITY, executor.run_id, checkout=str(repo))
        assert run is not None
        assert [f.path for f in run.files] == ["docs/README.md"]
        assert _git(repo, "status", "--short") == " M docs/README.md\n"

    def test_preview_reports_the_target_path(self, repo: Path) -> None:
        result = _executor(repo).execute("C-1", OVERWRITE_README, dry_run=True)

        [item] = result.plan
        assert [(c.path, c.action) for c in item.file_changes] == [("docs/README.md", "modify")]
        assert (repo / "README.md").is_symlink()
        assert _git(repo, "status", "--short") == ""

    def test_uncommitted_changes_in_the_target_are_found_through_the_link(self, repo: Path) -> None:
        edited = "# Original\n\nlocal edit\n"
        (repo / "docs" / "README.md").write_text(edited, encoding="utf-8")
        executor = _executor(repo)

        assert executor._planned_write(_modify("README.md", edited)).reason == "user_changes_present"
        applied = executor._write(_modify("README.md", edited))

        assert (applied.path, applied.action, applied.reason) == ("docs/README.md", "none", "user_changes_present")
        assert (repo / "README.md").is_symlink()
        assert (repo / "docs" / "README.md").read_text(encoding="utf-8") == edited

    def test_commit_stages_the_target_with_no_type_change(self, repo: Path) -> None:
        run_id = manifest.new_run_id()
        result = _executor(repo, run_id).execute("C-1", OVERWRITE_README, dry_run=False)

        commit = git_operations.commit_remediation_changes_impl(
            local_path=str(repo), run_id=result.run_id, owner=OWNER, repo=REPO
        )

        assert commit.startswith("Changes committed successfully"), commit
        assert _git(repo, "diff-tree", "-r", "--no-commit-id", "--name-status", "HEAD") == "M\tdocs/README.md\n"
        assert _git(repo, "ls-tree", "HEAD", "README.md").startswith("120000 ")
        assert _git(repo, "status", "--short") == ""


@pytest.mark.integration
class TestRefusedLinks:
    @pytest.mark.parametrize("target", ["outside", ".git/config"])
    def test_link_leaving_the_written_tree_is_refused(self, tmp_path: Path, target: str) -> None:
        path = tmp_path / "repo"
        path.mkdir()
        outside = tmp_path / "outside.md"
        outside.write_text(ORIGINAL, encoding="utf-8")
        (path / "README.md").symlink_to(outside if target == "outside" else target)
        _init(path)
        current = (path / "README.md").read_text(encoding="utf-8")
        executor = _executor(path)

        with pytest.raises(WriteRefused):
            executor._planned_write(_modify("README.md", current))
        with pytest.raises(WriteRefused):
            executor._write(_modify("README.md", current))

        assert (path / "README.md").is_symlink()
        assert outside.read_text(encoding="utf-8") == ORIGINAL

    def test_dangling_link_is_refused_for_create(self, repo: Path) -> None:
        (repo / "SECURITY.md").symlink_to("docs/SECURITY.md")
        _git(repo, "add", "SECURITY.md")
        _git(repo, "commit", "-q", "--no-gpg-sign", "-m", "dangling")

        with pytest.raises(WriteRefused, match="SECURITY.md exists"):
            _executor(repo)._write(FileChange(path="SECURITY.md", action="create", content="# Security\n"))

        assert (repo / "SECURITY.md").is_symlink()
        assert not (repo / "docs" / "SECURITY.md").exists()


@pytest.mark.integration
def test_project_reference_writes_through_a_linked_project_file(tmp_path: Path) -> None:
    path = tmp_path / "repo"
    (path / ".project").mkdir(parents=True)
    (path / "shared").mkdir()
    (path / "shared" / "project.yaml").write_text("name: repo\n", encoding="utf-8")
    (path / ".project" / "project.yaml").symlink_to("../shared/project.yaml")
    _init(path)
    config = RemediationConfig(
        handlers=[
            HandlerInvocation(
                handler="file_create", path="SECURITY.md", content="# Security\n", project_reference="security.policy"
            )
        ]
    )

    result = _executor(path).execute("C-1", config, dry_run=False)

    assert [c.path for c in result.file_changes] == ["SECURITY.md", "shared/project.yaml"]
    assert (path / ".project" / "project.yaml").is_symlink()
    assert (path / "shared" / "project.yaml").read_text(encoding="utf-8") == (
        "name: repo\nsecurity:\n  policy:\n    path: SECURITY.md\n"
    )
