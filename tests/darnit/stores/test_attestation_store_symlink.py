"""Regression tests for symlink and non-regular target safety in FilesystemAttestationStore (#1342)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from darnit.stores.defaults.attestation import FilesystemAttestationStore
from darnit.stores.errors import StoreOperationError

CONTENT_TYPE = "application/vnd.in-toto+json"


def test_writes_and_overwrites_regular_file(tmp_path: Path) -> None:
    root = tmp_path / ".darnit" / "attestations"
    store = FilesystemAttestationStore(root)
    store.write("bundle-1", b"first", CONTENT_TYPE)
    target = root / "bundle-1.intoto.json"
    assert target.read_bytes() == b"first"

    store.write("bundle-1", b"second", CONTENT_TYPE)
    assert target.read_bytes() == b"second"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks require privileges on Windows")
def test_refuses_symlink_target_without_modifying_outside_file(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"original")

    root = tmp_path / ".darnit" / "attestations"
    root.mkdir(parents=True)
    link = root / "bundle-1.intoto.json"
    link.symlink_to(outside)

    store = FilesystemAttestationStore(root)
    with pytest.raises(StoreOperationError, match="symlink"):
        store.write("bundle-1", b"overwritten", CONTENT_TYPE)

    assert outside.read_bytes() == b"original"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks require privileges on Windows")
def test_refuses_symlinked_parent_directory(tmp_path: Path) -> None:
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".darnit").symlink_to(outside_dir)

    store = FilesystemAttestationStore(repo / ".darnit" / "attestations")
    with pytest.raises(StoreOperationError, match="symlink"):
        store.write("bundle-1", b"payload", CONTENT_TYPE)

    assert not (outside_dir / "attestations").exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_refuses_fifo_target_without_blocking(tmp_path: Path) -> None:
    root = tmp_path / "attestations"
    root.mkdir()
    os.mkfifo(root / "bundle-1.intoto.json")

    store = FilesystemAttestationStore(root)
    with pytest.raises(StoreOperationError, match="not a regular file"):
        store.write("bundle-1", b"payload", CONTENT_TYPE)
