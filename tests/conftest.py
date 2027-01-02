"""Pytest configuration and shared fixtures."""

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Generator
from pathlib import Path

import pytest

from tests.conftest_helpers import write_stand_in_tool

# Markers whose tests reach the network or run real tools. They run only
# when the -m expression names the marker (#548).
_OPT_IN_MARKERS = ("live", "upstream")

# Windows: "A required privilege is not held by the client" (no Developer Mode).
_ERROR_PRIVILEGE_NOT_HELD = 1314


def symlink_or_skip(src: Path, dst: Path) -> None:
    """Create ``dst`` as a symlink to ``src``; skip the test if Windows refuses the privilege (#963).

    Any other error is raised, so a broken test still fails.
    """
    try:
        os.symlink(src, dst)
    except OSError as exc:
        if getattr(exc, "winerror", None) != _ERROR_PRIVILEGE_NOT_HELD:
            raise
        pytest.skip(f"symlink creation unavailable: {exc}")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip a ``live`` or ``upstream`` test unless ``-m`` names its marker (#548).

    ``--update-hash`` (tests/darnit/context/conftest.py) also selects the
    ``upstream`` tests, since refreshing the tracked hash is what it is for.
    """
    markexpr = config.getoption("markexpr", "") or ""
    selected = {name for name in _OPT_IN_MARKERS if re.search(rf"\b{name}\b", markexpr)}
    if config.getoption("--update-hash", default=False):
        selected.add("upstream")
    for item in items:
        opted_in = [name for name in _OPT_IN_MARKERS if item.get_closest_marker(name)]
        if opted_in and not selected.intersection(opted_in):
            item.add_marker(pytest.mark.skip(reason=f"needs the network; select with -m {opted_in[0]}"))


@pytest.fixture(scope="session")
def _offline_tools(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Stand-ins for ``gh`` (not authenticated) and ``zizmor`` (no findings), written once."""
    bin_dir = tmp_path_factory.mktemp("offline-tools")
    write_stand_in_tool(
        bin_dir,
        "gh",
        exit_code=4,
        script="echo 'gh: not authenticated in tests (#548); run gh auth login' >&2",
    )
    write_stand_in_tool(bin_dir, "zizmor", stdout="[]\n")
    return bin_dir


@pytest.fixture(autouse=True)
def _offline_platform(
    request: pytest.FixtureRequest, _offline_tools: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    """Keep every test off GitHub and away from the real ``gh`` and ``zizmor`` (#548).

    Platform calls get ``RecordedGhApi({})``: an unrecorded endpoint answers
    status 0, an ERROR ``unavailable``. A test or fixture that installs its own
    responder replaces this one and restores it. Stand-ins for ``gh`` and
    ``zizmor`` go first on ``PATH``; ``stand_in_tool`` puts a test's own in
    front of them. Tests marked ``live`` get none of this.
    """
    if request.node.get_closest_marker("live"):
        yield
        return
    from darnit.core.utils import RecordedGhApi, set_gh_api_responder

    monkeypatch.setenv("PATH", f"{_offline_tools}{os.pathsep}{os.environ.get('PATH', '')}")
    previous = set_gh_api_responder(RecordedGhApi({}))
    yield
    set_gh_api_responder(previous)


@pytest.fixture(autouse=True)
def _forget_distrusted_repositories() -> Generator[None, None, None]:
    """Start each test with no repository distrusted (darnit.core.executables).

    Every lookup that names a repository records it for the rest of the run,
    and the tests share one run, so without this a test's result would
    depend on which tests ran before it.
    """
    from darnit.core import executables

    token = executables._distrusted.set(())
    yield
    executables._distrusted.reset(token)


@pytest.fixture(autouse=True)
def _no_interactive_login(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail fast where a test would open a browser, sign with Sigstore, or start its OIDC login (#604).

    A ``SigningContext`` signs against the public Sigstore instance. Sigstore's
    ``Issuer`` fetches the issuer's configuration on construction, and
    ``identity_token()`` opens a browser and waits on a localhost listener for
    a person. ``pytest.fail`` is not an ``Exception``, so code under test
    that turns signing errors into an unsigned result cannot hide the call.
    Tests marked ``live`` are not guarded.
    """
    if request.node.get_closest_marker("live"):
        return

    def refuse(what: str):
        def _refuse(*_args: object, **_kwargs: object) -> None:
            pytest.fail(f"{what} in a test (#604): stub the signer or mark the test live", pytrace=False)

        return _refuse

    monkeypatch.setattr("webbrowser.open", refuse("webbrowser.open"))
    try:
        from sigstore.oidc import Issuer
        from sigstore.sign import SigningContext
    except ImportError:
        return
    monkeypatch.setattr(Issuer, "__init__", refuse("sigstore.oidc.Issuer"))
    monkeypatch.setattr(Issuer, "identity_token", refuse("sigstore.oidc.Issuer.identity_token"))
    monkeypatch.setattr(SigningContext, "from_trust_config", refuse("sigstore.sign.SigningContext"))


@pytest.fixture(autouse=True)
def _isolate_operator_config(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    """Keep the developer's own operator configuration, confirmations, and remediation runs out of every test (040, 043)."""
    from darnit.config.operator import loader
    from darnit.core.discovery import set_allowed_plugins
    from darnit.remediation import manifest
    from darnit.trust import confirmations

    missing = tmp_path_factory.mktemp("operator-config") / "absent"
    monkeypatch.setattr(loader, "user_config_dir", lambda: missing)
    data_root = tmp_path_factory.mktemp("data-root") / "darnit"
    monkeypatch.setattr(confirmations, "user_data_root", lambda: data_root)
    monkeypatch.setattr(manifest, "user_data_root", lambda: data_root)
    loader.set_launch_options(None, strict=False)
    # Loading operator configuration applies its plugins.allowed to discovery
    # for the process (framework-design 6.6); start and end every test allowing all.
    set_allowed_plugins(None)
    yield
    loader.set_launch_options(None, strict=False)
    set_allowed_plugins(None)


_ANTHROPIC_CREDENTIAL_VARS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_PROFILE",
    "ANTHROPIC_CONFIG_DIR",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_FEDERATION_RULE_ID",
    "ANTHROPIC_ORGANIZATION_ID",
    "ANTHROPIC_IDENTITY_TOKEN",
    "ANTHROPIC_IDENTITY_TOKEN_FILE",
)


@pytest.fixture(autouse=True)
def _isolate_anthropic_credentials(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep any developer's Anthropic sign-in and env credentials out of non-live tests (#815).

    Clears Anthropic credential env vars and isolates the SDK's profile
    directory away from ``~/.config/anthropic`` / ``%APPDATA%\\Anthropic`` so
    "no credential" tests never spend a developer's account, while still
    allowing a test that explicitly sets ``ANTHROPIC_CONFIG_DIR`` to exercise
    on-disk profiles. Tests marked ``live`` opt out.
    """
    if request.node.get_closest_marker("live"):
        return

    for name in _ANTHROPIC_CREDENTIAL_VARS:
        monkeypatch.delenv(name, raising=False)

    isolated_dir = tmp_path_factory.mktemp("anthropic-config") / "absent"
    try:
        from anthropic.lib.credentials import _constants as anthropic_constants
    except ImportError:
        return

    monkeypatch.setattr(
        anthropic_constants,
        "_config_dir",
        lambda: Path(env) if (env := os.environ.get("ANTHROPIC_CONFIG_DIR")) else isolated_dir,
    )


TRUSTED_OWNER, TRUSTED_REPO = "test-owner", "test-repo"
_CI_VARS = ("GITHUB_ACTIONS", "GITLAB_CI", "CI", "JENKINS_URL", "TF_BUILD", "BUILDKITE", "CIRCLECI", "TRAVIS")
# Every variable darnit reads to recognize a CI run and its repository
# (darnit.trust.ci). On a CI runner they name the runner's repository, which
# takes precedence over a test's operator target (framework-design 14.2).
_CI_METADATA_VARS = _CI_VARS + (
    "GITHUB_EVENT_NAME",
    "GITHUB_EVENT_PATH",
    "GITHUB_HOST",
    "GITHUB_REF",
    "GITHUB_REF_TYPE",
    "GITHUB_REPOSITORY",
    "GITHUB_SERVER_URL",
    "GITHUB_SHA",
    "CI_COMMIT_BRANCH",
    "CI_COMMIT_SHA",
    "CI_DEFAULT_BRANCH",
    "CI_MERGE_REQUEST_IID",
    "CI_MERGE_REQUEST_PROJECT_ID",
    "CI_MERGE_REQUEST_SOURCE_PROJECT_ID",
    "CI_PIPELINE_SOURCE",
    "CI_PROJECT_PATH",
    "CI_SERVER_HOST",
)


@pytest.fixture(autouse=True)
def _outside_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every test as a local run, wherever the suite itself runs (#591).

    A test that exercises CI behavior sets the variables it needs itself.
    """
    for name in _CI_METADATA_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def trusted_target(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """An operator configuration trusting github.com/test-owner/test-repo, outside CI.

    Confirmations of context values name the repository and are written into
    it only when the operator trusts it (feature 042, FR-011).
    """
    from darnit.config.operator import loader

    for var in _CI_VARS:
        monkeypatch.delenv(var, raising=False)
    path = tmp_path_factory.mktemp("trusting-operator") / "config.toml"
    path.write_text(f'schema_version = 1\n\n[trust]\nrepos = ["github.com/{TRUSTED_OWNER}/{TRUSTED_REPO}"]\n')
    path.chmod(0o600)
    loader.set_launch_options(path, strict=False)
    return TRUSTED_OWNER, TRUSTED_REPO


@pytest.fixture(autouse=True)
def _restore_control_registry() -> Generator[None, None, None]:
    """Audits register framework controls in a process-wide registry (#442); keep them out of later tests."""
    from darnit.sieve.registry import get_control_registry
    from darnit.tools import audit

    registry = get_control_registry()
    saved_specs = dict(registry._specs)
    saved_registered = set(audit._toml_controls_registered)
    yield
    registry._specs.clear()
    registry._specs.update(saved_specs)
    audit._toml_controls_registered.clear()
    audit._toml_controls_registered.update(saved_registered)


@pytest.fixture
def temp_dir() -> Generator[Path, None, None]:
    """Create a temporary directory for tests."""
    tmp = tempfile.mkdtemp(prefix="darnit_test_")
    yield Path(tmp)
    shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture
def temp_git_repo(temp_dir: Path) -> Generator[Path, None, None]:
    """Create a temporary git repository for tests."""
    # Initialize git repo
    subprocess.run(
        ["git", "init"],
        cwd=temp_dir,
        capture_output=True,
        check=True
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=temp_dir,
        capture_output=True,
        check=True
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=temp_dir,
        capture_output=True,
        check=True
    )

    # Create initial commit
    readme = temp_dir / "README.md"
    readme.write_text("# Test Repository\n")
    subprocess.run(
        ["git", "add", "."],
        cwd=temp_dir,
        capture_output=True,
        check=True
    )
    subprocess.run(
        ["git", "commit", "-m", "Initial commit"],
        cwd=temp_dir,
        capture_output=True,
        check=True
    )

    yield temp_dir


