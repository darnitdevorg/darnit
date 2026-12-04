"""Unit and PTY-backed tests for darnit.core.terminal."""

from __future__ import annotations

import builtins
import io
import os
from typing import Any

import pytest

from darnit.core.terminal import TtyStreams, open_tty_streams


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
