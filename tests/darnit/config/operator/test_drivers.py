"""Driver wiring for operator configuration: CLI flags, config show, serve, harness, install (T020-T027)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from darnit.cli import create_parser
from darnit.cli import main as cli_main
from darnit.config.operator import loader
from darnit.config.operator.loader import get_launch_options, load_operator_config


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


@pytest.mark.unit
@pytest.mark.parametrize("command", ["audit", "run", "harness", "serve"])
def test_operator_config_flags_on_every_driver(command: str) -> None:
    argv = [command, "--operator-config", "/cfg.toml", "--strict-operator-config"]
    if command in ("harness",):
        argv.insert(1, ".")
    args = create_parser().parse_args(argv)
    assert args.operator_config == "/cfg.toml"
    assert args.strict_operator_config is True


@pytest.mark.unit
def test_serve_keeps_positional_framework_config_distinct() -> None:
    args = create_parser().parse_args(["serve", "framework.toml", "--operator-config", "/op.toml"])
    assert args.config == "framework.toml"
    assert args.operator_config == "/op.toml"


@pytest.mark.unit
def test_config_show_reports_source_digest_and_redacts_env(tmp_path: Path, capsys) -> None:
    cfg = _write(
        tmp_path / "op" / "config.toml",
        """schema_version = 1

[mcp_servers.scanner]
command = ["scanner-mcp", "--stdio"]
env = { SCANNER_TOKEN = "$SCANNER_TOKEN", LITERAL = "sk-not-a-reference" }

[llm]
model = "claude-sonnet-5"
""",
    )

    assert cli_main(["config", "show", "--operator-config", str(cfg)]) == 0
    out = capsys.readouterr().out

    assert str(cfg.resolve()) in out
    assert hashlib.sha256(cfg.read_bytes()).hexdigest() in out
    expected_permission_check = "not_checkable" if os.name == "nt" else "passed"
    assert f"permission check: {expected_permission_check}" in out
    assert '"$SCANNER_TOKEN"' in out
    assert "[redacted]" in out
    assert "sk-not-a-reference" not in out
    assert "claude-sonnet-5" in out


@pytest.mark.unit
def test_config_show_and_runtime_agree_on_braced_and_unbalanced_env_refs(tmp_path: Path, capsys, monkeypatch) -> None:
    from darnit.config.framework_schema import StoresConfig

    monkeypatch.setenv("SCANNER_TOKEN", "tok-123")
    cfg = _write(
        tmp_path / "op" / "config.toml",
        """schema_version = 1

