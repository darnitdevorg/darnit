"""Tests for canonical repo identity detection in darnit.core.utils."""

from pathlib import Path
from unittest.mock import patch

from darnit.cli import audited_repository
from darnit.core.utils import (
    RecordedGhApi,
    _parse_github_url,
    detect_checkout_identity,
    detect_owner_repo,
    detect_repo_from_git,
    set_gh_api_responder,
)
from darnit.sieve.builtin_handlers import gh_api_handler
from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus
from darnit.tools.audit import prepare_audit
from darnit.trust.identity import IdentitySource


class TestParseGithubUrl:
    """Tests for _parse_github_url helper."""

    def test_https_url(self):
        assert _parse_github_url("https://github.com/kusari-oss/darnit.git") == (
            "kusari-oss",
            "darnit",
        )

    def test_https_url_no_dot_git(self):
        assert _parse_github_url("https://github.com/kusari-oss/darnit") == (
            "kusari-oss",
            "darnit",
        )

    def test_ssh_url(self):
        assert _parse_github_url("git@github.com:kusari-oss/darnit.git") == (
            "kusari-oss",
            "darnit",
        )

    def test_invalid_url_returns_none(self):
        assert _parse_github_url("not-a-url") is None


class TestDetectRepoFromGit:
    """Tests for detect_repo_from_git()."""

    def test_explicit_owner_repo_short_circuits(self, temp_git_repo: Path):
        """Both owner and repo provided → no subprocess calls."""
        with patch("darnit.core.utils._get_remote_url") as mock_remote:
            result = detect_repo_from_git(
                str(temp_git_repo), owner="my-org", repo="my-repo"
            )
            mock_remote.assert_not_called()

        assert result is not None
        assert result["owner"] == "my-org"
        assert result["repo"] == "my-repo"
        assert result["source"] == "explicit"

    def test_origin_preferred_over_upstream(self, temp_git_repo: Path):
        """Default: origin remote checked first (feature 040, research R3)."""

        def fake_remote(name, cwd):
            if name == "upstream":
                return "https://github.com/upstream-org/repo.git"
            if name == "origin":
                return "https://github.com/fork-user/repo.git"
            return None

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", return_value={}),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is not None
        assert result["owner"] == "fork-user"
        assert result["source"] == "origin"

    def test_upstream_fallback_when_no_origin(self, temp_git_repo: Path):
        """No origin remote -> falls back to upstream."""

        def fake_remote(name, cwd):
            if name == "upstream":
                return "https://github.com/my-user/my-repo.git"
            return None

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", return_value={}),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is not None
        assert result["owner"] == "my-user"
        assert result["repo"] == "my-repo"
        assert result["source"] == "upstream"

    def test_prefer_upstream_true_is_explicit_opt_in(self, temp_git_repo: Path):
        """prefer_upstream=True checks upstream first."""

        def fake_remote(name, cwd):
            if name == "upstream":
                return "https://github.com/upstream-org/repo.git"
            if name == "origin":
                return "https://github.com/fork-user/repo.git"
            return None

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", return_value={}),
        ):
            result = detect_repo_from_git(
                str(temp_git_repo), prefer_upstream=True
            )

        assert result is not None
        assert result["owner"] == "upstream-org"
        assert result["source"] == "upstream"

    def test_identity_keeps_host(self, temp_git_repo: Path):
        """The canonical identity of the remote keeps its host."""

        def fake_remote(name, cwd):
            if name == "origin":
                return "git@gitlab.example.com:Team/Sub/Proj.git"
            return None

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", return_value={}),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is not None
        assert result["identity"] == "gitlab.example.com/Team/Sub/Proj"

    def test_source_field_present(self, temp_git_repo: Path):
        """Return dict includes source field."""

        def fake_remote(name, cwd):
            if name == "upstream":
                return "https://github.com/org/repo.git"
            return None

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", return_value={}),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is not None
        assert "source" in result
        assert result["source"] == "upstream"

    def test_returns_none_for_non_git_path(self, temp_dir: Path):
        """Non-git directory → None without exception."""
        result = detect_repo_from_git(str(temp_dir))
        assert result is None

    def test_returns_none_when_no_remotes(self, temp_git_repo: Path):
        """No remotes configured → None."""
        with patch("darnit.core.utils._get_remote_url", return_value=None):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is None

    def test_partial_owner_provided(self, temp_git_repo: Path):
        """Only owner provided → detect repo from remote."""

        def fake_remote(name, cwd):
            if name == "upstream":
                return "https://github.com/some-org/detected-repo.git"
            return None

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", return_value={}),
        ):
            result = detect_repo_from_git(
                str(temp_git_repo), owner="explicit-org"
            )

        assert result is not None
        assert result["owner"] == "explicit-org"
        assert result["repo"] == "detected-repo"

    def test_gh_enrichment_provides_metadata(self, temp_git_repo: Path):
        """gh CLI enriches with is_private, default_branch, url."""

        def fake_remote(name, cwd):
            if name == "upstream":
                return "https://github.com/org/repo.git"
            return None

        enrichment = {
            "url": "https://github.com/org/repo",
            "is_private": True,
            "default_branch": "develop",
        }

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", return_value=enrichment),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is not None
        assert result["is_private"] is True
        assert result["default_branch"] == "develop"
        assert result["url"] == "https://github.com/org/repo"


