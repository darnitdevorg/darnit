"""``atomic_write_bytes`` and the writers that use it (#1291)."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from darnit.config import loader
from darnit.core.atomic_write import atomic_write_bytes
from darnit.stores.defaults.attestation import FilesystemAttestationStore
from darnit.stores.defaults.cache import FilesystemAuditCacheStore
from darnit.stores.defaults.report import FilesystemReportStore
from darnit.stores.errors import StoreOperationError

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.unit
def test_writes_and_replaces_without_leaving_a_temporary_file(tmp_path: Path) -> None:
    target = tmp_path / "f"
    atomic_write_bytes(target, b"one\n")
    atomic_write_bytes(str(target), b"two\n")

    assert target.read_bytes() == b"two\n"
    assert os.listdir(tmp_path) == ["f"]


@pytest.mark.unit
@pytest.mark.parametrize("error", [OSError("disk"), KeyboardInterrupt()])
def test_a_failed_write_keeps_the_old_file_and_removes_the_temporary_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    target = tmp_path / "f"
    target.write_bytes(b"old")

    def fail(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(type(error)):
        atomic_write_bytes(target, b"new")

    assert target.read_bytes() == b"old"
    assert os.listdir(tmp_path) == ["f"]


@pytest.mark.unit
def test_parent_directories_are_created_only_with_dir_mode(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "f"
    with pytest.raises(FileNotFoundError):
        atomic_write_bytes(target, b"x")

    atomic_write_bytes(target, b"x", dir_mode=0o700)
    assert target.read_bytes() == b"x"


@pytest.mark.unit
@pytest.mark.skipif(
    not (os.open in os.supports_dir_fd and os.replace in os.supports_dir_fd and getattr(os, "O_DIRECTORY", 0)),
    reason="directory-relative file operations are unavailable",
)
def test_writes_through_an_open_directory_descriptor(tmp_path: Path) -> None:
    target = tmp_path / "f"
    dir_fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    old_umask = os.umask(0o027)
    try:
        atomic_write_bytes("f", b"one", dir_fd=dir_fd)
        atomic_write_bytes("f", b"two", dir_fd=dir_fd)
    finally:
        os.umask(old_umask)
        os.close(dir_fd)

    assert target.read_bytes() == b"two"
    assert _mode(target) == 0o640
    assert os.listdir(tmp_path) == ["f"]


@pytest.mark.unit
@posix_only
def test_permission_bits(tmp_path: Path) -> None:
    script, new, secret = tmp_path / "run.sh", tmp_path / "new", tmp_path / "d" / "secret"
    script.write_bytes(b"old")
    script.chmod(0o755)
    old_umask = os.umask(0o027)
    try:
        atomic_write_bytes(script, b"x")
        atomic_write_bytes(new, b"x")
        atomic_write_bytes(secret, b"x", mode=0o600, dir_mode=0o700)
    finally:
        os.umask(old_umask)

    assert (_mode(script), _mode(new), _mode(secret), _mode(secret.parent)) == (0o755, 0o640, 0o600, 0o700)


@pytest.mark.unit
def test_interrupted_stores_and_project_file_keep_the_previous_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attestations = FilesystemAttestationStore(tmp_path)
    reports = FilesystemReportStore(tmp_path)
    cache = FilesystemAuditCacheStore(tmp_path)
    project = tmp_path / "project.yaml"
    attestations.write("a", b"old", "application/json")
    reports.write_markdown("r", "old")
    cache.write("c", {"v": "old"})
    loader._write_yaml_file(str(project), {"name": "old"}, ["header"])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert before["project.yaml"] == b"# header\n\nname: old\n"

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(StoreOperationError):
        attestations.write("a", b"new", "application/json")
    with pytest.raises(StoreOperationError):
        reports.write_markdown("r", "new")
    cache.write("c", {"v": "new"})  # best effort: logged, not raised
    with pytest.raises(OSError, match="disk"):
        loader._write_yaml_file(str(project), {"name": "new"}, ["header"])

    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.unit
def test_a_symlinked_project_file_is_written_at_its_target(tmp_path: Path) -> None:
    target, link = tmp_path / "shared.yaml", tmp_path / "project.yaml"
    target.write_bytes(b"name: old\n")
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symbolic links are not available")

    loader._write_yaml_file(str(link), {"name": "new"}, ["header"])

    assert link.is_symlink()
    assert target.read_bytes() == b"# header\n\nname: new\n"
