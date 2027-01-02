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

#: At most this many files' contents go to one model consultation (#485).
CONSULTATION_MAX_FILES = 5
#: Each file's text is cut to this many characters (#485).
CONSULTATION_MAX_CHARS = 10_000


def bound_file_text(text: str) -> tuple[str, int | None]:
    """Cut ``text`` to :data:`CONSULTATION_MAX_CHARS` (#485).

    Returns the cut text and, when it was cut, the original length in
    characters. Only the file's own text is returned: citations are checked
    against it, so darnit's :func:`truncation_marker` is never part of it.
    """
    if len(text) <= CONSULTATION_MAX_CHARS:
        return text, None
    return text[:CONSULTATION_MAX_CHARS], len(text)


def truncation_marker(total: int) -> str:
    """What is shown after the cut text of a file that has ``total`` characters (#485)."""
    return f"[darnit: file truncated here; the first {CONSULTATION_MAX_CHARS:,} of {total:,} characters are shown]"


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
    #: Files in ``file_contents`` that were cut, mapped to their full length (#485).
    truncated_files: dict[str, int] = {}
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
    endpoint: str = ""


# Providers the default step supports, and the environment variable that holds
# each one's API key (#764). The model string is ``<provider>:<model name>``.
PROVIDER_API_KEY_ENV: dict[str, str] = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
}

HOSTED_DEFAULT_BASE_URL: dict[str, str] = {
    "anthropic": "https://api.anthropic.com",
    "openai": "https://api.openai.com/v1",
}


def model_provider(model: str) -> str:
    """The provider part of a ``<provider>:<model name>`` string."""
    return model.partition(":")[0]


def api_key_env(model: str) -> str | None:
    """The environment variable holding the API key for ``model``, or None for an unsupported provider."""
    return PROVIDER_API_KEY_ENV.get(model_provider(model))


def format_endpoint_host(endpoint: str) -> str:
    """Return ``hostname[:port]`` from an endpoint URL or host string, preserving IPv6 brackets."""
    from urllib.parse import urlsplit

    if not endpoint:
        return ""
    try:
        parsed = urlsplit(endpoint if "://" in endpoint else f"http://{endpoint}")
        host = parsed.hostname or ""
        port_str = f":{parsed.port}" if parsed.port is not None else ""
    except ValueError:
        return endpoint.split("?", 1)[0].split("#", 1)[0]
    if not host:
        return endpoint.split("?", 1)[0].split("#", 1)[0]
    formatted_host = f"[{host}]" if ":" in host else host
    return f"{formatted_host}{port_str}"


def endpoint_kind(endpoint: str) -> str:
    """Return 'local' or 'hosted' for an endpoint URL or hostname.

    Local endpoints include loopback addresses, RFC-1918 private subnets,
    and 'localhost'. All other endpoints are classified as hosted.
    """
    import ipaddress
    from urllib.parse import urlsplit

    if not endpoint:
        return "hosted"
    try:
        parsed = urlsplit(endpoint if "://" in endpoint else f"http://{endpoint}")
        host = parsed.hostname or ""
    except ValueError:
        return "hosted"
    if host.lower() in ("localhost", "127.0.0.1", "::1"):
        return "local"
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback or ip.is_private:
            return "local"
    except ValueError:
        pass
    return "hosted"


def describe_anthropic_credential(client: Any) -> str:
    """Return a non-secret label naming which Anthropic credential resolved.

    Returns ``"api_key"``, ``"auth_token"``, ``"profile:<name>"``,
    ``"workload_identity"``, or ``"none"``. Never exposes secret values.
    """
    if getattr(client, "api_key", None):
        return "api_key"
    if getattr(client, "auth_token", None):
        return "auth_token"
    creds = getattr(client, "credentials", None)
    if creds is not None:
        profile = getattr(creds, "profile", None)
        if isinstance(profile, str) and profile:
            return f"profile:{profile}"
        return "workload_identity"
    return "none"


