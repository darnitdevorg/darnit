# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = REPO_ROOT / "packaging" / "container" / "entrypoint.sh"
SCRIPT = ENTRYPOINT.read_text(encoding="utf-8")
CMDS=["audit","serve","list","plan","profiles","validate","init","run","harness","config","install"]


def test_entrypoints_commands() -> None:
    
    for cmd in CMDS:
        assert cmd in SCRIPT, f"entrypoint.sh does not contain {cmd}"
    assert "list-controls" not in SCRIPT
    assert "remediate" not in SCRIPT

