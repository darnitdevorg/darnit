"""``LLMStep`` Protocol and default Pydantic AI implementation.

RFC-0001 Stage 1. See specs/025-rfc0001-stage1/research.md section R6.

The Protocol makes the LLM SDK swappable at code time; the default
``PydanticAILLMStep`` implementation uses ``pydantic-ai-slim[anthropic,openai]``
(a required runtime dependency, per Q3 clarification; OpenAI added by #764). Tests inject
``MockLLMStep`` to avoid live API calls.

Slice A: Protocol + Mock only. ``PydanticAILLMStep.evaluate`` raises
``NotImplementedError`` until Slice D (T047) wires the real Agent call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel


class ConsultationRequest(BaseModel):
    """Input to an ``LLMStep``. See data-model.md section 8."""

    control_id: str
    prompt: str
    files_to_include: list[Path] = []
    max_tokens: int = 4096
    response_schema: dict[str, Any] | None = None
    # PR #365 review fix: the sieve builtin llm_eval handler emits these
    # alongside the prompt so the LLM sees the evidence gathered by prior
    # passes plus any hints the control author wrote. Prior driver code
    # dropped these fields on the floor; the LLM ran the prompt with no
    # supporting context. Optional so non-sieve callers stay unaffected.
    gathered_evidence: dict[str, Any] = {}
    file_contents: dict[str, str] = {}
    analysis_hints: list[str] = []
    confidence_threshold: float | None = None


class LLMJudgment(BaseModel):
    """Output of an ``LLMStep``. See data-model.md section 8.

    Note ``confidence`` is a float in ``[0.0, 1.0]`` but is NEVER a
    decision input at Check phase (Constitution II + RFC-0001). It exists
    only for evidence provenance and Collect-phase presentation filtering.
    """

    outcome: Literal["yes", "no", "inconclusive"]
    confidence: float
    reasoning: str
    raw_response: dict[str, Any] = {}
    # Feature 041: verbatim excerpts of the content the model was given. A
    # positive judgment without them, or citing text that is not there,
    # produces no PASS candidate.
    cited_evidence: list[str] = []
    # Filled in by the LLM step from its provider, not by the model.
    model: str = ""
    model_version: str = ""


# Providers the default step supports, and the environment variable that holds
# each one's API key (#764). The model string is ``<provider>:<model name>``.
PROVIDER_API_KEY_ENV: dict[str, str] = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
}


def model_provider(model: str) -> str:
    """The provider part of a ``<provider>:<model name>`` string."""
    return model.partition(":")[0]


def api_key_env(model: str) -> str | None:
    """The environment variable holding the API key for ``model``, or None for an unsupported provider."""
    return PROVIDER_API_KEY_ENV.get(model_provider(model))


@runtime_checkable
class LLMStep(Protocol):
    """Contract for invoking an LLM with structured output and validation.

    Any implementation satisfying this Protocol (Pydantic AI default,
    LangChain, hand-roll, mock-for-tests) can be injected into the
    strategy runner. The runner code MUST NOT import a specific LLM SDK;
    the coupling belongs behind this seam.
    """

    async def evaluate(self, request: ConsultationRequest) -> LLMJudgment: ...


class PydanticAILLMStep:
    """Default ``LLMStep`` implementation using ``pydantic-ai-slim``.

    Constructs a ``pydantic_ai.Agent`` on demand (first ``evaluate()`` call)
    and caches it per-instance. ``model`` is ``<provider>:<model name>`` with
    a provider from ``PROVIDER_API_KEY_ENV`` (``anthropic`` or ``openai``).
    Requires a resolved credential for that provider (``ANTHROPIC_API_KEY``,
    ``ANTHROPIC_AUTH_TOKEN``, ``ANTHROPIC_PROFILE``, or the workload-identity
    chain for Anthropic, ``OPENAI_API_KEY`` for OpenAI; #815) at ``evaluate()``
    time; construction does NOT require credentials so tests and CI can
    instantiate freely without credentials.

    Feature 025 T047. The Protocol makes this SDK swappable at code time
    (one file); this class is the shipping default, not a mandatory type.
    """

    def __init__(self, model: str = "anthropic:claude-sonnet-5") -> None:
        self.model = model
        self._agent: Any = None  # lazily constructed on first evaluate()

    def credentials_available(self) -> bool:
        """Whether a credential resolved for this model's provider.

        The Anthropic SDK resolves credentials itself -- ``ANTHROPIC_API_KEY``,
        ``ANTHROPIC_AUTH_TOKEN``, ``ANTHROPIC_PROFILE``, or the workload-identity
        chain via ``anthropic.lib.credentials.default_credentials`` -- so the
        check is on resolved credentials, not on one env var. Someone signed in
        with the ``ant`` CLI (``ant auth login``) has none of those env vars set
        and is still a valid operator (#815). OpenAI keeps its env-var check for
        now.

        Read-only, no network: constructing the resolver does not call out.
        """
        import os

        provider_name = model_provider(self.model)
        if provider_name == "anthropic":
            from anthropic.lib.credentials import default_credentials

            # ``default_credentials()`` returns ``None`` when step 2a owns the
            # credential: ``ANTHROPIC_API_KEY`` is set in the env and the base
            # client sends the key itself. Otherwise it returns a
            # ``CredentialResult`` when a token / profile / WIF credential
            # resolved (#815). Either way the provider can authenticate.
            resolved = default_credentials()
            return resolved is not None or bool(os.environ.get("ANTHROPIC_API_KEY"))
        env_var = api_key_env(self.model)
        return env_var is not None and bool(os.environ.get(env_var))

    def missing_credential_error(self) -> str | None:
        """The fail-fast error for a model with no resolved credential, else None.

        None means "a credential resolved, or the provider is not one this
        step supports"; unsupported providers are reported by the caller via
        ``PROVIDER_API_KEY_ENV``.
        """
        if model_provider(self.model) not in PROVIDER_API_KEY_ENV:
            return None
        if self.credentials_available():
            return None
        if model_provider(self.model) == "anthropic":
            return (
                "missing Anthropic credentials: set ANTHROPIC_API_KEY, or authenticate via "
                "ANTHROPIC_AUTH_TOKEN / ANTHROPIC_PROFILE (e.g. `ant auth login`); "
                "no credential resolved for llm provider 'anthropic'"
            )
        env_var = api_key_env(self.model)
        return f"missing {env_var} environment variable (llm provider {model_provider(self.model)!r})"

    def _build_agent(self) -> Any:
        """Lazily construct the pydantic_ai.Agent. Raises a clear error if
        no credential resolved for the model."""
        if model_provider(self.model) not in PROVIDER_API_KEY_ENV:
            raise RuntimeError(
                f"PydanticAILLMStep does not support model {self.model!r}: the provider "
                f"must be one of {', '.join(sorted(PROVIDER_API_KEY_ENV))}."
            )
        if not self.credentials_available():
            env_var = api_key_env(self.model)
            raise RuntimeError(
                f"PydanticAILLMStep.evaluate requires {env_var} in the environment "
                f"for provider {model_provider(self.model)!r}. Inject a MockLLMStep "
                "in tests, or set the credential for interactive use."
            )
        if model_provider(self.model) == "anthropic":
            # Build the agent on an Anthropic model whose provider carries our
            # own AsyncAnthropic client, so the SDK's credential chain
            # (ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN / ANTHROPIC_PROFILE /
            # workload identity) is what authenticates (#815). With no client
            # pydantic-ai would require ANTHROPIC_API_KEY itself.
            from anthropic import AsyncAnthropic
            from pydantic_ai.models.anthropic import AnthropicModel
            from pydantic_ai.providers.anthropic import AnthropicProvider

            agent_model = AnthropicModel(
                self.model.partition(":")[2],
                provider=AnthropicProvider(anthropic_client=AsyncAnthropic()),
            )
        else:
            agent_model = self.model
        from pydantic_ai import Agent

        return Agent(
            model=agent_model,
            output_type=LLMJudgment,
            system_prompt=(
                "You are a compliance-audit assistant. Return a JSON judgment "
                "matching the LLMJudgment schema. Outcomes: 'yes' (evidence "
                "supports the claim), 'no' (evidence contradicts it), "
                "'inconclusive' (insufficient evidence). Include reasoning "
                "citing the specific evidence you saw, and put each passage "
                "you rely on in cited_evidence, copied verbatim from the "
                "file contents given to you; a 'yes' without verbatim "
                "excerpts is discarded. Leave model and model_version empty. "
                "Confidence is your self-reported certainty (0.0-1.0); do "
                "NOT inflate it."
            ),
        )

    async def evaluate(self, request: ConsultationRequest) -> LLMJudgment:
        if self._agent is None:
            self._agent = self._build_agent()

        # Assemble the user prompt from the request. Include file contents
        # if provided; cap each at 10K chars to bound context usage.
        parts: list[str] = [f"Control: {request.control_id}", "", request.prompt]
        if request.analysis_hints:
            parts.extend(["", "Analysis hints:", *[f"- {h}" for h in request.analysis_hints]])
        if request.gathered_evidence:
            parts.extend(["", "Evidence from prior passes:"])
            for k, v in request.gathered_evidence.items():
                parts.append(f"- {k}: {v}")
        # File contents pre-read by the sieve (per-file 10K cap already applied).
        for name, content in request.file_contents.items():
            parts.extend(["", f"--- {name} ---", content])
        # File paths the caller wants the LLM to read directly. Cap at 5 and
        # 10K chars per file.
        for path in request.files_to_include[:5]:
            try:
                content = path.read_text(encoding="utf-8", errors="ignore")[:10000]
                parts.extend(["", f"--- {path.name} ---", content])
            except OSError:
                continue
        user_prompt = "\n".join(parts)

        result = await self._agent.run(user_prompt)
        # pydantic_ai returns a RunResult whose `.output` is the structured
        # output cast to LLMJudgment; the provider, not the model, says which
        # model answered.
        response = getattr(result, "response", None)
        model_version = getattr(response, "model_name", None) or self.model.partition(":")[2] or self.model
        return result.output.model_copy(update={"model": self.model, "model_version": model_version})


class MockLLMStep:
    """Test helper: returns a caller-configured ``LLMJudgment`` on every call.

    Placed alongside ``LLMStep`` (rather than in a test-only module) so
    consuming tests import it via ``from darnit.core.llm_step import MockLLMStep``.
    Fine to have in production code -- this is a first-class fake, not a
    hidden test hook.
    """

    def __init__(self, judgment: LLMJudgment) -> None:
        self._judgment = judgment
        self.calls: list[ConsultationRequest] = []

    async def evaluate(self, request: ConsultationRequest) -> LLMJudgment:
        self.calls.append(request)
        return self._judgment