def resolve_anthropic_credentials(
    base_url: str | None = None,
    credential_source: Literal["auto", "env", "api_key"] = "auto",
) -> tuple[bool, str | None, Any | None]:
    """Check whether Anthropic credentials resolve via the SDK credential chain.

    Checks, in order (per the Anthropic SDK credential chain when ``credential_source="auto"``):
    1. Static env vars: ``ANTHROPIC_API_KEY``, ``ANTHROPIC_AUTH_TOKEN``
    2. Explicit profile: ``ANTHROPIC_PROFILE``
    3. Workload identity federation: ``ANTHROPIC_FEDERATION_RULE_ID``, etc.
    4. Active on-disk profile under ``~/.config/anthropic/credentials/`` or ``ANTHROPIC_CONFIG_DIR``.

    When ``credential_source="env"``, only environment credentials
    (``ANTHROPIC_API_KEY``, ``ANTHROPIC_AUTH_TOKEN``, or WIF env vars) are
    accepted; on-disk profiles are refused so shared/CI machines never fall back
    to an unselected disk profile. When ``credential_source="api_key"``, only
    ``ANTHROPIC_API_KEY`` is accepted.

    Always constructs ``AsyncAnthropic`` with an explicit ``base_url``
    (``base_url`` or ``HOSTED_DEFAULT_BASE_URL["anthropic"]``) so ambient
    ``ANTHROPIC_BASE_URL`` in the environment cannot redirect requests.
    Does NOT make any network/API calls; resolves credentials synchronously in <2ms.

    Returns:
        tuple of (has_credentials: bool, error_message: str | None, client: AsyncAnthropic | None)
    """
    import os

    try:
        import anthropic
    except ImportError:
        return False, "anthropic module is not installed", None

    effective_base_url = base_url or HOSTED_DEFAULT_BASE_URL["anthropic"]

    if credential_source == "api_key":
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            return (
                False,
                "missing ANTHROPIC_API_KEY environment variable (required by llm.credential_source = 'api_key')",
                None,
            )
        try:
            client = anthropic.AsyncAnthropic(api_key=api_key, base_url=effective_base_url)
        except Exception as exc:
            return False, f"failed to initialize Anthropic client: {exc}", None
        return True, None, client

    if credential_source == "env":
        if api_key := os.environ.get("ANTHROPIC_API_KEY"):
            try:
                client = anthropic.AsyncAnthropic(api_key=api_key, base_url=effective_base_url)
            except Exception as exc:
                return False, f"failed to initialize Anthropic client: {exc}", None
            return True, None, client
        if auth_token := os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            try:
                client = anthropic.AsyncAnthropic(auth_token=auth_token, base_url=effective_base_url)
            except Exception as exc:
                return False, f"failed to initialize Anthropic client: {exc}", None
            return True, None, client
        if not os.environ.get("ANTHROPIC_FEDERATION_RULE_ID"):
            return (
                False,
                "missing Anthropic environment credentials (set ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN; "
                "on-disk profiles are disallowed by llm.credential_source = 'env')",
                None,
            )

    try:
        client = anthropic.AsyncAnthropic(base_url=effective_base_url)
    except (anthropic.CredentialsError, anthropic.AnthropicError) as exc:
        detail = str(exc).rstrip(".")
        return (
            False,
            f"Anthropic configuration error: {detail}. Run 'ant auth login' to refresh your profile or set ANTHROPIC_API_KEY.",
            None,
        )
    except Exception as exc:
        return False, f"failed to initialize Anthropic client: {exc}", None

    kind = describe_anthropic_credential(client)
    if kind == "none":
        return (
            False,
            "missing Anthropic credentials (set ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, or log in with 'ant auth login')",
            client,
        )
    if credential_source == "env" and kind.startswith("profile:"):
        return (
            False,
            f"on-disk Anthropic profile '{kind.removeprefix('profile:')}' is disallowed by llm.credential_source = 'env' "
            "(set ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN)",
            None,
        )

    return True, None, client


@runtime_checkable
class LLMStep(Protocol):
    """Contract for invoking an LLM with structured output and validation.

    Any implementation satisfying this Protocol (Pydantic AI default,
    LangChain, hand-roll, mock-for-tests) can be injected into the
    strategy runner. The runner code MUST NOT import a specific LLM SDK;
    the coupling belongs behind this seam.
    """

    async def evaluate(self, request: ConsultationRequest) -> LLMJudgment: ...


def validate_base_url(url: str, *, label: str = "base_url") -> str:
    """Validate an LLM endpoint base URL.

    Enforces http:// or https:// scheme, valid URL parsing (including port),
    no embedded credentials, and a non-empty hostname.
    """
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError(f"{label} {url!r} must start with http:// or https://")

    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(url)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"{label} is invalid: {exc}") from exc
    if parsed.username or parsed.password:
        raise ValueError(
            f"{label} must not contain credentials (username or password); API keys belong in the environment"
        )
    if not parsed.hostname:
        raise ValueError(f"{label} {url!r} must include a hostname")
    return url


