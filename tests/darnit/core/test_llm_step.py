"""Tests for darnit.core.llm_step (feature 025 T008).

Covers the Protocol shape, MockLLMStep behavior, and PydanticAILLMStep
construction (deferred evaluation).
"""

from __future__ import annotations

import asyncio

import pytest

from darnit.core.llm_step import (
    ConsultationRequest,
    LLMJudgment,
    LLMStep,
    MockLLMStep,
    PydanticAILLMStep,
    api_key_env,
    truncation_marker,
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


class TestTruncationMarker:
    """#485: the model is told a file was cut, without the marker joining its content."""

    def test_prompt_marks_cut_files_only(self, tmp_path) -> None:
        prompts: list[str] = []

        class _Result:
            output = LLMJudgment(outcome="inconclusive", confidence=0.0, reasoning="r")
            response = None

        class _Agent:
            async def run(self, prompt: str) -> _Result:
                prompts.append(prompt)
                return _Result()

        direct = tmp_path / "direct.txt"
        direct.write_text("d" * 15_000)
        step = PydanticAILLMStep()
        step._agent = _Agent()

        _run(
            step.evaluate(
                ConsultationRequest(
                    control_id="X",
                    prompt="Q",
                    file_contents={"cut.md": "the cut text", "whole.md": "all of it"},
                    truncated_files={"cut.md": 20_000},
                    files_to_include=[direct],
                )
            )
        )

        [prompt] = prompts
        assert "\n".join(["--- cut.md ---", "the cut text", "", truncation_marker(20_000)]) in prompt
        assert "\n".join(["d" * 10_000, "", truncation_marker(15_000)]) in prompt
        assert prompt.count("[darnit: file truncated here") == 2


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

    def test_openai_with_base_url_does_not_need_api_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        step = PydanticAILLMStep(model="openai:qwen2.5-coder:1.5b", base_url="http://127.0.0.1:11434/v1")
        agent = step._build_agent()
        assert agent is not None

    def test_openai_judgment_records_endpoint(self) -> None:
        class _Response:
            model_name = "qwen2.5-coder:1.5b"

        class _Result:
            output = LLMJudgment(outcome="no", confidence=0.4, reasoning="r")
            response = _Response()

        class _Agent:
            async def run(self, prompt: str) -> _Result:
                return _Result()

        step = PydanticAILLMStep(model="openai:qwen2.5-coder:1.5b", base_url="http://127.0.0.1:11434/v1")
        step._agent = _Agent()

        judgment = _run(step.evaluate(ConsultationRequest(control_id="X", prompt="Q")))

        assert judgment.model == "openai:qwen2.5-coder:1.5b"
        assert judgment.endpoint == "http://127.0.0.1:11434/v1"

    def test_endpoint_kind_classification(self) -> None:
        from darnit.core.llm_step import endpoint_kind

        assert endpoint_kind("http://127.0.0.1:11434/v1") == "local"
        assert endpoint_kind("http://localhost:11434") == "local"
        assert endpoint_kind("http://192.168.1.10:8000") == "local"
        assert endpoint_kind("http://10.0.0.5:11434") == "local"
        assert endpoint_kind("https://api.openai.com/v1") == "hosted"
        assert endpoint_kind("api.anthropic.com") == "hosted"
        assert endpoint_kind("") == "hosted"

    def test_base_url_with_credentials_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="base_url must not contain credentials"):
            PydanticAILLMStep(base_url="http://user:pass@127.0.0.1:11434")

    @pytest.mark.parametrize(
        ("bad_url", "expected_msg"),
        [
            ("ftp://example.com", "must start with http:// or https://"),
            ("invalid-url", "must start with http:// or https://"),
            ("http://", "must include a hostname"),
            ("http://127.0.0.1:notaport/v1", "is invalid"),
            ("http://127.0.0.1:99999/v1", "is invalid"),
            ("http://user:pass@127.0.0.1:11434", "must not contain credentials"),
        ],
    )
    def test_validate_base_url_and_callers_reject_invalid_urls(
        self, bad_url: str, expected_msg: str
    ) -> None:
        from darnit.config.operator.schema import LlmSettings
        from darnit.core.llm_step import validate_base_url

        with pytest.raises(ValueError, match=expected_msg):
            validate_base_url(bad_url)
        with pytest.raises(ValueError, match=expected_msg):
            PydanticAILLMStep(base_url=bad_url)
        with pytest.raises(ValueError, match=expected_msg):
            LlmSettings(base_url=bad_url)

    def test_explicit_provider_ignores_ambient_env_base_url(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "test-key")
        monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:18799/v1")
        step = PydanticAILLMStep(model="openai:gpt-5")
        agent = step._build_agent()
        provider = agent.model.provider
        client = provider.client
        assert str(client.base_url).rstrip("/") == "https://api.openai.com/v1"
        assert step.effective_endpoint == "https://api.openai.com/v1"

    def test_effective_endpoint_defaults_to_hosted(self) -> None:
        step_anthropic = PydanticAILLMStep(model="anthropic:claude-sonnet-5")
        assert step_anthropic.effective_endpoint == "https://api.anthropic.com"

        step_openai = PydanticAILLMStep(model="openai:gpt-5")
        assert step_openai.effective_endpoint == "https://api.openai.com/v1"

    def test_hosted_openai_uses_responses_api_and_base_url_uses_chat_completions(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel

        monkeypatch.setenv("OPENAI_API_KEY", "test-key")

        # Hosted OpenAI (no base_url) preserves Responses API regardless of model name
        hosted_41 = PydanticAILLMStep(model="openai:gpt-4.1")._build_agent()
        hosted_5 = PydanticAILLMStep(model="openai:gpt-5")._build_agent()
        assert isinstance(hosted_41.model, OpenAIResponsesModel)
        assert isinstance(hosted_5.model, OpenAIResponsesModel)

        # Configured base_url always uses OpenAI Chat Completions regardless of model name
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        local_qwen = PydanticAILLMStep(
            model="openai:qwen2.5-coder:1.5b", base_url="http://127.0.0.1:11434/v1"
        )._build_agent()
        local_gpt5 = PydanticAILLMStep(
            model="openai:gpt-5", base_url="http://127.0.0.1:11434/v1"
        )._build_agent()
        assert isinstance(local_qwen.model, OpenAIChatModel)
        assert isinstance(local_gpt5.model, OpenAIChatModel)

    def test_ipv6_endpoint_host_and_kind(self) -> None:
        from darnit.core.llm_step import endpoint_kind, format_endpoint_host

        host = format_endpoint_host("http://[::1]:11434/v1")
        assert host == "[::1]:11434"
        assert endpoint_kind(host) == "local"
        assert endpoint_kind("::1:11434") == "hosted"  # unbracketed invalid host degrades safely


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
