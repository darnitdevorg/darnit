"""Tests for darnit.core.llm_step (feature 025 T008).

Covers the Protocol shape, MockLLMStep behavior, and PydanticAILLMStep
construction (deferred evaluation).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from darnit.core.llm_step import (
    ConsultationRequest,
    LLMJudgment,
    LLMStep,
    MockLLMStep,
    PydanticAILLMStep,
    api_key_env,
    describe_anthropic_credential,
    resolve_anthropic_credentials,
)


def _run(coro):
    """Small sync wrapper for async test methods; avoids pytest-asyncio setup."""
    return asyncio.new_event_loop().run_until_complete(coro)


class TestMockLLMStep:
    def test_returns_configured_judgment(self) -> None:
        j = LLMJudgment(outcome="yes", confidence=0.9, reasoning="test")
        step = MockLLMStep(j)
        result = _run(step.evaluate(ConsultationRequest(control_id="X", prompt="?")))
        assert result == j

    def test_records_calls(self) -> None:
        step = MockLLMStep(LLMJudgment(outcome="no", confidence=0.5, reasoning=""))
        req = ConsultationRequest(control_id="CTRL", prompt="Q")
        _run(step.evaluate(req))
        assert len(step.calls) == 1
        assert step.calls[0].control_id == "CTRL"


class TestPydanticAILLMStep:
    def test_construction_does_not_require_api_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Remove any inherited API key; construction must still succeed.
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        step = PydanticAILLMStep()
        assert step.model == "anthropic:claude-sonnet-5"

    def test_evaluate_raises_clear_error_without_api_key(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Slice D T047: PydanticAILLMStep.evaluate() constructs an Agent
        lazily; when ANTHROPIC_API_KEY is absent, it raises RuntimeError
        naming the missing env var. Test-friendly: no real LLM call."""
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        step = PydanticAILLMStep()
        with pytest.raises(RuntimeError) as excinfo:
            _run(step.evaluate(ConsultationRequest(control_id="X", prompt="Q")))
        assert "ANTHROPIC_API_KEY" in str(excinfo.value)

    def test_model_and_version_come_from_the_provider(self) -> None:
        """Feature 041 T029: the model cannot name itself; the step records what answered."""

        class _Response:
            model_name = "claude-sonnet-5-20260801"

        class _Result:
            output = LLMJudgment(
                outcome="yes", confidence=0.9, reasoning="r", cited_evidence=["quote"], model="spoofed"
            )
            response = _Response()

        class _Agent:
            async def run(self, prompt: str) -> _Result:
                return _Result()

        step = PydanticAILLMStep()
        step._agent = _Agent()

        judgment = _run(step.evaluate(ConsultationRequest(control_id="X", prompt="Q")))

        assert judgment.model == "anthropic:claude-sonnet-5"
        assert judgment.model_version == "claude-sonnet-5-20260801"
        assert judgment.cited_evidence == ["quote"]


class TestProviders:
    """#764: the key the step needs follows the model's provider."""

    @pytest.mark.parametrize(
        ("model", "env_var"),
        [
            ("anthropic:claude-sonnet-5", "ANTHROPIC_API_KEY"),
            ("openai:gpt-5", "OPENAI_API_KEY"),
            ("gemini:gemini-3", None),
            ("claude-sonnet-5", None),
        ],
    )
    def test_api_key_env(self, model: str, env_var: str | None) -> None:
        assert api_key_env(model) == env_var

    def test_openai_needs_openai_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "not-the-right-key")
        step = PydanticAILLMStep(model="openai:gpt-5")
        with pytest.raises(RuntimeError, match="OPENAI_API_KEY") as excinfo:
            _run(step.evaluate(ConsultationRequest(control_id="X", prompt="Q")))
        assert "'openai'" in str(excinfo.value)

    def test_openai_does_not_need_anthropic_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
        agent = PydanticAILLMStep(model="openai:gpt-5")._build_agent()
        assert agent is not None

    def test_unsupported_provider_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
        step = PydanticAILLMStep(model="gemini:gemini-3")
        with pytest.raises(RuntimeError, match="does not support model 'gemini:gemini-3'"):
            _run(step.evaluate(ConsultationRequest(control_id="X", prompt="Q")))

    def test_openai_judgment_names_openai(self) -> None:
        class _Response:
            model_name = "gpt-5-2026-08-07"

        class _Result:
            output = LLMJudgment(outcome="no", confidence=0.4, reasoning="r", model="spoofed")
            response = _Response()

        class _Agent:
            async def run(self, prompt: str) -> _Result:
                return _Result()

        step = PydanticAILLMStep(model="openai:gpt-5")
        step._agent = _Agent()

        judgment = _run(step.evaluate(ConsultationRequest(control_id="X", prompt="Q")))

        assert judgment.model == "openai:gpt-5"
        assert judgment.model_version == "gpt-5-2026-08-07"


