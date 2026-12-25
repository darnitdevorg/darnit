"""Tests for darnit_baseline.threat_model.file_discovery.

Covers baseline exclusions, .gitignore directory matching, user-supplied
extra excludes, shallow-mode activation, and FileScanStats accounting.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from darnit_baseline.threat_model.discovery_models import FileScanStats
from darnit_baseline.threat_model.file_discovery import (
    BASELINE_EXCLUDED_DIRS,
    MAX_FILE_BYTES,
    ScannedFile,
    _parse_gitignore_dirs,
    walk_repo,
)


def _write(path: Path, content: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def test_baseline_exclusions_present() -> None:
    """A handful of canonical vendor dirs must be in the baseline list."""
    for name in (
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "vendor",
        "dist",
        "build",
        ".git",
    ):
        assert name in BASELINE_EXCLUDED_DIRS


def test_baseline_exclusions_are_honored(tmp_path: Path) -> None:
    """Files inside excluded directories must not appear in the scan result."""
    _write(tmp_path / "src/app.py", "def foo(): pass\n")
    _write(tmp_path / "node_modules/pkg/index.js", "module.exports = {};\n")
    _write(tmp_path / ".venv/lib/python/site.py", "# vendor\n")
    _write(tmp_path / "__pycache__/cached.pyc", "")

    files, stats = walk_repo(tmp_path)
    relpaths = {f.relpath for f in files}

    assert "src/app.py" in relpaths
    assert not any("node_modules" in p for p in relpaths)
    assert not any(".venv" in p for p in relpaths)
    assert not any("__pycache__" in p for p in relpaths)
    assert stats.in_scope_files == 1
    # Three top-level directories were pruned: node_modules, .venv, __pycache__
    assert stats.excluded_dir_count == 3


def test_gitignore_dirs_excluded(tmp_path: Path) -> None:
    """Directory names listed in .gitignore must also be excluded."""
    _write(tmp_path / ".gitignore", "my_build/\ncustom_cache\n")
    _write(tmp_path / "src/a.py", "x = 1\n")
    _write(tmp_path / "my_build/generated.py", "x = 2\n")
    _write(tmp_path / "custom_cache/blob.py", "x = 3\n")

    files, stats = walk_repo(tmp_path)
    relpaths = {f.relpath for f in files}

    assert "src/a.py" in relpaths
    assert not any("my_build" in p for p in relpaths)
    assert not any("custom_cache" in p for p in relpaths)
    assert stats.in_scope_files == 1


def test_anchored_gitignore_entry_excludes_only_the_root_directory(tmp_path: Path) -> None:
    """A leading slash anchors the entry to the root, as in git.

    Go projects often ignore their built binary this way, such as ``/gh`` in cli/cli,
    while ``cmd/gh/`` holds the source of that binary and must still be scanned.
    """
    _write(tmp_path / ".gitignore", "/gh\n/out/\n")
    _write(tmp_path / "gh/generated.py", "x = 1\n")
    _write(tmp_path / "cmd/gh/main.go", "package main\n")
    _write(tmp_path / "internal/gh/client.py", "x = 2\n")

    files, stats = walk_repo(tmp_path)
    relpaths = {f.relpath for f in files}

    assert relpaths == {"cmd/gh/main.go", "internal/gh/client.py"}
    assert stats.excluded_dir_count == 1
    assert _parse_gitignore_dirs(tmp_path / ".gitignore") == {"/gh", "/out"}


def test_gitignore_wildcards_ignored_in_v1(tmp_path: Path) -> None:
    """V1 only honors bare directory names; wildcards are not parsed."""
    _write(tmp_path / ".gitignore", "*.pyc\n!keep/\nsub/*/tmp\n")
    dirs = _parse_gitignore_dirs(tmp_path / ".gitignore")
    # All three entries have characters v1 does not parse
    assert dirs == set()


def test_gitignore_missing_returns_empty_set(tmp_path: Path) -> None:
    dirs = _parse_gitignore_dirs(tmp_path / "does-not-exist")
    assert dirs == set()


def test_extra_excludes_are_additive(tmp_path: Path) -> None:
    """User-supplied extra_excludes supplement — they do not replace — the baseline."""
    _write(tmp_path / "src/app.py", "pass\n")
    _write(tmp_path / "node_modules/pkg/x.js", "pass\n")  # baseline still excluded
    _write(tmp_path / "custom_vendor/x.py", "pass\n")  # user exclusion

    files, _ = walk_repo(tmp_path, extra_excludes=["custom_vendor"])
    relpaths = {f.relpath for f in files}

    assert "src/app.py" in relpaths
    assert not any("node_modules" in p for p in relpaths)
    assert not any("custom_vendor" in p for p in relpaths)


def test_language_detection_populates_by_language(tmp_path: Path) -> None:
    _write(tmp_path / "a.py", "pass\n")
    _write(tmp_path / "b.js", "var x = 1;\n")
    _write(tmp_path / "c.ts", "const x: number = 1;\n")
    _write(tmp_path / "d.go", "package main\n")
    _write(tmp_path / "e.yaml", "name: x\n")
    _write(tmp_path / "f.tsx", "const C = () => <div/>;\n")
    _write(tmp_path / "README.md", "# readme\n")  # unsupported, skipped

    files, stats = walk_repo(tmp_path)

    assert stats.by_language["python"] == 1
    assert stats.by_language["javascript"] == 1
    assert stats.by_language["typescript"] == 1
    assert stats.by_language["go"] == 1
    assert stats.by_language["yaml"] == 1
    assert stats.by_language["tsx"] == 1
    assert stats.in_scope_files == 6
    assert stats.total_files_seen == 7  # includes README.md
    assert stats.unsupported_file_count == 1
    assert stats.excluded_dir_count == 0  # nothing to prune in this fixture


def test_shallow_mode_flag_tracks_in_scope_count(tmp_path: Path) -> None:
    for i in range(3):
        _write(tmp_path / f"a{i}.py", "pass\n")

    _, stats = walk_repo(tmp_path, shallow_threshold=2)
    assert stats.shallow_mode is True
    assert stats.in_scope_files == 3

    _, stats2 = walk_repo(tmp_path, shallow_threshold=10)
    assert stats2.shallow_mode is False


def test_walk_repo_rejects_non_directory(tmp_path: Path) -> None:
    target = tmp_path / "not_a_dir.py"
    target.write_text("x = 1\n")
    with pytest.raises(ValueError, match="not a directory"):
        walk_repo(target)


def test_excluded_dir_count_tracks_gitignore_prunes(tmp_path: Path) -> None:
    """Pruned directories from .gitignore should increment excluded_dir_count."""
    _write(tmp_path / ".gitignore", "custom_cache\nanother\n")
    _write(tmp_path / "src/a.py", "pass\n")
    _write(tmp_path / "custom_cache/x.py", "pass\n")
    _write(tmp_path / "another/y.py", "pass\n")

    files, stats = walk_repo(tmp_path)
    assert stats.in_scope_files == 1
    # Two .gitignore dirs pruned at the top level
    assert stats.excluded_dir_count == 2


def test_file_scan_stats_invariant(tmp_path: Path) -> None:
    """FileScanStats enforces total == unsupported + in_scope + oversized."""
    _write(tmp_path / "a.py", "pass\n")
    _write(tmp_path / "README.md", "# readme\n")
    _, stats = walk_repo(tmp_path)
    assert stats.total_files_seen == stats.unsupported_file_count + stats.in_scope_files


def test_relpath_is_repo_relative(tmp_path: Path) -> None:
    _write(tmp_path / "deep/nested/file.py", "pass\n")
    files, _ = walk_repo(tmp_path)
    assert len(files) == 1
    assert files[0].relpath == "deep/nested/file.py"
    assert files[0].path.is_absolute()
    assert files[0].language == "python"
    assert isinstance(files[0], ScannedFile)


def test_overlay_counts_newly_created_excluded_dirs_without_double_counting(tmp_path: Path) -> None:
    """Preview overlay introducing an extra-excluded dir matches post-apply scan stats."""
    root = tmp_path / "root"
    overlay = tmp_path / "overlay"
    for base in (root, overlay):
        _write(base / "src/app.py", "pass\n")
        _write(base / "node_modules/pkg/index.js", "pass\n")
    _write(root / ".git/HEAD", "ref: refs/heads/main\n")
    _write(overlay / "docs/TESTING.md", "# testing\n")

    _, preview_stats = walk_repo(root, extra_excludes=("docs", "examples"), overlay_root=overlay)

    _write(root / "docs/TESTING.md", "# testing\n")
    _, apply_stats = walk_repo(root, extra_excludes=("docs", "examples"))

    assert preview_stats == apply_stats
    assert preview_stats.excluded_dir_count == 3  # .git, node_modules, docs


class TestFileSizeCap:
    """Files over the size limit are not parsed, and the skip is counted (#168)."""

    def test_oversized_file_is_skipped_and_counted(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        _write(tmp_path / "small.py", "pass\n")
        _write(tmp_path / "bundle.js", "x" * 101)
        _write(tmp_path / "README.md", "y" * 500)
        files, stats = walk_repo(tmp_path, max_file_bytes=100)
        assert [f.relpath for f in files] == ["small.py"]
        assert stats.oversized_file_count == 1
        assert stats.unsupported_file_count == 1
        assert stats.max_file_bytes == 100
        assert stats.by_language == {"python": 1}
        assert stats.total_files_seen == 3
        assert "not parsing bundle.js: 101 bytes is over the 100-byte limit" in caplog.text

    def test_file_at_the_limit_is_parsed(self, tmp_path: Path) -> None:
        _write(tmp_path / "edge.py", "x" * 100)
        files, stats = walk_repo(tmp_path, max_file_bytes=100)
        assert [f.relpath for f in files] == ["edge.py"]
        assert stats.oversized_file_count == 0

    def test_default_limit_is_one_megabyte(self, tmp_path: Path) -> None:
        _write(tmp_path / "a.py", "pass\n")
        _, stats = walk_repo(tmp_path)
        assert MAX_FILE_BYTES == 1_000_000
        assert stats.max_file_bytes == MAX_FILE_BYTES
        assert FileScanStats.__dataclass_fields__["max_file_bytes"].default == MAX_FILE_BYTES

    def test_invariant_counts_oversized_files(self) -> None:
        with pytest.raises(ValueError, match="oversized_file_count"):
            FileScanStats(
                total_files_seen=3,
                excluded_dir_count=0,
                unsupported_file_count=1,
                in_scope_files=1,
                by_language={},
                shallow_mode=False,
                shallow_threshold=500,
            )
