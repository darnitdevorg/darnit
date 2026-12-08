"""scripts/changelog.py: fragment checks against a base commit, and collection into CHANGELOG.md."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from scripts.changelog import ChangelogError, check, collect, main

HEAD = """# Changelog

Intro.

## [Unreleased]

### Added

- Old added.

### Fixed

- Old fixed one.
- Old fixed two,
  continued.

### Added

- Second added block.

## [0.1.1] - 2026-10-03

### Fixed

- Released.
"""


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    _write(tmp_path, {"CHANGELOG.md": HEAD, "changes/README.md": "How.\n", "packages/a/x.py": "x = 1\n"})
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path, _git(tmp_path, "rev-parse", "HEAD")


def _commit(root: Path, files: dict[str, str]) -> None:
    _write(root, files)
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "change")


def test_a_code_change_with_a_fragment_passes(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(root, {"packages/a/x.py": "x = 2\n", "changes/12.fixed.md": "Fixed x.\n"})
    assert check(root, base, fragment_optional=False) == []


def test_a_code_change_without_a_fragment_fails_unless_optional(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(root, {"packages/a/x.py": "x = 2\n"})
    [problem] = check(root, base, fragment_optional=False)
    assert "adds no changelog fragment" in problem
    assert "skip-changelog" in problem
    assert check(root, base, fragment_optional=True) == []


def test_a_change_outside_packages_needs_no_fragment(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(root, {"docs/x.md": "Docs.\n", "tests/test_x.py": "pass\n"})
    assert check(root, base, fragment_optional=False) == []


def test_editing_the_changelog_fails_even_with_a_fragment(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(
        root,
        {
            "CHANGELOG.md": HEAD.replace("- Old added.", "- New.\n- Old added."),
            "changes/12.added.md": "New.\n",
            "packages/a/x.py": "x = 2\n",
        },
    )
    [problem] = check(root, base, fragment_optional=True)
    assert problem.startswith("CHANGELOG.md is written at release")


def test_changes_made_on_the_base_since_the_branch_left_it_do_not_count(repo: tuple[Path, str]) -> None:
    root, base = repo
    _git(root, "checkout", "-q", "-b", "feature")
    _commit(root, {"packages/a/x.py": "x = 2\n", "changes/12.fixed.md": "Fixed x.\n"})
    _git(root, "checkout", "-q", base)
    _commit(root, {"CHANGELOG.md": HEAD + "\n## [0.1.0] - 2026-01-01\n", "packages/a/y.py": "y = 1\n"})
    main_now = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-q", "feature")
    assert check(root, main_now, fragment_optional=False) == []


def test_a_path_git_would_quote_still_counts_as_a_code_change(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(root, {"packages/a/caf\u00e9 x.py": "x = 1\n"})
    [problem] = check(root, base, fragment_optional=False)
    assert "adds no changelog fragment" in problem


def test_editing_the_readme_of_changes_is_not_a_fragment(repo: tuple[Path, str]) -> None:
    root, base = repo
    _commit(root, {"changes/README.md": "How, again.\n", "packages/a/x.py": "x = 2\n"})
    assert len(check(root, base, fragment_optional=False)) == 1


@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        ("12.fix.md", "x", "the name must be"),
        ("12.fixed.txt", "x", "the name must be"),
        ("12.fixed.1.md", "x", "the name must be"),
        (".fixed.md", "x", "the name must be"),
        ("12.fixed.md", " \n", "the file is empty"),
    ],
)
def test_a_bad_fragment_fails_without_a_base(tmp_path: Path, name: str, text: str, message: str) -> None:
    _write(tmp_path, {f"changes/{name}": text, "changes/README.md": "How.\n"})
    [problem] = check(tmp_path, None, fragment_optional=False)
    assert problem.startswith(f"changes/{name}: {message}")


def test_collect_writes_a_release_section_and_keeps_older_ones(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "CHANGELOG.md": HEAD,
            "changes/README.md": "How.\n",
            "changes/9.fixed.md": "- Fixed nine,\nover two lines.\n",
            "changes/40.fixed.md": "Fixed forty.\n",
            "changes/7.security.md": "Bumped a dependency.\n",
            "changes/docs-move.changed.md": "Moved the docs.\n",
        },
    )
    text, used = collect(tmp_path, "0.2.0", "2026-12-08")
    assert sorted(p.name for p in used) == ["40.fixed.md", "7.security.md", "9.fixed.md", "docs-move.changed.md"]
    assert (
        text
        == """# Changelog

Intro.

## [Unreleased]

## [0.2.0] - 2026-12-08

### Security

- Bumped a dependency.

### Added

- Old added.
- Second added block.

### Changed

- Moved the docs.

### Fixed

- Fixed forty.
- Fixed nine,
  over two lines.
- Old fixed one.
- Old fixed two,
  continued.

## [0.1.1] - 2026-10-03

### Fixed

- Released.
"""
    )


def test_collect_puts_a_second_entry_of_a_pull_request_next_to_its_first(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "CHANGELOG.md": HEAD,
            "changes/123-2.fixed.md": "Second of 123.\n",
            "changes/123.fixed.md": "First of 123.\n",
            "changes/40.fixed.md": "Forty.\n",
            "changes/124.fixed.md": "Newer.\n",
        },
    )
    text, _ = collect(tmp_path, "0.2.0", "2026-12-08")
    assert "### Fixed\n\n- Newer.\n- First of 123.\n- Second of 123.\n- Forty.\n- Old fixed one." in text


def test_main_collect_removes_the_fragments_and_keeps_the_readme(tmp_path: Path) -> None:
    _write(tmp_path, {"CHANGELOG.md": HEAD, "changes/README.md": "How.\n", "changes/5.added.md": "Five.\n"})
    assert main(["collect", "0.2.0", "--date", "2026-12-08"], root=tmp_path) == 0
    assert [p.name for p in (tmp_path / "changes").iterdir()] == ["README.md"]
    assert "### Added\n\n- Five.\n- Old added.\n" in (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8")


def test_main_collect_dry_run_changes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, {"CHANGELOG.md": HEAD, "changes/5.added.md": "Five.\n"})
    assert main(["collect", "0.2.0", "--dry-run"], root=tmp_path) == 0
    assert "- Five." in capsys.readouterr().out
    assert (tmp_path / "changes/5.added.md").exists()
    assert (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8") == HEAD


@pytest.mark.parametrize(
    ("changelog", "fragments", "message"),
    [
        (HEAD, {"changes/1.fix.md": "x"}, "the name must be"),
        (HEAD.replace("## [0.1.1]", "## [0.2.0]"), {}, "already has a section for 0.2.0"),
        (HEAD.replace("## [Unreleased]", "## Unreleased"), {}, "has no '## [Unreleased]' line"),
        ("# Changelog\n\n## [Unreleased]\n\n## [0.1.1] - 2026-10-03\n", {}, "nothing to release"),
    ],
)
def test_collect_refuses(tmp_path: Path, changelog: str, fragments: dict[str, str], message: str) -> None:
    _write(tmp_path, {"CHANGELOG.md": changelog, **fragments})
    with pytest.raises(ChangelogError, match=re.escape(message)):
        collect(tmp_path, "0.2.0", "2026-12-08")