class TestAnthropicCredentialChain:
    """Issue #815: Anthropic credentials from the SDK credential chain.

    Accepts ANTHROPIC_AUTH_TOKEN, on-disk profiles (~/.config/anthropic/ or
    ANTHROPIC_CONFIG_DIR), and WIF, in addition to ANTHROPIC_API_KEY.
    """

    def test_auth_token_resolves_and_builds_agent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "test-bearer-token")

        ok, err, client = resolve_anthropic_credentials()
        assert ok is True
        assert err is None
        assert client is not None
        assert client.auth_token == "test-bearer-token"

        step = PydanticAILLMStep(model="anthropic:claude-sonnet-5")
        agent = step._build_agent()
        assert agent is not None

    def test_profile_on_disk_resolves_and_builds_agent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)

        configs_dir = tmp_path / "configs"
        configs_dir.mkdir()
        (tmp_path / "active_config").write_text("ant-cli-profile", encoding="utf-8")
        profile_data = {
            "authentication": {
                "type": "user_oauth",
                "access_token": "oauth-token-test",
                "refresh_token": "refresh-test",
            }
        }
        (configs_dir / "ant-cli-profile.json").write_text(json.dumps(profile_data), encoding="utf-8")

        monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path))

        ok, err, client = resolve_anthropic_credentials()
        assert ok is True
        assert err is None
        assert client is not None
        assert getattr(client, "credentials", None) is not None

        step = PydanticAILLMStep(model="anthropic:claude-sonnet-5")
        agent = step._build_agent()
        assert agent is not None

    def test_corrupted_profile_reports_clean_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)

        configs_dir = tmp_path / "configs"
        configs_dir.mkdir()
        (tmp_path / "active_config").write_text("bad-profile", encoding="utf-8")
        # Missing 'authentication' object
        (configs_dir / "bad-profile.json").write_text(json.dumps({"invalid": True}), encoding="utf-8")

        monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path))

        ok, err, _client = resolve_anthropic_credentials()
        assert ok is False
        assert err is not None
        assert "Anthropic configuration error" in err
        assert "ant auth login" in err

        step = PydanticAILLMStep(model="anthropic:claude-sonnet-5")
        with pytest.raises(RuntimeError) as excinfo:
            step._build_agent()
        assert "Anthropic configuration error" in str(excinfo.value)

    def test_anthropic_ignores_ambient_env_base_url(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """PR #816 review: AsyncAnthropic is built with explicit base_url so env cannot redirect."""
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "test-bearer-token")
        monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:18799")

        ok, err, client = resolve_anthropic_credentials()
        assert ok is True
        assert err is None
        assert client is not None
        assert str(client.base_url).rstrip("/") == "https://api.anthropic.com"

        agent = PydanticAILLMStep(model="anthropic:claude-sonnet-5")._build_agent()
        assert str(agent.model.provider.client.base_url).rstrip("/") == "https://api.anthropic.com"

    def test_anthropic_explicit_base_url_overrides_default_not_ambient_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:18799")

        agent = PydanticAILLMStep(
            model="anthropic:claude-sonnet-5",
            base_url="http://127.0.0.1:19999",
        )._build_agent()
        assert str(agent.model.provider.client.base_url).rstrip("/") == "http://127.0.0.1:19999"

    def test_missing_anthropic_credentials_error_omits_requires(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """PR #816 review: error text must not read 'requires missing Anthropic credentials'."""
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
        monkeypatch.delenv("ANTHROPIC_PROFILE", raising=False)
        monkeypatch.delenv("ANTHROPIC_CONFIG_DIR", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))

        step = PydanticAILLMStep(model="anthropic:claude-sonnet-5")
        with pytest.raises(RuntimeError) as excinfo:
            step._build_agent()
        msg = str(excinfo.value)
        assert "missing Anthropic credentials" in msg
        assert "requires missing" not in msg
        assert ".." not in msg

    def test_describe_anthropic_credential_never_exposes_secret(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret-value")
        ok, _err, client = resolve_anthropic_credentials()
        assert ok and client is not None
        assert describe_anthropic_credential(client) == "api_key"
        assert "sk-ant-secret-value" not in describe_anthropic_credential(client)

        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "bearer-secret-xyz")
        ok, _err, client = resolve_anthropic_credentials()
        assert ok and client is not None
        assert describe_anthropic_credential(client) == "auth_token"
        assert "bearer-secret-xyz" not in describe_anthropic_credential(client)

        monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
        configs_dir = tmp_path / "configs"
        configs_dir.mkdir()
        (tmp_path / "active_config").write_text("work-profile", encoding="utf-8")
        (configs_dir / "work-profile.json").write_text(
            json.dumps(
                {
                    "authentication": {
                        "type": "user_oauth",
                        "access_token": "oauth-secret-xyz",
                        "refresh_token": "refresh-secret-xyz",
                    }
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path))
        ok, _err, client = resolve_anthropic_credentials()
        assert ok and client is not None
        assert describe_anthropic_credential(client) == "profile:work-profile"
        assert "oauth-secret-xyz" not in describe_anthropic_credential(client)

    def test_credential_source_env_and_api_key_refuse_disk_profile(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        configs_dir = tmp_path / "configs"
        configs_dir.mkdir()
        (tmp_path / "active_config").write_text("work", encoding="utf-8")
        (configs_dir / "work.json").write_text(
            json.dumps({"authentication": {"type": "user_oauth", "access_token": "tok"}}),
            encoding="utf-8",
        )
        monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path))

        # env disallows on-disk profile fallback when no env token/key is set
        ok_env, err_env, _ = resolve_anthropic_credentials(credential_source="env")
        assert ok_env is False
        assert err_env is not None and "credential_source = 'env'" in err_env

        # env accepts ANTHROPIC_AUTH_TOKEN even when disk profile exists
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "env-bearer-token")
        ok_env_tok, _, client_env_tok = resolve_anthropic_credentials(credential_source="env")
        assert ok_env_tok and client_env_tok is not None
        assert describe_anthropic_credential(client_env_tok) == "auth_token"

        # api_key rejects ANTHROPIC_AUTH_TOKEN and requires ANTHROPIC_API_KEY
        ok_api, err_api, _ = resolve_anthropic_credentials(credential_source="api_key")
        assert ok_api is False
        assert err_api is not None and "ANTHROPIC_API_KEY" in err_api

        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-explicit-key")
        ok_api_set, _, client_api = resolve_anthropic_credentials(credential_source="api_key")
        assert ok_api_set and client_api is not None
        assert describe_anthropic_credential(client_api) == "api_key"


class TestLLMStepProtocol:
    def test_mock_satisfies_protocol(self) -> None:
        step = MockLLMStep(LLMJudgment(outcome="yes", confidence=1.0, reasoning=""))
        # runtime_checkable Protocol confirms structural conformance.
        assert isinstance(step, LLMStep)

    def test_pydantic_ai_satisfies_protocol(self) -> None:
        step = PydanticAILLMStep()
        assert isinstance(step, LLMStep)

    def test_arbitrary_class_without_evaluate_does_not_satisfy(self) -> None:
        class NotAnLLMStep:
            pass

        assert not isinstance(NotAnLLMStep(), LLMStep)
