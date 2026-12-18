"""#1111: ``audit_openssf_baseline`` never addresses a repository it was not given.

The MCP tool resolves the audited repository from the caller's ``owner``/``repo``/``host``
and from the checkout's git remotes. A checkout on another host, or one with no remote,
must not lend its identity to GitHub API calls, and a named repository on another host
is not the checkout's, so the audit must not measure it either.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from darnit.core.utils import RecordedGhApi, set_gh_api_responder
from tests.conftest_helpers import stand_in_tool

# ``/user`` reads the signed-in auditor, not the audited repository.
REPOSITORY_ENDPOINTS = ("/repos/", "/orgs/")


def _checkout(tmp_path: Path, remote: str | None) -> Path:
    repo = tmp_path / "checkout"
    repo.mkdir()
    (repo / "README.md").write_text("# x\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    if remote is not None:
        subprocess.run(["git", "remote", "add", "origin", remote], cwd=repo, check=True)
    return repo


def _audit(checkout: Path, **kwargs: object) -> tuple[dict, list[str]]:
    """Run the MCP tool over a recording ``gh``; return its JSON and the calls it made."""
    from darnit_baseline.tools import audit_openssf_baseline

    recorder = RecordedGhApi()
    previous = set_gh_api_responder(recorder)
    try:
        report = audit_openssf_baseline(local_path=str(checkout), level=1, output_format="json", **kwargs)
    finally:
        set_gh_api_responder(previous)
    return json.loads(report), [f"{call.method} {call.endpoint}" for call in recorder.calls]


def _unaudited(report: dict) -> None:
    """The audit addresses no repository, and the checkout's GitHub remote is not put in its place."""
    assert (report["owner"], report["repo"]) == (None, None)
    assert report["trust"]["repository"] != "github.com/company/app"


def _repository_calls(calls: list[str]) -> list[str]:
    return [call for call in calls if any(endpoint in call for endpoint in REPOSITORY_ENDPOINTS)]


def test_gitlab_checkout_without_explicit_identity_makes_no_github_call(tmp_path: Path) -> None:
    report, calls = _audit(_checkout(tmp_path, "https://gitlab.com/company/app.git"))

    _unaudited(report)
    assert calls == []


def test_checkout_on_an_arbitrary_host_without_explicit_identity_makes_no_github_call(tmp_path: Path) -> None:
    report, calls = _audit(_checkout(tmp_path, "ssh://git@code.example.org/team/app.git"))

    assert (report["owner"], report["repo"]) == (None, None)
    assert _repository_calls(calls) == []


def test_explicit_github_pair_under_the_default_host_addresses_it(tmp_path: Path) -> None:
    report, calls = _audit(_checkout(tmp_path, None), owner="acme", repo="widget")

    assert (report["owner"], report["repo"]) == ("acme", "widget")
    assert report["trust"]["repository"] == "github.com/acme/widget"
    assert _repository_calls(calls)[0] == "GET /repos/acme/widget"


def test_explicit_github_host_forces_github_addressing(tmp_path: Path) -> None:
    report, calls = _audit(_checkout(tmp_path, None), owner="acme", repo="widget", host="github.com")

    assert (report["owner"], report["repo"]) == ("acme", "widget")
    assert _repository_calls(calls)[0] == "GET /repos/acme/widget"


def test_explicit_gitlab_host_never_becomes_a_github_target(tmp_path: Path) -> None:
    report, calls = _audit(
        _checkout(tmp_path, "https://github.com/company/app.git"), owner="acme", repo="widget", host="gitlab.com"
    )

    # The named repository is on GitLab; the checkout's GitHub remote is a
    # different repository and must not be addressed in its place.
    _unaudited(report)
    assert _repository_calls(calls) == []
    # ``/user`` reads the signed-in auditor, not a repository. It stays because
    # ``github_owner_type`` is undetected, so the user-owned MFA step is still
    # eligible; measured, not intended (a follow-up may gate it). No request
    # names the GitLab target or the checkout's GitHub remote.
    assert calls == ["GET /user"]


@pytest.mark.parametrize(
    "remote",
    ["https://github.com/company/app.git", "git@github.com:company/app.git"],
)
def test_github_checkout_detects_its_own_identity(tmp_path: Path, remote: str) -> None:
    report, calls = _audit(_checkout(tmp_path, remote))

    assert (report["owner"], report["repo"]) == ("company", "app")
    assert report["trust"]["repository"] == "github.com/company/app"
    assert _repository_calls(calls)[0] == "GET /repos/company/app"


def test_no_remote_checkout_names_no_repository(tmp_path: Path) -> None:
    report, calls = _audit(_checkout(tmp_path, None))

    # The directory name is not an owner/repo pair (#1111).
    assert (report["owner"], report["repo"]) == ("", "checkout")
    assert _repository_calls(calls) == []


def _audit_recording_processes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, checkout: Path, **kwargs: object
) -> tuple[dict, list[str], list[str]]:
    """Audit over a recording ``gh`` on PATH; return the JSON, wrapper calls, and process ``gh`` args.

    ``RecordedGhApi`` sees the wrapper's calls; the stand-in ``gh`` sees the
    direct ``subprocess.run`` calls it does not (#1111 process-level check).
    """
    from darnit.context.dot_project_org import clear_cache

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "gh-calls"
    stand_in_tool(monkeypatch, bin_dir, "gh", script=f"printf '%s\\n' \"$*\" >> '{log}'", stdout="{}")
    clear_cache()  # the org .project cache is module-level, keyed by owner
    report, calls = _audit(checkout, **kwargs)
    recorded = [line for line in log.read_text().splitlines() if line.strip()] if log.exists() else []
    return report, calls, recorded


def test_no_remote_checkout_never_turns_its_directory_into_a_github_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report, calls, recorded = _audit_recording_processes(monkeypatch, tmp_path, _checkout(tmp_path, None))

    assert (report["owner"], report["repo"]) == ("", "checkout")
    assert recorded == []
    assert calls == ["GET /user"]


def test_explicit_pair_without_a_remote_makes_the_documented_github_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report, calls, recorded = _audit_recording_processes(
        monkeypatch, tmp_path, _checkout(tmp_path, None), owner="acme", repo="widget"
    )

    assert (report["owner"], report["repo"]) == ("acme", "widget")
    # The exact repository endpoints, each naming the pair the caller gave;
    # their order and repetition are the step schedule's, not the contract.
    assert sorted(set(_repository_calls(calls))) == [
        "GET /orgs/acme",
        "GET /repos/acme/widget",
        "GET /repos/acme/widget/branches/main/protection",
        "GET /repos/acme/widget/license",
        "GET /repos/acme/widget/releases/latest",
    ]
    assert sorted(recorded) == [
        "api /repos/acme/.project --silent",
        "api /repos/acme/.project/contents/.project/project.yaml --jq .content",
        "api /repos/acme/.project/contents/project.yaml --jq .content",
        "auth status",
    ]
