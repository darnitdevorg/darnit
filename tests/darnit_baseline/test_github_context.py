"""Unit tests for :mod:`darnit_baseline.github_context`."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from darnit.core.utils import RecordedGhApi, set_gh_api_responder
from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus
from darnit_baseline.github_context import github_repository_owner_type

ENDPOINT = "/repos/octo/hello"


def _make_context(
    tmp_path: Path,
    *,
    owner: str = "octo",
    repo: str = "hello",
) -> HandlerContext:
    return HandlerContext(
        local_path=str(tmp_path),
        owner=owner,
        repo=repo,
        default_branch="main",
        control_id="",
    )


@pytest.fixture
def install_gh_responder() -> Iterator[Callable[..., RecordedGhApi]]:
    """Install a ``RecordedGhApi`` responder and restore the previous one afterwards."""
    previous = set_gh_api_responder(None)

    def _install(
        responses: dict[str, dict[str, Any]] | None = None,
        *,
        gh_missing: bool = False,
    ) -> RecordedGhApi:
        responder = RecordedGhApi(responses, gh_missing=gh_missing)
        set_gh_api_responder(responder)
        return responder

    yield _install
    set_gh_api_responder(previous)


@pytest.mark.unit
@pytest.mark.parametrize("owner_type", ["Organization", "User"])
def test_returns_pass_for_recognized_owner_type(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_gh_responder: Callable[..., RecordedGhApi],
    owner_type: str,
) -> None:
    monkeypatch.setattr("darnit_baseline.github_context.detect_platform", lambda _path: "github")
    responder = install_gh_responder({ENDPOINT: {"status": 200, "body": {"owner": {"type": owner_type}}}})

    result = github_repository_owner_type({}, _make_context(tmp_path))

    assert result.status is HandlerResultStatus.PASS
    assert result.evidence == {"value": owner_type}
    assert result.confidence == 1.0
    assert owner_type in result.message
    assert [(c.method, c.endpoint) for c in responder.calls] == [("GET", ENDPOINT)]


@pytest.mark.unit
def test_allows_unknown_platform_when_owner_and_repo_are_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_gh_responder: Callable[..., RecordedGhApi],
) -> None:
    monkeypatch.setattr("darnit_baseline.github_context.detect_platform", lambda _path: None)
    install_gh_responder({ENDPOINT: {"status": 200, "body": {"owner": {"type": "Organization"}}}})

    result = github_repository_owner_type({}, _make_context(tmp_path))

    assert result.status is HandlerResultStatus.PASS
    assert result.evidence == {"value": "Organization"}


@pytest.mark.unit
@pytest.mark.parametrize(("owner", "repo"), [("", "hello"), ("octo", ""), ("", "")])
def test_returns_error_when_owner_or_repo_missing(
    tmp_path: Path,
    install_gh_responder: Callable[..., RecordedGhApi],
    owner: str,
    repo: str,
) -> None:
    responder = install_gh_responder()

    result = github_repository_owner_type({}, _make_context(tmp_path, owner=owner, repo=repo))

    assert result.status is HandlerResultStatus.ERROR
    assert result.error_class == "unavailable"
    assert responder.calls == []


@pytest.mark.unit
@pytest.mark.parametrize("platform", ["gitlab", "bitbucket"])
def test_returns_error_for_non_github_platform(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_gh_responder: Callable[..., RecordedGhApi],
    platform: str,
) -> None:
    monkeypatch.setattr("darnit_baseline.github_context.detect_platform", lambda _path: platform)
    responder = install_gh_responder()

    result = github_repository_owner_type({}, _make_context(tmp_path))

    assert result.status is HandlerResultStatus.ERROR
    assert result.error_class == "unavailable"
    assert responder.calls == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("response", "gh_missing", "expected_error_class"),
    [
        ({"status": 401, "error": "HTTP 401: Bad credentials"}, False, "auth"),
        ({"status": 403, "error": "HTTP 403: API rate limit exceeded"}, False, "rate_limit"),
        ({"status": 429, "error": "HTTP 429: Too Many Requests"}, False, "rate_limit"),
        ({"status": 404, "error": "HTTP 404: Not Found"}, False, "unavailable"),
        ({"status": 500, "error": "HTTP 500: Internal Server Error"}, False, "unavailable"),
        (None, True, "missing_tool"),
    ],
)
def test_classifies_gh_api_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_gh_responder: Callable[..., RecordedGhApi],
    response: dict[str, Any] | None,
    gh_missing: bool,
    expected_error_class: str,
) -> None:
    monkeypatch.setattr("darnit_baseline.github_context.detect_platform", lambda _path: "github")
    responses = {ENDPOINT: response} if response is not None else {}
    install_gh_responder(responses, gh_missing=gh_missing)

    result = github_repository_owner_type({}, _make_context(tmp_path))

    assert result.status is HandlerResultStatus.ERROR
    assert result.error_class == expected_error_class
    assert ENDPOINT in result.message


@pytest.mark.unit
@pytest.mark.parametrize(
    "body",
    [
        None,
        ["unexpected"],
        {},
        {"owner": None},
        {"owner": "not-a-dict"},
        {"owner": {}},
        {"owner": {"type": "Bot"}},
    ],
)
def test_returns_error_when_response_has_no_recognized_owner_type(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_gh_responder: Callable[..., RecordedGhApi],
    body: Any,
) -> None:
    monkeypatch.setattr("darnit_baseline.github_context.detect_platform", lambda _path: "github")
    install_gh_responder({ENDPOINT: {"status": 200, "body": body}})

    result = github_repository_owner_type({}, _make_context(tmp_path))

    assert result.status is HandlerResultStatus.ERROR
    assert result.error_class == "unavailable"
    assert ENDPOINT in result.message
