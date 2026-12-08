"""Processes started under ``darnit serve`` must not share the MCP input pipe."""

from __future__ import annotations

import subprocess
import sys

# Runs the real `serve` command with a stand-in server that starts a child, the
# way a tool call starts git, and then reads what the client sent.
SERVE = """
import subprocess, sys
import darnit.server
from darnit.cli import main

class Server:
    def run(self):
        child = subprocess.run(
            [sys.executable, "-c", "import sys; print(repr(sys.stdin.buffer.read()))"],
            capture_output=True, text=True, timeout=30,
        )
        print("child:", child.stdout.strip())
        print("server:", repr(sys.stdin.buffer.read()))

darnit.server.create_server = lambda *args, **kwargs: Server()
sys.exit(main(["serve", sys.argv[1]]))
"""


def test_child_process_cannot_read_the_mcp_input(tmp_path):
    config = tmp_path / "framework.toml"
    config.write_text("", encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-c", SERVE, str(config)],
        input=b"a message\n",
        capture_output=True,
        timeout=60,
    )

    assert result.stdout.decode().splitlines() == ["child: b''", "server: b'a message\\n'"], result.stderr
