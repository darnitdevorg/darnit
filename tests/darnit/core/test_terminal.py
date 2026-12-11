"""Unit and PTY-backed tests for darnit.core.terminal."""

from __future__ import annotations

import builtins
import io
import os
import sys
from typing import Any

import pytest

from darnit.core.terminal import (
    DEFAULT_TTY_PATH,
    WINDOWS_TTY_INPUT_PATH,
    WINDOWS_TTY_OUTPUT_PATH,
    TtyStreams,
    default_tty_label,
    default_tty_paths,
    open_tty_streams,
)


@pytest.mark.unit
class TestTtyStreams:
    def test_close_is_idempotent_and_closes_both_streams(self) -> None:
        in_stream = io.StringIO("y\n")
        out_stream = io.StringIO()
        streams = TtyStreams(input=in_stream, output=out_stream)

        streams.close()
        assert in_stream.closed
        assert out_stream.closed

        streams.close()  # second call is a no-op

    def test_close_attempts_both_streams_when_first_raises_oserror(self) -> None:
        class _FailingCloseStream(io.StringIO):
            def close(self) -> None:
                raise OSError("close failed")

        in_stream = _FailingCloseStream()
        out_stream = io.StringIO()
        streams = TtyStreams(input=in_stream, output=out_stream)

        streams.close()
        assert out_stream.closed

    def test_context_manager_closes_both_streams(self) -> None:
        in_stream = io.StringIO()
        out_stream = io.StringIO()
        with TtyStreams(input=in_stream, output=out_stream) as streams:
            assert streams.input is in_stream
            assert streams.output is out_stream

        assert in_stream.closed
        assert out_stream.closed

    def test_open_tty_streams_closes_input_when_output_fails(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        opened_in = io.StringIO()

        def _fake_open(path: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            if path == "/dev/tty" and mode == "r":
                return opened_in
            if path == "/dev/tty" and mode == "w":
                raise OSError("cannot open write stream")
            raise AssertionError(f"unexpected open({path!r}, {mode!r})")

        monkeypatch.setattr(builtins, "open", _fake_open)

        with pytest.raises(OSError, match="cannot open write stream"):
            open_tty_streams("/dev/tty")

        assert opened_in.closed

    def test_open_tty_streams_real_pty(self) -> None:
        pty = pytest.importorskip("pty")
        master_fd, slave_fd = pty.openpty()
        try:
            slave_path = os.ttyname(slave_fd)
            with open_tty_streams(slave_path) as streams:
                assert streams.input.readable()
                assert not streams.input.writable()
                assert not streams.input.seekable()
                assert streams.output.writable()
                assert not streams.output.readable()
                assert not streams.output.seekable()

                streams.output.write("Approve? [y/N] ")
                streams.output.flush()
                assert os.read(master_fd, 64) == b"Approve? [y/N] "

                os.write(master_fd, b"yes\n")
                assert streams.input.readline() == "yes\n"

            assert streams.input.closed
            assert streams.output.closed
        finally:
            os.close(slave_fd)
            os.close(master_fd)

    def test_default_tty_paths_and_label_for_posix_and_windows(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        assert default_tty_paths() == (DEFAULT_TTY_PATH, DEFAULT_TTY_PATH)
        assert default_tty_label() == "/dev/tty"

        monkeypatch.setattr(sys, "platform", "win32")
        assert default_tty_paths() == (WINDOWS_TTY_INPUT_PATH, WINDOWS_TTY_OUTPUT_PATH)
        assert default_tty_label() == "CONIN$/CONOUT$"

    def test_open_tty_streams_uses_windows_console_devices_by_default(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        opened: list[tuple[Any, str, dict[str, Any]]] = []
        in_stream = io.StringIO("y\n")
        out_stream = io.StringIO()

        def _fake_open(path: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            opened.append((path, mode, dict(kwargs)))
            if path == WINDOWS_TTY_INPUT_PATH and mode == "r":
                return in_stream
            if path == WINDOWS_TTY_OUTPUT_PATH and mode == "w":
                return out_stream
            raise AssertionError(f"unexpected open({path!r}, {mode!r})")

        monkeypatch.setattr(builtins, "open", _fake_open)

        with open_tty_streams() as streams:
            assert streams.input is in_stream
            assert streams.output is out_stream

        assert opened == [
            (WINDOWS_TTY_INPUT_PATH, "r", {"encoding": "utf-8"}),
            (WINDOWS_TTY_OUTPUT_PATH, "w", {"buffering": 1, "encoding": "utf-8"}),
        ]

    def test_open_tty_streams_closes_conin_when_conout_fails(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        opened_in = io.StringIO()

        def _fake_open(path: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            if path == WINDOWS_TTY_INPUT_PATH and mode == "r":
                return opened_in
            if path == WINDOWS_TTY_OUTPUT_PATH and mode == "w":
                raise OSError("cannot open console output")
            raise AssertionError(f"unexpected open({path!r}, {mode!r})")

        monkeypatch.setattr(builtins, "open", _fake_open)

        with pytest.raises(OSError, match="cannot open console output"):
            open_tty_streams()

        assert opened_in.closed

    def test_open_tty_streams_explicit_path_overrides_windows_defaults(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        opened: list[tuple[Any, str]] = []
        in_stream = io.StringIO()
        out_stream = io.StringIO()

        def _fake_open(path: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            opened.append((path, mode))
            return in_stream if mode == "r" else out_stream

        monkeypatch.setattr(builtins, "open", _fake_open)

        with open_tty_streams("/custom/tty"):
            pass

        assert opened == [("/custom/tty", "r"), ("/custom/tty", "w")]