class TestDetectOwnerRepo:
    """Tests for detect_owner_repo() convenience wrapper."""

    def test_returns_tuple(self, temp_git_repo: Path):
        """Returns (owner, repo) tuple."""
        with patch(
            "darnit.core.utils.detect_repo_from_git",
            return_value={
                "owner": "org",
                "repo": "repo",
                "source": "upstream",
            },
        ):
            result = detect_owner_repo(str(temp_git_repo))

        assert result == ("org", "repo")
        assert isinstance(result, tuple)

    def test_returns_empty_owner_and_dirname_on_failure(self, temp_git_repo: Path):
        """Returns ("", dir_name) when detection fails."""
        with patch(
            "darnit.core.utils.detect_repo_from_git", return_value=None
        ):
            owner, repo = detect_owner_repo(str(temp_git_repo))

        assert owner == ""
        assert repo == temp_git_repo.name

    def test_passes_prefer_upstream(self, temp_git_repo: Path):
        """prefer_upstream parameter is forwarded."""
        with patch(
            "darnit.core.utils.detect_repo_from_git", return_value=None
        ) as mock:
            detect_owner_repo(str(temp_git_repo), prefer_upstream=True)
            mock.assert_called_once_with(
                str(temp_git_repo),
                prefer_upstream=True,
                owner=None,
                repo=None,
            )


class TestDetectCheckoutIdentity:
    """Checkout remotes give a hint only, from origin only (feature 040)."""

    def test_origin_is_a_checkout_hint(self, temp_git_repo: Path):
        with patch(
            "darnit.core.utils._get_remote_url",
            side_effect=lambda name, cwd: "https://github.com/Org/Repo.git" if name == "origin" else None,
        ):
            identity = detect_checkout_identity(str(temp_git_repo))

        assert identity is not None
        assert identity.canonical == "github.com/org/repo"
        assert identity.source is IdentitySource.CHECKOUT_HINT
        assert identity.trusted_eligible is False

    def test_upstream_is_never_used(self, temp_git_repo: Path):
        with patch(
            "darnit.core.utils._get_remote_url",
            side_effect=lambda name, cwd: "https://github.com/org/repo.git" if name == "upstream" else None,
        ):
            assert detect_checkout_identity(str(temp_git_repo)) is None

    def test_detect_checkout_identity_not_a_directory_returns_none(self, tmp_path: Path) -> None:
        with patch(
            "darnit.core.utils.subprocess.run",
            side_effect=NotADirectoryError("[WinError 267] The directory name is invalid"),
        ):
            assert detect_checkout_identity(str(tmp_path / "missing")) is None


# ---------------------------------------------------------------------------
# T1111: darnit #1111 — non-GitHub origin not audited as same-named GitHub repo
# ---------------------------------------------------------------------------


