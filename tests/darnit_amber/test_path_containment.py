"""Path containment tests for darnit-amber (output_path, observe, repro_run_verified_handler)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from darnit_amber import handlers as amber_handlers
from darnit_amber import run as amber_run
from darnit_amber.utils import RunError, output_path, sha256

from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus


def _link_dir(link: Path, target: Path) -> None:
    """Create a directory symlink, falling back to an NTFS junction on unprivileged Windows."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            raise


def _link_file_or_patch_resolve(monkeypatch: pytest.MonkeyPatch, link: Path, target: Path) -> None:
    """Create a file symlink, falling back to simulating a resolved symlink escape on unprivileged Windows."""
    try:
        link.symlink_to(target)
    except OSError:
        if sys.platform != "win32":
            raise
        link.write_bytes(target.read_bytes())
        orig_resolve = Path.resolve

        def fake_resolve(self: Path, strict: bool = False) -> Path:
            if self == link:
                return orig_resolve(target, strict=strict)
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", fake_resolve)


class TestOutputPathContainment:
    """output_path() must keep all output paths inside <run_dir>/outputs/."""

    def test_valid_relative_path(self, tmp_path: Path) -> None:
        run_dir = tmp_path / "run"
        result = output_path(run_dir, "results/out.txt")
        assert result == run_dir / "outputs" / "results" / "out.txt"

    @pytest.mark.parametrize(
        "bad_path",
        [
            "",
            ".",
            "./",
            "results/\x00out.txt",
            "/etc/passwd",
            "../outside.txt",
            "results/../../outside.txt",
            r"C:\Windows\System32\evil",
            "C:/Windows/System32/evil",
            "D:evil",
            r"\evil",
            r"results\out.txt",
        ],
    )
    def test_rejects_invalid_or_escaping_paths(self, tmp_path: Path, bad_path: str) -> None:
        run_dir = tmp_path / "run"
        with pytest.raises(RunError):
            output_path(run_dir, bad_path)

    def test_rejects_symlink_file_escaping_outputs(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        outside = tmp_path / "outside.txt"
        outside.write_text("secret", encoding="utf-8")
        run_dir = tmp_path / "run"
        outputs_dir = run_dir / "outputs"
        outputs_dir.mkdir(parents=True)
        _link_file_or_patch_resolve(monkeypatch, outputs_dir / "leak.txt", outside)

        with pytest.raises(RunError):
            output_path(run_dir, "leak.txt")

    def test_rejects_symlink_dir_escaping_outputs(self, tmp_path: Path) -> None:
        outside_dir = tmp_path / "outside_dir"
        outside_dir.mkdir()
        (outside_dir / "leak.txt").write_text("secret", encoding="utf-8")
        run_dir = tmp_path / "run"
        outputs_dir = run_dir / "outputs"
        outputs_dir.mkdir(parents=True)
        _link_dir(outputs_dir / "sub", outside_dir)

        with pytest.raises(RunError):
            output_path(run_dir, "sub/leak.txt")

    def test_rejects_symlinked_outputs_root(self, tmp_path: Path) -> None:
        outside_dir = tmp_path / "outside_dir"
        outside_dir.mkdir()
        (outside_dir / "leak.txt").write_text("secret", encoding="utf-8")
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        _link_dir(run_dir / "outputs", outside_dir)

        with pytest.raises(RunError):
            output_path(run_dir, "leak.txt")


class TestObservePathContainment:
    """observe() must reject Witness product paths that escape checkout."""

    def _run_observe_with_products(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        checkout: Path,
        products: dict[str, dict[str, dict[str, str]]],
        results: list[str],
    ) -> dict:
        key = tmp_path / "key.pem"
        key.write_text("dummy", encoding="utf-8")
        checkout.mkdir(parents=True, exist_ok=True)

        monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/witness")
        monkeypatch.setattr(amber_run, "_clone", lambda source, commit, dest: "local")
        monkeypatch.setattr(
            amber_run,
            "call",
            lambda cmd, **kw: SimpleNamespace(stdout="a" * 40 + "\n", stderr="", returncode=0),
        )

        def fake_show_output(argv: list[str], cwd: Path) -> tuple[int, str]:
            out_idx = argv.index("-o") + 1
            Path(argv[out_idx]).write_text(json.dumps({"payload": ""}), encoding="utf-8")
            return 0, "AMBER_EXIT_CODE=0\n"

        monkeypatch.setattr(amber_run, "_show_output", fake_show_output)
        monkeypatch.setattr(
            amber_run,
            "witness_attestations",
            lambda env: {
                "command-run": {"stdout": "AMBER_EXIT_CODE=0\n"},
                "product": products,
            },
        )
        return amber_run.observe(
            str(checkout),
            "echo ok",
            key,
            checkout,
            results=results,
            tsa=None,
            trace=False,
        )

    def test_accepts_contained_product(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        checkout = tmp_path / "checkout"
        (checkout / "results").mkdir(parents=True)
        data = b"answer=42\n"
        (checkout / "results" / "out.txt").write_bytes(data)

        observed = self._run_observe_with_products(
            monkeypatch,
            tmp_path,
            checkout,
            {"results/out.txt": {"digest": {"sha256": sha256(data)}}},
            results=["results/"],
        )
        assert observed["output_files"] == {"results/out.txt": data}

    @pytest.mark.parametrize(
        "bad_path",
        [
            "../outside.txt",
            "/etc/passwd",
            r"C:\Windows\System32\evil",
            "D:evil",
            r"results\out.txt",
        ],
    )
    def test_rejects_escaping_product_paths(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_path: str
    ) -> None:
        checkout = tmp_path / "checkout"
        outside = tmp_path / "outside.txt"
        data = b"secret\n"
        outside.write_bytes(data)

        with pytest.raises(RunError):
            self._run_observe_with_products(
                monkeypatch,
                tmp_path,
                checkout,
                {bad_path: {"digest": {"sha256": sha256(data)}}},
                results=[bad_path],
            )

    def test_rejects_symlink_product_escaping_checkout(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        checkout = tmp_path / "checkout"
        (checkout / "results").mkdir(parents=True)
        outside = tmp_path / "outside.txt"
        data = b"secret\n"
        outside.write_bytes(data)
        _link_file_or_patch_resolve(monkeypatch, checkout / "results" / "leak.txt", outside)

        with pytest.raises(RunError):
            self._run_observe_with_products(
                monkeypatch,
                tmp_path,
                checkout,
                {"results/leak.txt": {"digest": {"sha256": sha256(data)}}},
                results=["results/"],
            )


class TestReproRunVerifiedContainment:
    """repro_run_verified_handler() must keep configured bundle paths inside ctx.local_path."""

    @pytest.mark.parametrize(
        "bad_bundle",
        [
            "../outside-bundle",
            "/tmp/outside-bundle",
            r"C:\outside-bundle",
            "D:outside-bundle",
            "",
            "bad\x00bundle",
        ],
    )
    def test_rejects_escaping_bundle_config(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_bundle: str
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        called = False

        def fail_if_called(bundle: Path, commit: str) -> dict:
            nonlocal called
            called = True
            return {}

        monkeypatch.setattr(amber_handlers, "head_commit", lambda root: "a" * 40)
        monkeypatch.setattr(amber_handlers, "verify_commit_runs", fail_if_called)

        result = amber_handlers.repro_run_verified_handler(
            {"bundle": bad_bundle},
            HandlerContext(local_path=str(repo)),
        )
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert not called

    def test_rejects_symlinked_bundle_escaping_repo(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        outside_bundle = tmp_path / "outside-bundle"
        outside_bundle.mkdir()
        repo = tmp_path / "repo"
        repo.mkdir()
        _link_dir(repo / ".amber", outside_bundle)

        called = False

        def fail_if_called(bundle: Path, commit: str) -> dict:
            nonlocal called
            called = True
            return {}

        monkeypatch.setattr(amber_handlers, "head_commit", lambda root: "a" * 40)
        monkeypatch.setattr(amber_handlers, "verify_commit_runs", fail_if_called)

        result = amber_handlers.repro_run_verified_handler(
            {},
            HandlerContext(local_path=str(repo)),
        )
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert not called