[mcp_servers.scanner]
command = ["scanner-mcp", "--stdio"]
env = { PLAIN = "$SCANNER_TOKEN", BRACED = "${SCANNER_TOKEN}", UNCLOSED = "${SCANNER_TOKEN" }
""",
    )

    assert cli_main(["config", "show", "--operator-config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert '"PLAIN": "$SCANNER_TOKEN"' in out
    assert '"BRACED": "$SCANNER_TOKEN"' in out
    assert '"UNCLOSED": "[redacted]"' in out

    stores = StoresConfig.model_validate(
        {
            "attestation": {
                "backend": "local",
                "secret_access_key": "${SCANNER_TOKEN}",
                "token": "$SCANNER_TOKEN",
            }
        }
    )
    assert stores.attestation is not None
    assert stores.attestation.model_extra["secret_access_key"] == "tok-123"
    assert stores.attestation.model_extra["token"] == "tok-123"


@pytest.mark.unit
def test_config_show_without_file_reports_builtin_defaults(capsys) -> None:
    assert cli_main(["config", "show"]) == 0
    out = capsys.readouterr().out
    assert "builtin-defaults" in out
    assert str(loader.user_config_dir() / "config.toml") in out


@pytest.mark.unit
def test_config_show_missing_explicit_path_fails(tmp_path: Path, caplog) -> None:
    assert cli_main(["config", "show", "--operator-config", str(tmp_path / "nope.toml")]) != 0
    assert any("not found" in r.getMessage() for r in caplog.records)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("command", "expected_exit_code"),
    [
        ("config_show", 1),
        ("audit", 1),
        ("run", 1),
        ("harness", 2),
        ("serve", 1),
    ],
)
def test_operator_config_directory_is_reported_as_directory(
    tmp_path: Path, caplog, command: str, expected_exit_code: int
) -> None:
    config_directory = tmp_path / "config-directory"
    config_directory.mkdir()
    if command == "config_show":
        argv = ["config", "show", "--operator-config", str(config_directory)]
    elif command == "serve":
        argv = ["serve", "--operator-config", str(config_directory)]
    else:
        repo = tmp_path / "repo"
        repo.mkdir()
        argv = [command, str(repo), "--operator-config", str(config_directory)]

    assert cli_main(argv) == expected_exit_code
    assert any("is a directory, not a file" in r.getMessage() for r in caplog.records)


@pytest.mark.unit
def test_invalid_operator_config_stops_the_audit(tmp_path: Path, caplog) -> None:
    cfg = _write(tmp_path / "op.toml", "schema_version = 1\n[plugins]\nunknown = true\n")
    repo = tmp_path / "repo"
    repo.mkdir()

    assert cli_main(["audit", str(repo), "--operator-config", str(cfg)]) != 0
    assert any("plugins.unknown" in r.getMessage() for r in caplog.records)


@pytest.mark.unit
def test_create_server_records_launch_options(tmp_path: Path) -> None:
    from darnit.config.merger import resolve_framework_path
    from darnit.server.factory import create_server

    cfg = _write(tmp_path / "op.toml", "schema_version = 1\n")
    create_server(resolve_framework_path("openssf-baseline"), operator_config_path=cfg, strict_operator_config=True)

    assert get_launch_options() == loader.LaunchOptions(path=str(cfg), strict=True)


@pytest.mark.unit
def test_registration_scope_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Warn only when darnit's own code runs from inside the audited repository.

    Coding agents start user-scope and repository-scope MCP servers alike in
    the session directory, so the working directory and CLAUDE_PROJECT_DIR do
    not indicate how darnit was registered. Where darnit's code lives does: a
    repository-scoped `uv run darnit serve` runs the repository's own copy.
    """
    from darnit.server.factory import registration_scope_warning

    repo = tmp_path / "repo"
    (repo / ".venv" / "lib").mkdir(parents=True)
    elsewhere = tmp_path / "home" / ".local"
    elsewhere.mkdir(parents=True)

    monkeypatch.chdir(repo)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    assert registration_scope_warning(str(repo), code_locations=[elsewhere]) is None

    warning = registration_scope_warning(str(repo), code_locations=[elsewhere, repo / ".venv" / "lib"])
    assert warning is not None
    assert "user scope" in warning
    assert "developing darnit itself" in warning


@pytest.mark.unit
def test_install_project_scope_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")

    assert cli_main(["install", "--client", "claude-code", "--project", "--mcp-only", "--force"]) == 0

    assert json.loads((tmp_path / ".mcp.json").read_text())["mcpServers"]["darnit"]
    assert any(r.levelname == "WARNING" and "user scope" in r.getMessage() for r in caplog.records)


@pytest.mark.unit
def test_install_defaults_to_user_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")

    assert cli_main(["install", "--client", "claude-code", "--mcp-only", "--force"]) == 0

    assert (tmp_path / "home" / ".claude.json").exists()
    assert not (tmp_path / ".mcp.json").exists()