class PydanticAILLMStep:
    """Default ``LLMStep`` implementation using ``pydantic-ai-slim``.

    Constructs a ``pydantic_ai.Agent`` on demand (first ``evaluate()`` call)
    and caches it per-instance. ``model`` is ``<provider>:<model name>`` with
    a provider from ``PROVIDER_API_KEY_ENV`` (``anthropic`` or ``openai``).
    Requires credentials at call time (for ``anthropic``, resolved via the SDK
    credential chain; for ``openai``, ``OPENAI_API_KEY`` in the environment);
    construction does NOT require credentials so tests and CI can instantiate
    freely without credentials.

    Feature 025 T047. The Protocol makes this SDK swappable at code time
    (one file); this class is the shipping default, not a mandatory type.
    """

    def __init__(
        self,
        model: str = "anthropic:claude-sonnet-5",
        base_url: str | None = None,
        credential_source: Literal["auto", "env", "api_key"] = "auto",
    ) -> None:
        self.model = model
        self.base_url = validate_base_url(base_url) if base_url else base_url
        self.credential_source: Literal["auto", "env", "api_key"] = credential_source
        self._agent: Any = None  # lazily constructed on first evaluate()

    @property
    def effective_endpoint(self) -> str:
        if self.base_url:
            return self.base_url
        provider_name = model_provider(self.model)
        return HOSTED_DEFAULT_BASE_URL.get(provider_name, "")

    def _build_agent(self) -> Any:
        """Lazily construct the pydantic_ai.Agent. Raises a clear error if
        the LLM SDK's env credentials are missing."""
        import os

        provider_name = model_provider(self.model)
        if provider_name not in PROVIDER_API_KEY_ENV:
            raise RuntimeError(
                f"PydanticAILLMStep does not support model {self.model!r}: the provider "
                f"must be one of {', '.join(sorted(PROVIDER_API_KEY_ENV))}."
            )

        effective_base_url = self.effective_endpoint
        model_name = self.model.partition(":")[2] or self.model
        agent_model: Any

        if provider_name == "openai":
            env_var = api_key_env(self.model)
            api_key = os.environ.get(env_var) if env_var else None
            if not self.base_url and not api_key:
                raise RuntimeError(
                    f"PydanticAILLMStep.evaluate requires {env_var} in the environment "
                    f"for provider {provider_name!r}. Inject a MockLLMStep "
                    "in tests, or set the env var for interactive use."
                )
            from pydantic_ai.providers.openai import OpenAIProvider

            provider = OpenAIProvider(
                base_url=effective_base_url,
                api_key=api_key or "not-needed",
            )
            if not self.base_url:
                from pydantic_ai.models.openai import OpenAIResponsesModel

                agent_model = OpenAIResponsesModel(model_name, provider=provider)
            else:
                from pydantic_ai.models.openai import OpenAIChatModel

                agent_model = OpenAIChatModel(model_name, provider=provider)
        elif provider_name == "anthropic":
            ok, err_msg, client = resolve_anthropic_credentials(
                base_url=effective_base_url,
                credential_source=self.credential_source,
            )
            if not ok or client is None:
                if not self.base_url:
                    detail = (err_msg or "missing Anthropic credentials").rstrip(".")
                    raise RuntimeError(
                        f"PydanticAILLMStep.evaluate: {detail}. "
                        "Inject a MockLLMStep in tests, or set credentials for interactive use."
                    )
                import anthropic

                client = anthropic.AsyncAnthropic(base_url=effective_base_url, api_key="not-needed")
            from pydantic_ai.models.anthropic import AnthropicModel
            from pydantic_ai.providers.anthropic import AnthropicProvider

            anthropic_provider = AnthropicProvider(anthropic_client=client)
            agent_model = AnthropicModel(model_name, provider=anthropic_provider)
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
        # if provided; each is cut to CONSULTATION_MAX_CHARS, with a marker.
        parts: list[str] = [f"Control: {request.control_id}", "", request.prompt]
        if request.analysis_hints:
            parts.extend(["", "Analysis hints:", *[f"- {h}" for h in request.analysis_hints]])
        if request.gathered_evidence:
            parts.extend(["", "Evidence from prior passes:"])
            for k, v in request.gathered_evidence.items():
                parts.append(f"- {k}: {v}")
        # File contents pre-read by the sieve (already bounded); a cut file is
        # followed by a marker that is not part of its content.
        for name, content in request.file_contents.items():
            parts.extend(["", f"--- {name} ---", content])
            if name in request.truncated_files:
                parts.extend(["", truncation_marker(request.truncated_files[name])])
        # File paths the caller wants the LLM to read directly, bounded the same way.
        for path in request.files_to_include[:CONSULTATION_MAX_FILES]:
            try:
                content, total = bound_file_text(path.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
            parts.extend(["", f"--- {path.name} ---", content])
            if total is not None:
                parts.extend(["", truncation_marker(total)])
        user_prompt = "\n".join(parts)

        result = await self._agent.run(user_prompt)
        # pydantic_ai returns a RunResult whose `.output` is the structured
        # output cast to LLMJudgment; the provider, not the model, says which
        # model answered.
        response = getattr(result, "response", None)
        model_version = getattr(response, "model_name", None) or self.model.partition(":")[2] or self.model
        return result.output.model_copy(
            update={
                "model": self.model,
                "model_version": model_version,
                "endpoint": self.effective_endpoint,
            }
        )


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