class Test1111NonGitHubOrigin:
    """Regression tests for darnit #1111: non-GitHub origin must not be enriched
    against GitHub, which could report a foreign same-named repo's PASS.

    Fix: ``detect_repo_from_git`` only calls ``_gh_enrich`` when the remote
    host is github.com. Non-GitHub remotes (e.g., GitLab) are not queried
    against GitHub, so steps that need ``$OWNER`` / ``$REPO`` report
    ``unavailable`` instead of a foreign PASS.
    """

    def test_github_https_still_enriched(self, temp_git_repo: Path):
        """github.com HTTPS remote → _gh_enrich IS called (genuine behavior)."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "https://github.com/foo/bar.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {"url": "https://github.com/foo/bar", "is_private": False}

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is not None
        assert result["owner"] == "foo"
        assert result["repo"] == "bar"
        assert calls == [("foo", "bar")]

    def test_github_ssh_still_enriched(self, temp_git_repo: Path):
        """github.com SSH remote → _gh_enrich IS called (genuine behavior)."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "git@github.com:foo/bar.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {}

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is not None
        assert result["owner"] == "foo"
        assert result["repo"] == "bar"
        assert calls == [("foo", "bar")]

    def test_gitlab_https_not_enriched(self, temp_git_repo: Path):
        """gitlab.com HTTPS remote → _gh_enrich is NOT called (bug fix)."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "https://gitlab.com/company/app.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {}

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is not None
        assert result["owner"] is None, (
            "BUG: owner leaked from GitLab remote — foreign GitHub lookup possible"
        )
        assert result["repo"] is None, (
            "BUG: repo leaked from GitLab remote — foreign GitHub lookup possible"
        )
        assert result["identity"] == "gitlab.com/company/app"
        assert result["is_github"] is False
        assert calls == [], (
            "BUG: _gh_enrich was called for a GitLab remote — foreign GitHub lookup possible"
        )

    def test_gitlab_ssh_not_enriched(self, temp_git_repo: Path):
        """gitlab.com SSH remote → _gh_enrich is NOT called (bug fix)."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "git@gitlab.com:company/app.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {}

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is not None
        assert result["owner"] is None, (
            "BUG: owner leaked from GitLab remote — foreign GitHub lookup possible"
        )
        assert result["repo"] is None, (
            "BUG: repo leaked from GitLab remote — foreign GitHub lookup possible"
        )
        assert result["identity"] == "gitlab.com/company/app"
        assert result["is_github"] is False
        assert calls == [], (
            "BUG: _gh_enrich was called for a GitLab remote — foreign GitHub lookup possible"
        )

    def test_lookalike_host_not_enriched(self, temp_git_repo: Path):
        """Lookalike host (github.com.evil.example) → _gh_enrich is NOT called."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "https://github.com.evil.example/foo/bar.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {}

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is not None
        assert result["owner"] is None, (
            "BUG: owner leaked from lookalike host — foreign GitHub lookup possible"
        )
        assert result["repo"] is None, (
            "BUG: repo leaked from lookalike host — foreign GitHub lookup possible"
        )
        assert result["spelled_identity"] == "github.com.evil.example/foo/bar"
        assert result["is_github"] is False
        assert calls == [], (
            "BUG: _gh_enrich was called for a lookalike host — foreign GitHub lookup possible"
        )

    def test_traversal_path_not_enriched(self, temp_git_repo: Path):
        """Traversal path (../confidential) → detect_repo_from_git returns None
        (spelled_identity rejects .. segment), _gh_enrich not called."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "https://github.com/../confidential.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {}

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is None, (
            "Traversal path must return None — spelled_identity rejects .. segment"
        )
        assert calls == [], (
            "BUG: _gh_enrich was called for traversal path — foreign GitHub lookup possible"
        )

    def test_query_contaminated_path_not_enriched(self, temp_git_repo: Path):
        """Query-contaminated path (hello?world.git) → detect_repo_from_git returns None
        (spelled_identity rejects ? in segment), _gh_enrich not called."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "https://github.com/octocat/hello?world.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {}

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is None, (
            "Query-contaminated path must return None — spelled_identity rejects ? in segment"
        )
        assert calls == [], (
            "BUG: _gh_enrich was called for query-contaminated path — foreign GitHub lookup possible"
        )

    def test_arbitrary_non_github_host_not_enriched(self, temp_git_repo: Path):
        """Arbitrary non-GitHub host (attacker.example) → owner/repo None, _gh_enrich not called."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "https://attacker.example/victim/confidential.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {}

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is not None
        assert result["owner"] is None, (
            "BUG: owner leaked from non-GitHub host — foreign GitHub lookup possible"
        )
        assert result["repo"] is None, (
            "BUG: repo leaked from non-GitHub host — foreign GitHub lookup possible"
        )
        assert result["identity"] == "attacker.example/victim/confidential"
        assert result["is_github"] is False
        assert calls == [], (
            "BUG: _gh_enrich was called for non-GitHub host — foreign GitHub lookup possible"
        )
        """Malformed remote URL → _gh_enrich is NOT called, no crash."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "not-a-valid-url"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {}

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            result = detect_repo_from_git(str(temp_git_repo))

        assert result is None
        assert calls == []


# ---------------------------------------------------------------------------
# T1111 Downstream: no GitHub API calls for non-GitHub remotes/targets
# ---------------------------------------------------------------------------


def _ctx(local_path: Path, owner: str | None, repo: str | None, target: str | None = None) -> HandlerContext:
    """A handler context as the audit driver builds it, with a run target."""
    from darnit.core.models import ExecutionContext

    return HandlerContext(
        local_path=str(local_path),
        owner=owner or "",
        repo=repo or "",
        control_id="TEST-01",
        execution_context=ExecutionContext(
            owner=owner or "", repo=repo or "", local_path=str(local_path), target=target
        ),
    )


class Test1111DownstreamProtection:
    """Tests proving no downstream GitHub API use of identities inferred
    from non-GitHub remotes or targets.

    Covers the full flow: detect_repo_from_git → prepare_audit /
    audited_repository → gh_api_handler → gh api.
    Uses RecordedGhApi to observe API calls without hitting the network.
    """

    def test_prepare_audit_non_github_remote_returns_none(
        self, temp_git_repo: Path
    ):
        """prepare_audit returns owner=None, repo=None for non-GitHub remote."""
        def fake_remote(name, cwd):
            if name == "origin":
                return "https://gitlab.com/company/app.git"
            return None

        with patch("darnit.core.utils._get_remote_url", side_effect=fake_remote):
            owner, repo, resolved_path, default_branch, error = prepare_audit(
                None, None, str(temp_git_repo)
            )

        assert owner is None, "owner must be None for non-GitHub remote"
        assert repo is None, "repo must be None for non-GitHub remote"
        assert error is None, "no error: audit can proceed, GitHub steps just unavailable"

    def test_prepare_audit_github_remote_returns_owner_repo(
        self, temp_git_repo: Path
    ):
        """prepare_audit returns owner/repo for GitHub remote."""
        def fake_remote(name, cwd):
            if name == "origin":
                return "https://github.com/company/app.git"
            return None

        with patch("darnit.core.utils._get_remote_url", side_effect=fake_remote):
            owner, repo, resolved_path, default_branch, error = prepare_audit(
                None, None, str(temp_git_repo)
            )

        assert owner == "company"
        assert repo == "app"
        assert error is None

    def test_prepare_audit_non_github_explicit_target_returns_none(
        self, temp_git_repo: Path
    ):
        """prepare_audit returns owner=None, repo=None for non-GitHub explicit target."""
        def fake_remote(name, cwd):
            if name == "origin":
                return "https://gitlab.com/other/other.git"
            return None

        with patch("darnit.core.utils._get_remote_url", side_effect=fake_remote):
            owner, repo, resolved_path, default_branch, error = prepare_audit(
                "company", "app", str(temp_git_repo), target="gitlab.com/company/app"
            )

        assert owner is None, "explicit non-GitHub target must not leak to GitHub API"
        assert repo is None
        assert error is None

    def test_prepare_audit_github_explicit_target_returns_owner_repo(
        self, temp_git_repo: Path
    ):
        """prepare_audit returns owner/repo for GitHub explicit target."""
        def fake_remote(name, cwd):
            return None  # no remote

        with patch("darnit.core.utils._get_remote_url", side_effect=fake_remote):
            owner, repo, resolved_path, default_branch, error = prepare_audit(
                "company", "app", str(temp_git_repo), target="github.com/company/app"
            )

        assert owner == "company"
        assert repo == "app"
        assert error is None

    def test_audited_repository_non_github_remote_returns_none_owner_repo(
        self, temp_git_repo: Path
    ):
        """audited_repository returns owner=None, repo=None with identity for non-GitHub remote."""
        def fake_remote(name, cwd):
            if name == "origin":
                return "https://gitlab.com/company/app.git"
            return None
        with patch("darnit.core.utils._get_remote_url", side_effect=fake_remote):
            repo_info = audited_repository(temp_git_repo, None)

        assert repo_info["owner"] is None
        assert repo_info["repo"] is None
        assert repo_info["identity"] == "gitlab.com/company/app"
        assert repo_info["source"] == "origin"

    def test_audited_repository_github_remote_returns_owner_repo(
        self, temp_git_repo: Path
    ):
        """audited_repository returns owner/repo for GitHub remote."""
        def fake_remote(name, cwd):
            if name == "origin":
                return "https://github.com/company/app.git"
            return None
        with patch("darnit.core.utils._get_remote_url", side_effect=fake_remote):
            repo_info = audited_repository(temp_git_repo, None)

        assert repo_info["owner"] == "company"
        assert repo_info["repo"] == "app"
        assert repo_info["source"] == "origin"

    def test_gh_api_handler_blocks_none_owner_repo(self):
        """gh_api_handler returns ERROR unavailable when owner/repo are None."""

        ctx = HandlerContext(
            local_path="/tmp/test",
            owner=None,
            repo=None,
            default_branch="main",
            control_id="TEST-01",
        )
        result = gh_api_handler(
            {"endpoint": "/repos/$OWNER/$REPO/commits", "expr": "response.status_code == 200"},
            ctx,
        )

        assert result.status == HandlerResultStatus.ERROR
        assert result.error_class == "unavailable"

    def test_gh_api_handler_blocks_empty_owner_repo(self):
        """gh_api_handler returns ERROR unavailable when owner/repo are empty strings."""

        ctx = HandlerContext(
            local_path="/tmp/test",
            owner="",
            repo="",
            default_branch="main",
            control_id="TEST-01",
        )
        result = gh_api_handler(
            {"endpoint": "/repos/$OWNER/$REPO/commits", "expr": "response.status_code == 200"},
            ctx,
        )

        assert result.status == HandlerResultStatus.ERROR
        assert result.error_class == "unavailable"

    def test_gh_api_handler_proceeds_for_github_owner_repo(self):
        """gh_api_handler proceeds (does not return unavailable) when owner/repo are set."""

        ctx = HandlerContext(
            local_path="/tmp/test",
            owner="company",
            repo="app",
            default_branch="main",
            control_id="TEST-01",
        )
        recorded = RecordedGhApi(
            responses={"GET /repos/company/app/commits": {"status": 200, "body": []}}
        )
        prev = set_gh_api_responder(recorded)
        try:
            result = gh_api_handler(
                {"endpoint": "/repos/$OWNER/$REPO/commits", "expr": "response.status_code == 200"},
                ctx,
            )
        finally:
            set_gh_api_responder(prev)

        assert result.status == HandlerResultStatus.PASS
        assert len(recorded.calls) == 1
        assert recorded.calls[0].endpoint == "/repos/company/app/commits"

    def test_gh_api_handler_records_no_calls_for_none_owner_repo(self):
        """gh_api_handler records no gh API calls when owner/repo are None."""

        ctx = HandlerContext(
            local_path="/tmp/test",
            owner=None,
            repo=None,
            default_branch="main",
            control_id="TEST-01",
        )
        recorded = RecordedGhApi()
        prev = set_gh_api_responder(recorded)
        try:
            result = gh_api_handler(
                {"endpoint": "/repos/$OWNER/$REPO/commits", "expr": "response.status_code == 200"},
                ctx,
            )
        finally:
            set_gh_api_responder(prev)

        assert result.status == HandlerResultStatus.ERROR
        assert result.error_class == "unavailable"
        assert len(recorded.calls) == 0, "no gh API call for None owner/repo"

    def test_gh_api_handler_records_no_calls_for_empty_owner_repo(self):
        """gh_api_handler records no gh API calls when owner/repo are empty strings."""

        ctx = HandlerContext(
            local_path="/tmp/test",
            owner="",
            repo="",
            default_branch="main",
            control_id="TEST-01",
        )
        recorded = RecordedGhApi()
        prev = set_gh_api_responder(recorded)
        try:
            result = gh_api_handler(
                {"endpoint": "/repos/$OWNER/$REPO/commits", "expr": "response.status_code == 200"},
                ctx,
            )
        finally:
            set_gh_api_responder(prev)

        assert result.status == HandlerResultStatus.ERROR
        assert result.error_class == "unavailable"
        assert len(recorded.calls) == 0, "no gh API call for empty owner/repo"


# ---------------------------------------------------------------------------
# T1111 P1 — End-to-end integration: no GitHub calls from non-GitHub sources
# ---------------------------------------------------------------------------


class Test1111EndToEnd:
    """End-to-end tests proving no GitHub API calls occur for non-GitHub
    remotes/targets, covering the full flow from remote detection through
    prepare_audit to gh_api_handler.

    Uses RecordedGhApi to observe API calls without hitting the network.
    """

    def test_gitlab_checkout_end_to_end_no_github_calls(
        self, temp_git_repo: Path
    ):
        """GitLab checkout: detect → prepare_audit → gh_api_handler → unavailable,
        zero gh calls, identity preserved as gitlab.com/company/app."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "https://gitlab.com/company/app.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {}

        # Step 1+2: Detect remote and prepare audit → owner/repo must be None
        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            detected = detect_repo_from_git(str(temp_git_repo))
            owner, repo, resolved_path, default_branch, error = prepare_audit(
                None, None, str(temp_git_repo)
            )

        assert detected is not None
        assert detected["owner"] is None
        assert detected["repo"] is None
        assert detected["identity"] == "gitlab.com/company/app"
        assert calls == []

        assert owner is None, "owner must be None for non-GitHub remote"
        assert repo is None, "repo must be None for non-GitHub remote"
        assert error is None, "no error: audit can proceed, GitHub steps just unavailable"

        # Step 3: Handler context with None owner/repo → gh_api_handler blocks
        from darnit.sieve.builtin_handlers import gh_api_handler
        from darnit.sieve.handler_registry import (
            HandlerContext,
            HandlerResultStatus,
        )

        ctx = HandlerContext(
            local_path=str(temp_git_repo),
            owner=owner,
            repo=repo,
            default_branch=default_branch,
            control_id="TEST-01",
        )
        recorded = RecordedGhApi()
        prev = set_gh_api_responder(recorded)
        try:
            result = gh_api_handler(
                {
                    "endpoint": "/repos/$OWNER/$REPO/commits",
                    "expr": "response.status_code == 200",
                },
                ctx,
            )
        finally:
            set_gh_api_responder(prev)

        assert result.status == HandlerResultStatus.ERROR
        assert result.error_class == "unavailable"
        assert len(recorded.calls) == 0, "no gh API call for GitLab checkout"

        # Step 4: Report identity preserved, not labeled as GitHub
        from darnit.cli import audited_repository

        with patch(
            "darnit.core.utils._get_remote_url", side_effect=fake_remote
        ):
            repo_info = audited_repository(temp_git_repo, None)

        assert repo_info["owner"] is None
        assert repo_info["repo"] is None
        assert repo_info["identity"] == "gitlab.com/company/app"
        assert repo_info["source"] == "origin"

    def test_arbitrary_non_github_host_end_to_end_no_github_calls(
        self, temp_git_repo: Path
    ):
        """Arbitrary non-GitHub host (attacker.example): same protections as GitLab."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "https://attacker.example/victim/confidential.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {}

        # Step 1+2: Detect remote and prepare audit → owner/repo must be None
        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            detected = detect_repo_from_git(str(temp_git_repo))
            owner, repo, resolved_path, default_branch, error = prepare_audit(
                None, None, str(temp_git_repo)
            )

        assert detected is not None
        assert detected["owner"] is None
        assert detected["repo"] is None
        assert detected["identity"] == "attacker.example/victim/confidential"
        assert detected["is_github"] is False
        assert calls == []

        assert owner is None
        assert repo is None
        assert error is None

        from darnit.sieve.builtin_handlers import gh_api_handler
        from darnit.sieve.handler_registry import (
            HandlerContext,
            HandlerResultStatus,
        )

        ctx = HandlerContext(
            local_path=str(temp_git_repo),
            owner=owner,
            repo=repo,
            default_branch=default_branch,
            control_id="TEST-01",
        )
        recorded = RecordedGhApi()
        prev = set_gh_api_responder(recorded)
        try:
            result = gh_api_handler(
                {
                    "endpoint": "/repos/$OWNER/$REPO/commits",
                    "expr": "response.status_code == 200",
                },
                ctx,
            )
        finally:
            set_gh_api_responder(prev)

        assert result.status == HandlerResultStatus.ERROR
        assert result.error_class == "unavailable"
        assert len(recorded.calls) == 0, "no gh API call for non-GitHub host"

    def test_github_checkout_end_to_end_gh_calls_recorded(
        self, temp_git_repo: Path
    ):
        """GitHub checkout: prepare_audit returns owner/repo, gh_api_handler proceeds,
        gh API calls are recorded."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "https://github.com/company/app.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {"url": "https://github.com/company/app", "is_private": False}

        # Step 1: detect the remote once, and confirm it is enriched
        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            detected = detect_repo_from_git(str(temp_git_repo))

        assert detected["owner"] == "company"
        assert detected["repo"] == "app"
        assert detected["is_github"] is True
        assert calls == [("company", "app")]

        # Step 2: prepare_audit detects again (production re-runs detection);
        # only its owner/repo result is asserted here.
        calls.clear()
        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            owner, repo, resolved_path, default_branch, error = prepare_audit(
                None, None, str(temp_git_repo)
            )

        assert owner == "company"
        assert repo == "app"
        assert error is None

        from darnit.sieve.builtin_handlers import gh_api_handler
        from darnit.sieve.handler_registry import (
            HandlerContext,
            HandlerResultStatus,
        )

        ctx = HandlerContext(
            local_path=str(temp_git_repo),
            owner=owner,
            repo=repo,
            default_branch=default_branch,
            control_id="TEST-01",
        )
        recorded = RecordedGhApi(
            responses={"GET /repos/company/app/commits": {"status": 200, "body": []}}
        )
        prev = set_gh_api_responder(recorded)
        try:
            result = gh_api_handler(
                {
                    "endpoint": "/repos/$OWNER/$REPO/commits",
                    "expr": "response.status_code == 200",
                },
                ctx,
            )
        finally:
            set_gh_api_responder(prev)

        assert result.status == HandlerResultStatus.PASS
        assert len(recorded.calls) == 1
        assert recorded.calls[0].endpoint == "/repos/company/app/commits"

    def test_github_ssh_checkout_end_to_end_gh_calls_recorded(
        self, temp_git_repo: Path
    ):
        """GitHub SSH remote: same as HTTPS — gh API calls proceed normally."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "git@github.com:company/app.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {"url": "https://github.com/company/app", "is_private": False}

        # Step 1+2: Detect remote and prepare audit → owner/repo must be company/app
        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            detected = detect_repo_from_git(str(temp_git_repo))
            owner, repo, resolved_path, default_branch, error = prepare_audit(
                None, None, str(temp_git_repo)
            )

        assert detected["owner"] == "company"
        assert detected["repo"] == "app"
        assert detected["is_github"] is True

        assert owner == "company"
        assert repo == "app"
        assert error is None

        from darnit.sieve.builtin_handlers import gh_api_handler
        from darnit.sieve.handler_registry import (
            HandlerContext,
            HandlerResultStatus,
        )

        ctx = HandlerContext(
            local_path=str(temp_git_repo),
            owner=owner,
            repo=repo,
            default_branch=default_branch,
            control_id="TEST-01",
        )
        recorded = RecordedGhApi(
            responses={"GET /repos/company/app/commits": {"status": 200, "body": []}}
        )
        prev = set_gh_api_responder(recorded)
        try:
            result = gh_api_handler(
                {
                    "endpoint": "/repos/$OWNER/$REPO/commits",
                    "expr": "response.status_code == 200",
                },
                ctx,
            )
        finally:
            set_gh_api_responder(prev)

        assert result.status == HandlerResultStatus.PASS
        assert len(recorded.calls) == 1
        assert recorded.calls[0].endpoint == "/repos/company/app/commits"

    def test_gitlab_checkout_with_github_explicit_target_explicit_wins(
        self, temp_git_repo: Path
    ):
        """GitLab checkout + explicit GitHub --repo: explicit target is used,
        checkout remote does not override it."""
        calls = []

        def fake_remote(name, cwd):
            if name == "origin":
                return "https://gitlab.com/company/app.git"
            return None

        def fake_enrich(owner, repo, cwd):
            calls.append((owner, repo))
            return {"url": "https://github.com/explicit/repo", "is_private": False}

        with (
            patch("darnit.core.utils._get_remote_url", side_effect=fake_remote),
            patch("darnit.core.utils._gh_enrich", side_effect=fake_enrich),
        ):
            owner, repo, resolved_path, default_branch, error = prepare_audit(
                "explicit", "repo", str(temp_git_repo), target="github.com/explicit/repo"
            )

        assert owner == "explicit"
        assert repo == "repo"
        assert error is None
        assert calls == [], "_gh_enrich not called for explicit GitHub target"

        from darnit.cli import audited_repository

        with patch(
            "darnit.core.utils._get_remote_url", side_effect=fake_remote
        ):
            repo_info = audited_repository(temp_git_repo, "github.com/explicit/repo")

        assert repo_info["owner"] == "explicit"
        assert repo_info["repo"] == "repo"
        assert repo_info["source"] == "--repo"

    def test_gitlab_checkout_with_github_target_reaches_github(
        self, temp_git_repo: Path
    ):
        """A GitLab checkout audited for an explicit GitHub target is a GitHub
        repository: the target is an operator assertion, so its steps run."""
        from darnit_baseline.branch_protection import github_branch_protection_handler
        from darnit_baseline.github_context import github_repository_owner_type

        def fake_remote(name, cwd):
            return "https://gitlab.com/company/app.git" if name == "origin" else None

        with patch("darnit.core.utils._get_remote_url", side_effect=fake_remote):
            owner, repo, _, default_branch, error = prepare_audit(
                "explicit", "repo", str(temp_git_repo), target="github.com/explicit/repo"
            )

        assert (owner, repo, error) == ("explicit", "repo", None)
        ctx = _ctx(temp_git_repo, owner, repo, "github.com/explicit/repo")

        recorded = RecordedGhApi(
            responses={
                "/repos/explicit/repo": {"status": 200, "body": {"owner": {"type": "Organization"}}},
                "/repos/explicit/repo/branches/main/protection": {"status": 404, "error": "Not Found"},
                "/repos/explicit/repo/rulesets": {"status": 200, "body": []},
            }
        )
        prev = set_gh_api_responder(recorded)
        try:
            owner_type = github_repository_owner_type({}, ctx)
            protected = github_branch_protection_handler({"requirement": "require_pull_request"}, ctx)
        finally:
            set_gh_api_responder(prev)

        assert owner_type.status == HandlerResultStatus.PASS, owner_type.message
        assert protected.status != HandlerResultStatus.ERROR or protected.error_class != "unavailable"
        assert recorded.calls, "the explicit GitHub target must reach the GitHub API"
        assert {call.endpoint for call in recorded.calls} <= {
            "/repos/explicit/repo",
            "/repos/explicit/repo/branches/main/protection",
            "/repos/explicit/repo/rulesets",
        }

    def test_gitlab_checkout_with_gitlab_target_makes_no_github_call(
        self, temp_git_repo: Path
    ):
        """A target on another host never becomes a GitHub API call."""
        from darnit_baseline.branch_protection import github_branch_protection_handler
        from darnit_baseline.github_context import github_repository_owner_type

        ctx = _ctx(temp_git_repo, None, None, "https://gitlab.com/company/app.git")
        recorded = RecordedGhApi()
        prev = set_gh_api_responder(recorded)
        try:
            owner_type = github_repository_owner_type({}, ctx)
            protected = github_branch_protection_handler({"requirement": "require_pull_request"}, ctx)
        finally:
            set_gh_api_responder(prev)

        assert (owner_type.status, owner_type.error_class) == (
            HandlerResultStatus.ERROR,
            "unavailable",
        )
        assert (protected.status, protected.error_class) == (HandlerResultStatus.ERROR, "unavailable")
        assert recorded.calls == [], "no GitHub API call for a non-GitHub target"

    def test_non_github_target_blocks_gh_api_step(self, temp_git_repo: Path):
        """The gh_api handler refuses a target on another host (empty owner/repo)."""
        ctx = _ctx(temp_git_repo, None, None, "https://gitlab.com/company/app.git")
        recorded = RecordedGhApi()
        prev = set_gh_api_responder(recorded)
        try:
            result = gh_api_handler(
                {"endpoint": "/repos/$OWNER/$REPO/commits", "expr": "response.status_code == 200"},
                ctx,
            )
        finally:
            set_gh_api_responder(prev)

        assert (result.status, result.error_class) == (HandlerResultStatus.ERROR, "unavailable")
        assert recorded.calls == []
