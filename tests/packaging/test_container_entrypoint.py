# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import argparse
from pathlib import Path

from darnit.cli import create_parser

REPO_ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = REPO_ROOT / "packaging" / "container" / "entrypoint.sh"
SCRIPT = ENTRYPOINT.read_text(encoding="utf-8")


def test_entrypoints_commands() -> None:
    parser = create_parser()
    flag = False
    cmds = set()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            cli_cmds = set(action.choices.keys())
            break
    for line in SCRIPT.splitlines():
        if flag:
            line = line.strip()
            line = line.split(")")[0]
            cmds = set(line.split("|"))
            break
        if line.strip() == 'case "$1" in':
            flag = True
            continue
    assert cli_cmds.issubset(cmds), "entrypoint.sh does not contain all CLI commands"
    assert "list-controls" not in cmds
    assert "remediate" not in cmds
