"""#1111: GitHub App discovery addresses only a checkout that is on GitHub.

``scan_repository`` hands the checkout's owner to ``_scan_github_apps``, which
asks ``gh api /orgs/<owner>/installations``. A checkout on another host must not
put its owner name into that request.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from darnit_baseline.remediation.scanner import _scan_github_apps, scan_repository
from tests.conftest_helpers import stand_in_tool

INSTALLATIONS = '{"installations": [{"app_slug": "acme-bot"}]}'


def _checkout(tmp_path: Path, remote: str | None) -> Path:
    repo = tmp_path / "checkout"
    repo.mkdir()
    (repo / "README.md").write_text("# x\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    if remote is not None:
        subprocess.run(["git", "remote", "add", "origin", remote], cwd=repo, check=True)
    return repo


def _scan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, remote: str | None) -> tuple[list[dict], list[str]]:
    """Scan over a stand-in ``gh`` that records its arguments; return apps and ``gh`` calls."""
    calls = tmp_path / "gh-calls"
    (tmp_path / "bin").mkdir()
    stand_in_tool(
        monkeypatch,
        tmp_path / "bin",
        "gh",
        stdout=INSTALLATIONS,
        script=f'printf "%s\\n" "$@" >> \'{calls}\'',
    )
    ctx = scan_repository(str(_checkout(tmp_path, remote)))
    recorded = calls.read_text().splitlines() if calls.exists() else []
    return ctx.github_apps, recorded


@pytest.mark.parametrize(
    "remote",
    ["https://gitlab.com/company/app.git", "ssh://git@code.example.org/team/app.git", "https://github.com.evil.example/company/app.git"],
)
def test_a_checkout_outside_github_makes_no_github_app_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, remote: str
) -> None:
    apps, calls = _scan(monkeypatch, tmp_path, remote)

    assert apps == []
    assert calls == []


@pytest.mark.parametrize(
    "remote",
    ["https://github.com/company/app.git", "git@github.com:company/app.git"],
)
def test_a_github_checkout_asks_for_its_owner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, remote: str) -> None:
    apps, calls = _scan(monkeypatch, tmp_path, remote)

    assert apps == [{"slug": "acme-bot", "name": "Acme Bot", "capabilities": []}]
    # Other scans may call ``gh repo view``; only this module's request is asserted.
    api = calls[calls.index("api") :]
    assert api == ["api", "/orgs/company/installations", "--paginate"]


@pytest.mark.parametrize(
    ("remote", "expected"),
    [
        ("https://gitlab.com/company/app.git", []),
        ("https://github.com/company/app.git", [{"slug": "acme-bot", "name": "Acme Bot", "capabilities": []}]),
    ],
)
def test_an_owner_name_alone_is_not_a_github_target(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, remote: str, expected: list[dict]
) -> None:
    """A caller-supplied owner is only addressed when the checkout itself is on GitHub."""
    calls = tmp_path / "gh-calls"
    (tmp_path / "bin").mkdir()
    stand_in_tool(monkeypatch, tmp_path / "bin", "gh", stdout=INSTALLATIONS, script=f'printf "%s\\n" "$@" >> \'{calls}\'')

    apps = _scan_github_apps(str(_checkout(tmp_path, remote)), owner="company", repo="app")

    assert apps == expected
    assert calls.exists() == bool(expected)