class TestHarnessLlmSettings:
    def _run(self, tmp_path: Path, llm: str):
        from darnit.core.llm_step import PydanticAILLMStep
        from darnit.harness.driver import HarnessRun

        cfg = _write(tmp_path / "op.toml", f"schema_version = 1\n[llm]\n{llm}\n")
        return HarnessRun(
            local_path=str(tmp_path),
            llm_step=PydanticAILLMStep(),
            operator_config=load_operator_config(cfg),
        )

    @pytest.mark.unit
    def test_model_from_operator_config(self, tmp_path: Path) -> None:
        run = self._run(tmp_path, 'provider = "anthropic"\nmodel = "claude-opus-5"')
        run._apply_operator_llm_settings()
        assert run.llm_step.model == "anthropic:claude-opus-5"
        assert run.llm_provider == "anthropic:claude-opus-5"

    @pytest.mark.unit
    def test_unsupported_provider_is_a_setup_error(self, tmp_path: Path) -> None:
        from darnit.harness.driver import HarnessSetupError

        run = self._run(tmp_path, 'provider = "other"\nmodel = "m"')
        with pytest.raises(HarnessSetupError, match="llm.provider"):
            run._apply_operator_llm_settings()

    # #764: OpenAI as a provider.

    @pytest.mark.unit
    def test_openai_model_from_operator_config(self, tmp_path: Path) -> None:
        run = self._run(tmp_path, 'provider = "openai"\nmodel = "gpt-5"')
        run._apply_operator_llm_settings()
        assert run.llm_step.model == "openai:gpt-5"
        assert run.llm_provider == "openai:gpt-5"

    @pytest.mark.unit
    def test_openai_without_model_is_a_setup_error(self, tmp_path: Path) -> None:
        from darnit.harness.driver import HarnessSetupError

        run = self._run(tmp_path, 'provider = "openai"')
        with pytest.raises(HarnessSetupError, match="needs llm.model"):
            run._apply_operator_llm_settings()

    @pytest.mark.unit
    def test_openai_checks_openai_key(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "not-the-right-key")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        run = self._run(tmp_path, 'provider = "openai"\nmodel = "gpt-5"')
        run._apply_operator_llm_settings()

        error = run._check_credentials()

        assert error is not None
        assert "OPENAI_API_KEY" in error
        assert "'openai'" in error

    @pytest.mark.unit
    def test_openai_does_not_need_anthropic_key(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
        run = self._run(tmp_path, 'provider = "openai"\nmodel = "gpt-5"')
        run._apply_operator_llm_settings()

        assert run._check_credentials() is None

    @pytest.mark.unit
    def test_anthropic_still_checks_anthropic_key(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setenv("OPENAI_API_KEY", "not-the-right-key")
        run = self._run(tmp_path, 'provider = "anthropic"\nmodel = "claude-opus-5"')
        run._apply_operator_llm_settings()

        error = run._check_credentials()

        assert error is not None
        assert "ANTHROPIC_API_KEY" in error

    @pytest.mark.unit
    def test_run_checks_the_configured_providers_key(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The operator's [llm] settings are applied before the credential check."""
        import asyncio

        from darnit.harness.driver import HarnessSetupError

        monkeypatch.setenv("ANTHROPIC_API_KEY", "not-the-right-key")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        run = self._run(tmp_path, 'provider = "openai"\nmodel = "gpt-5"')

        with pytest.raises(HarnessSetupError, match="OPENAI_API_KEY"):
            asyncio.new_event_loop().run_until_complete(run.run())

    @pytest.mark.unit
    def test_openai_base_url_from_operator_config(self, tmp_path: Path) -> None:
        run = self._run(
            tmp_path,
            'provider = "openai"\nmodel = "qwen2.5-coder:1.5b"\nbase_url = "http://127.0.0.1:11434/v1"',
        )
        run._apply_operator_llm_settings()

        assert run.llm_base_url == "http://127.0.0.1:11434/v1"
        assert getattr(run.llm_step, "base_url", None) == "http://127.0.0.1:11434/v1"

    @pytest.mark.unit
    def test_invalid_base_url_is_a_setup_error(self, tmp_path: Path) -> None:
        from darnit.config.operator.loader import OperatorConfigError
        from darnit.harness.driver import HarnessSetupError

        with pytest.raises((HarnessSetupError, OperatorConfigError, ValueError), match="must start with http:// or https://"):
            run = self._run(
                tmp_path,
                'provider = "openai"\nmodel = "qwen2.5-coder:1.5b"\nbase_url = "invalid-url"',
            )
            run._apply_operator_llm_settings()

    @pytest.mark.unit
    def test_base_url_skips_api_key_check(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        run = self._run(
            tmp_path,
            'provider = "openai"\nmodel = "qwen2.5-coder:1.5b"\nbase_url = "http://127.0.0.1:11434/v1"',
        )
        monkeypatch.setattr(run, "_check_endpoint_reachable", lambda url: None)
        run._apply_operator_llm_settings()

        assert run._check_credentials() is None

    @pytest.mark.unit
    def test_base_url_with_credentials_is_rejected(self, tmp_path: Path) -> None:
        from darnit.config.operator.loader import OperatorConfigError
        from darnit.harness.driver import HarnessSetupError

        with pytest.raises((HarnessSetupError, OperatorConfigError, ValueError), match="must not contain credentials"):
            self._run(
                tmp_path,
                'provider = "openai"\nmodel = "qwen2.5-coder:1.5b"\nbase_url = "http://user:s3cret@127.0.0.1:18799/v1"',
            )

    @pytest.mark.unit
    @pytest.mark.parametrize(
        ("bad_url", "expected_msg"),
        [
            ("http://", "must include a hostname"),
            ("http://127.0.0.1:abc/v1", "is invalid"),
            ("http://127.0.0.1:99999/v1", "is invalid"),
        ],
    )
    def test_malformed_base_url_host_or_port_is_setup_error(
        self, tmp_path: Path, bad_url: str, expected_msg: str
    ) -> None:
        from darnit.config.operator.loader import OperatorConfigError
        from darnit.harness.driver import HarnessSetupError

        with pytest.raises((HarnessSetupError, OperatorConfigError, ValueError), match=expected_msg):
            run = self._run(
                tmp_path,
                f'provider = "openai"\nmodel = "qwen2.5-coder:1.5b"\nbase_url = "{bad_url}"',
            )
            run._apply_operator_llm_settings()
