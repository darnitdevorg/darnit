"""HarnessRun driver: end-to-end audit with in-band LLM dispatch.

Feature 026 T009-T015 + T023. Consumes the same sieve entry points MCP does
(`run_sieve_audit(stop_on_llm=True)` + `SieveOrchestrator.verify_with_llm_response`)
and adds a driver that dispatches LLM steps itself via the injected `LLMStep`.

Per research.md R1: TWO-PASS approach preserves sieve purity. Initial pass
returns PENDING (llm_judgment) results; the driver dispatches those through the LLM step
and feeds each response back into the orchestrator for a final result.
"""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from darnit.core.llm_step import (
    PROVIDER_API_KEY_ENV,
    ConsultationRequest,
    LLMJudgment,
    LLMStep,
    PydanticAILLMStep,
    api_key_env,
    model_provider,
)
from darnit.core.logging import get_logger
from darnit.harness.answer_sources import (
    AnswerResolver,
    FileAnswerSource,
    ProjectYamlAnswerSource,
)
from darnit.harness.exit_codes import HarnessExitCode
from darnit.harness.question_resolvers import (
    Answer,
    InteractiveAborted,
    ResolutionTrailEntry,
)
from darnit.harness.report import (
    AnsweredFeedbackEntry,
    HarnessReport,
    HarnessSummary,
    PendingFeedbackEntry,
)
from darnit.sieve.models import LLMConsultationResponse, PassOutcome
from darnit.tools.audit import audit_report_metadata, prepare_audit, run_checks

try:
    from pydantic_ai.exceptions import UnexpectedModelBehavior

    _EVAL_EXCEPTIONS: tuple[type[Exception], ...] = (ValueError, UnexpectedModelBehavior)
except ImportError:  # pragma: no cover
    _EVAL_EXCEPTIONS = (ValueError,)

if TYPE_CHECKING:
    from darnit.config.operator.loader import LoadedOperatorConfig

logger = get_logger("harness")


class HarnessSetupError(Exception):
    """Raised for SETUP_ERROR class failures (missing credentials, bad path,
    unparseable config, unloadable framework).

    The message is user-facing (appears in the stderr exit-summary line).
    """


# Third-party SDK exceptions (httpx, anthropic) can embed credential material
# in their string form -- request URLs with `api_key=...` query params,
# Authorization header values, raw `sk-ant-...` tokens in the exception body.
# Anything derived from `str(exc)` MUST pass through _redact_secrets before
# reaching a log line or the JSON report. RF-4 / CLI-14 depend on this.
_REDACTORS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{6,}"), "[REDACTED_ANTHROPIC_KEY]"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,'\"]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(x-api-key\s*[:=]\s*)[^\s,'\"]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)[^\s,'\"&]+"), r"\1[REDACTED]"),
)


def _redact_secrets(text: str) -> str:
    """Strip common credential material from arbitrary text.

    Applied to third-party exception strings before they land in logs or the
    JSON report. Not a general-purpose scrubber -- targeted at the shapes
    httpx/anthropic errors actually produce.
    """
    for pattern, replacement in _REDACTORS:
        text = pattern.sub(replacement, text)
    return text


@dataclass
class HarnessRun:
    """One end-to-end audit invocation with in-band LLM dispatch.

    Construction is EXPLICIT: the caller passes an already-composed
    ``answer_resolver``. There is no auto-discovery magic in
    ``__post_init__``; the classmethod ``build_default_resolver`` is the
    documented factory for the standard file composition (data-model.md
    section 3). This keeps HarnessRun testable in isolation without
    filesystem dependencies.
    """

    local_path: str
    framework_name: str | None = None
    level: int = 3
    answer_resolver: AnswerResolver = field(default_factory=AnswerResolver)
    llm_step: LLMStep = field(default_factory=PydanticAILLMStep)
    per_call_timeout_s: int = 60
    total_run_timeout_s: int = 15 * 60

    # Feature 027: pluggable active resolvers (interactive terminal, A2A, etc).
    # Runs downstream of the AnswerSource chain. Default empty list preserves
    # feature 026 behavior (batch-only collection). See data-model.md section 7.
    question_resolvers: list[Any] = field(default_factory=list)
    per_resolver_timeout_s: float | None = None

    # Feature 040: operator configuration for this run. None resolves it from
    # the launch options against ``local_path`` when the run starts.
    operator_config: LoadedOperatorConfig | None = None
    # Repository identity the operator named (``--repo``); the basis for the
    # run's trust decision. None leaves the checkout's remotes as a hint only.
    target: str | None = None

    # Counters populated during .run()
    llm_calls_total: int = 0
    llm_provider: str = "anthropic:claude-sonnet-5"
    llm_base_url: str | None = None
    llm_credential: str | None = None

    # ------------------------------------------------------------------
    # Factory for the standard file-based resolver composition (T024)
    # ------------------------------------------------------------------

    @classmethod
    def build_default_resolver(
        cls,
        local_path: str,
        answers_path: str | None = None,
    ) -> AnswerResolver:
        """Compose the default resolver per research.md R3.

        1. ProjectYamlAnswerSource(local_path) -- always added; empty if
           the file is absent.
        2. FileAnswerSource(answers_path) -- if the operator passed
           ``--answers``. Raises AnswerSourceLoadError at construction on
           parse failure; the caller wraps this in HarnessSetupError.

        Later sources OVERRIDE earlier (contract AS-6): ``--answers`` wins.
        """
        resolver = AnswerResolver()
        resolver.add(ProjectYamlAnswerSource(local_path))
        if answers_path:
            resolver.add(FileAnswerSource(answers_path))
        return resolver

    # ------------------------------------------------------------------
    # Factory for QuestionResolver chain (feature 027 T017/T018)
    # ------------------------------------------------------------------

    @classmethod
    def build_default_resolver_chain(
        cls,
        interactive: bool,
        *,
        allow_external_resolvers: bool = False,
    ) -> list[Any]:
        """Compose the CLI's canonical resolver chain.

        Delegates to `darnit.harness.resolver_discovery.build_default_resolver_chain`
        which uses `importlib.metadata` entry-points under group
        `darnit.question_resolvers` (contract QR-14..QR-16).

        - If interactive=True: the `interactive_terminal` resolver is first.
        - Third-party resolvers are included only when
          ``allow_external_resolvers=True`` (PR #367 review fix;
          Constitution Principle IV).
        """
        # Local import so a broken discovery module doesn't crash the driver's
        # module load.
        from darnit.harness.resolver_discovery import build_default_resolver_chain

        return build_default_resolver_chain(
            interactive=interactive,
            allow_external_resolvers=allow_external_resolvers,
        )

    # ------------------------------------------------------------------
    # Startup checks (T010, T011)
    # ------------------------------------------------------------------

    def _check_endpoint_reachable(self, url: str, timeout: float = 2.0) -> str | None:
        """Ping a configured LLM base_url to verify reachability in <2s (SC-002).

        Any HTTP status response (including 401, 404, 405) indicates that the
        server is live and accepting connections. Only network connection
        refusals, timeouts, and host resolution failures report as unreachable.
        """
        import http.client
        import urllib.error
        import urllib.request

        safe_url = _redact_secrets(url.split("?", 1)[0].split("#", 1)[0])
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "darnit-preflight"})
            with urllib.request.urlopen(req, timeout=timeout):
                return None
        except urllib.error.HTTPError:
            return None
        except urllib.error.URLError as exc:
            reason = _redact_secrets(str(exc.reason))
            return f"configured LLM base_url {safe_url!r} is unreachable: {reason}; ensure your model server is running"
        except (http.client.InvalidURL, ValueError, TimeoutError, OSError) as exc:
            reason = _redact_secrets(str(exc))
            return f"configured LLM base_url {safe_url!r} timed out or failed to connect: {reason}; ensure your model server is running"

    def _check_credentials(self) -> str | None:
        """Return None on success or an error message string on failure.

        Fails fast in <2s per SC-002. Two checks (both required):

        1. When base_url is configured (#764):
           Check reachability of the endpoint fast (<2s). Credentials in the
           environment or on disk are optional and missing-credential check is
           skipped.
           When base_url is absent (hosted providers):
           The configured provider's credentials are valid (for ``anthropic``:
           resolved via the SDK credential chain: ``ANTHROPIC_API_KEY``,
           ``ANTHROPIC_AUTH_TOKEN``, or on-disk profile via ``ant auth login``;
           for ``openai``: ``OPENAI_API_KEY``; #764, #815). Runs after the
           operator's ``[llm]`` settings are applied, so it checks the provider
           the run will actually call.
           Does NOT ping the hosted API; a real check would add per-run latency and cost. If the key is invalid,
           the first LLM call surfaces the 401 via R6's INCONCLUSIVE-on-error
           path.

        2. ``pydantic_ai`` module importable. Feature 025 T001 added it as
           a required runtime dep; if the running Python env doesn't have it
           (e.g., ``uv run darnit`` picked up a stale global install rather
           than the workspace's editable install), fail fast with a message
           pointing at ``uv sync`` -- do NOT let the audit run and produce
           a misleading "complete, exit 0" report where every LLM step
           silently degraded to WARN.
        """
        provider = model_provider(self.llm_provider)
        if provider not in PROVIDER_API_KEY_ENV:
            return f"unsupported LLM model {self.llm_provider!r}"
        llm_cfg = self.operator_config.config.llm if self.operator_config else None
        credential_source = (
            self.llm_step.credential_source
            if isinstance(self.llm_step, PydanticAILLMStep)
            else (llm_cfg.credential_source if llm_cfg is not None else "auto")
        )
        if self.llm_base_url:
            reachable_err = self._check_endpoint_reachable(self.llm_base_url)
            if reachable_err:
                return reachable_err
            if provider == "anthropic":
                from darnit.core.llm_step import (
                    describe_anthropic_credential,
                    resolve_anthropic_credentials,
                )

                ok, _err, client = resolve_anthropic_credentials(
                    base_url=self.llm_base_url,
                    credential_source=credential_source,
                )
                if ok and client is not None:
                    self.llm_credential = describe_anthropic_credential(client)
            else:
                env_var = api_key_env(self.llm_provider)
                if env_var and os.environ.get(env_var):
                    self.llm_credential = "api_key"
        elif provider == "anthropic":
            from darnit.core.llm_step import (
                HOSTED_DEFAULT_BASE_URL,
                describe_anthropic_credential,
                resolve_anthropic_credentials,
            )

            base_url = self.llm_step.base_url if isinstance(self.llm_step, PydanticAILLMStep) else None
            effective_base_url = base_url or HOSTED_DEFAULT_BASE_URL["anthropic"]
            ok, err_msg, client = resolve_anthropic_credentials(
                base_url=effective_base_url,
                credential_source=credential_source,
            )
            if not ok:
                return _redact_secrets(f"{err_msg} (llm provider 'anthropic')")
            if client is not None:
                self.llm_credential = describe_anthropic_credential(client)
        else:
            env_var = api_key_env(self.llm_provider)
            if env_var and not os.environ.get(env_var):
                return f"missing {env_var} environment variable (llm provider {provider!r})"
            if env_var:
                self.llm_credential = "api_key"
        # If the default LLM step is PydanticAILLMStep, verify its SDK is
        # importable. Callers who inject a MockLLMStep (tests) skip this
        # check because their step doesn't need pydantic_ai.
        if isinstance(self.llm_step, PydanticAILLMStep):
            try:
                import pydantic_ai  # noqa: F401

                if model_provider(self.llm_step.model) == "openai":
                    # Needs the pydantic-ai-slim[openai] extra (the openai SDK).
                    import pydantic_ai.models.openai  # noqa: F401
            except ImportError:
                return (
                    "pydantic_ai module not importable. Run `uv sync` from "
                    "the darnit workspace, or invoke as "
                    "`uv run --directory <darnit-workspace> darnit harness ...`"
                )
        return None

    def _resolve_operator_config(self) -> None:
        from darnit.config.operator.loader import OperatorConfigError, resolve_operator_config

        if self.operator_config is None:
            try:
                self.operator_config = resolve_operator_config(self.local_path)
            except OperatorConfigError as exc:
                raise HarnessSetupError(str(exc)) from exc
        self._apply_operator_llm_settings()

    def _apply_operator_llm_settings(self) -> None:
        """Apply the operator's ``[llm]`` provider and model to the default LLM step.

        ``provider`` is ``anthropic`` (default) or ``openai`` (#764). The
        default model is an Anthropic one, so ``openai`` also needs
        ``model``; darnit does not pick an OpenAI model for the operator.

        ``max_cost_usd_per_run`` is not enforced: the LLM step does not track cost.
        """
        llm = self.operator_config.config.llm if self.operator_config else None
        if llm is not None:
            provider = llm.provider or "anthropic"
            if provider not in PROVIDER_API_KEY_ENV:
                raise HarnessSetupError(
                    f"operator configuration llm.provider {provider!r} is not supported; "
                    f"the harness supports {', '.join(repr(p) for p in sorted(PROVIDER_API_KEY_ENV))}"
                )
            if provider != "anthropic" and not llm.model:
                raise HarnessSetupError(
                    f"operator configuration llm.provider {provider!r} needs llm.model; "
                    "darnit has no default model for it"
                )
            if llm.base_url:
                if not (llm.base_url.startswith("http://") or llm.base_url.startswith("https://")):
                    raise HarnessSetupError(
                        f"operator configuration llm.base_url {llm.base_url!r} must start with http:// or https://"
                    )
                from urllib.parse import urlsplit

                try:
                    parsed = urlsplit(llm.base_url)
                    _ = parsed.port
                except ValueError as exc:
                    raise HarnessSetupError(
                        f"operator configuration llm.base_url is invalid: {exc}"
                    ) from exc
                if parsed.username or parsed.password:
                    raise HarnessSetupError(
                        "operator configuration llm.base_url must not contain credentials (username or password); "
                        "API keys belong in the environment"
                    )
                if not parsed.hostname:
                    raise HarnessSetupError(
                        f"operator configuration llm.base_url {llm.base_url!r} must include a hostname"
                    )
                self.llm_base_url = llm.base_url
            if isinstance(self.llm_step, PydanticAILLMStep):
                if llm.model:
                    self.llm_step.model = f"{provider}:{llm.model}"
                if llm.base_url:
                    self.llm_step.base_url = llm.base_url
                self.llm_step.credential_source = llm.credential_source
        # The report, the evidence fallback and the credential check all name
        # the model the default step will call.
        if isinstance(self.llm_step, PydanticAILLMStep):
            self.llm_provider = self.llm_step.model

    def _initial_audit(
        self,
    ) -> tuple[list[dict[str, Any]], str, str, str]:
        """Run the initial sieve pass with stop_on_llm=True.

        Returns (results, owner, repo, default_branch).

        Raises ``HarnessSetupError`` on framework-load failures /
        undetectable owner+repo. Message points at ``--framework`` per CLI-1.
        """
        from darnit.trust.decision import owner_repo_from_identity

        owner, repo = owner_repo_from_identity(self.target) if self.target else (None, None)
        owner, repo, resolved_path, default_branch, error = prepare_audit(
            owner,
            repo,
            self.local_path,
        )
        if error:
            raise HarnessSetupError(
                f"cannot prepare audit for {self.local_path}: {error}.",
            )

        try:
            results, _skipped = run_checks(
                owner=owner or "",
                repo=repo or "",
                local_path=resolved_path,
                default_branch=default_branch,
                level=self.level,
                stop_on_llm=True,
                framework_name=self.framework_name,
                operator_config=self.operator_config,
                target=self.target,
            )
        except Exception as exc:
            raise HarnessSetupError(
                f"initial audit failed to load framework: {exc}",
            ) from exc

        # Empty results means no controls loaded -- almost always because
        # the framework could not be resolved. Silent "0 PASS, 0 FAIL" is
        # misleading; a fleet operator wiring this into CI would see exit 0
        # and assume compliance. Raise SETUP_ERROR pointing at --framework
        # (CLI-1 contract).
        if not results:
            raise HarnessSetupError(
                f"no controls loaded for {self.local_path}. "
                "Likely cause: the framework is not installed or could not be "
                "resolved. Pass `--framework <name>` explicitly.",
            )

        return results, owner or "", repo or "", default_branch

    # ------------------------------------------------------------------
    # LLM dispatch (T012, T013)
    # ------------------------------------------------------------------

    async def _dispatch_llm_step(
        self,
        consultation_request: dict[str, Any],
    ) -> LLMConsultationResponse:
        """Call the injected LLMStep for one control awaiting a model judgment.

        Bounded by ``per_call_timeout_s``. A model-service failure (timeout,
        exception) returns an ERROR response with the cause in ``reasoning``
        (feature 041): the control could not be measured, which is neither
        a finding nor "needs verification".
        """
        control_id = consultation_request.get("control_id", "<unknown>")
        prompt = consultation_request.get("prompt", "")

        # PR #365 review fix: propagate the sieve's evidence, hints,
        # threshold, and pre-read file contents. Prior code dropped these
        # so the LLM ran the prompt with no supporting context.
        request = ConsultationRequest(
            control_id=control_id,
            prompt=prompt,
            max_tokens=4096,
            gathered_evidence=consultation_request.get("gathered_evidence", {}) or {},
            file_contents=consultation_request.get("file_contents", {}) or {},
            analysis_hints=consultation_request.get("analysis_hints", []) or [],
            confidence_threshold=consultation_request.get("confidence_threshold"),
        )

        effective_ep = (
            getattr(self.llm_step, "effective_endpoint", None)
            or self.llm_base_url
            or ""
        )

        try:
            judgment: LLMJudgment = await asyncio.wait_for(
                self.llm_step.evaluate(request),
                timeout=self.per_call_timeout_s,
            )
            self.llm_calls_total += 1
        except TimeoutError:
            logger.warning(
                "%s LLM call timed out after %ds",
                control_id,
                self.per_call_timeout_s,
            )
            self.llm_calls_total += 1  # counts against provider even on timeout
            return LLMConsultationResponse(
                status=PassOutcome.ERROR,
                confidence=0.0,
                reasoning=f"LLM call failed: timeout after {self.per_call_timeout_s}s",
                model=self.llm_provider,
                error_class="unavailable",
                endpoint=effective_ep,
            )
        except Exception as exc:
            safe_exc_msg = _redact_secrets(str(exc))
            logger.warning(
                "%s LLM call raised %s: %s",
                control_id,
                type(exc).__name__,
                safe_exc_msg,
            )
            self.llm_calls_total += 1  # counts against provider even on failure
            return LLMConsultationResponse(
                status=PassOutcome.ERROR,
                confidence=0.0,
                reasoning=f"LLM call failed: {type(exc).__name__}: {safe_exc_msg}",
                model=self.llm_provider,
                # A ValueError (pydantic's ValidationError included) or
                # UnexpectedModelBehavior means the model answered but its
                # answer could not be used.
                error_class="evaluation" if isinstance(exc, _EVAL_EXCEPTIONS) else "unavailable",
                endpoint=effective_ep,
            )

        # Map LLMJudgment.outcome -> PassOutcome for the sieve.
        outcome_map = {
            "yes": PassOutcome.PASS,
            "no": PassOutcome.FAIL,
            "inconclusive": PassOutcome.INCONCLUSIVE,
        }
        sieve_outcome = outcome_map.get(judgment.outcome, PassOutcome.INCONCLUSIVE)

        return LLMConsultationResponse(
            status=sieve_outcome,
            confidence=judgment.confidence,
            reasoning=judgment.reasoning,
            evidence_cited=list(judgment.cited_evidence),
            model=judgment.model or self.llm_provider,
            model_version=judgment.model_version,
            endpoint=judgment.endpoint or effective_ep,
        )

    async def _llm_continuation_loop(
        self,
        results: list[dict[str, Any]],
        owner: str,
        repo: str,
        default_branch: str,
    ) -> list[dict[str, Any]]:
        """For each result awaiting a model judgment, dispatch the LLM and get a final result.

        Feeds each response through ``SieveOrchestrator.verify_with_llm_response``,
        which applies the judgment rules (feature 041): a positive judgment
        with verified citations becomes a PASS candidate, stored operator-side
        when the repository identity allows it; a judgment never concludes
        PASS. The returned result is what replaces the PENDING entry.

        Bounded by ``total_run_timeout_s`` at the outer call site.
        """
        from darnit.config.control_loader import control_from_effective
        from darnit.config.merger import load_effective_config_auto
        from darnit.sieve.models import CheckContext
        from darnit.sieve.orchestrator import SieveOrchestrator

        # Load the effective (composed) config so we can rebuild ControlSpecs
        # to feed back into verify_with_llm_response after LLM dispatch.
        # Resolve the framework from --framework, as the initial audit did.
        effective_config = load_effective_config_auto(
            framework_name=self.framework_name,
            operator=self.operator_config.config if self.operator_config else None,
        )

        orchestrator = SieveOrchestrator(stop_on_llm=True)
        repository = self._judgment_repository()

        pending = [
            r
            for r in results
            if r.get("status") == "PENDING" and (r.get("pending") or {}).get("kind") == "llm_judgment"
        ]
        if not pending:
            return results

        logger.info(
            "harness: dispatching %d pending LLM step(s) via %s",
            len(pending),
            self.llm_provider,
        )

        updated: dict[str, dict[str, Any]] = {}
        total_pending = len(pending)
        for idx, result in enumerate(pending, start=1):
            control_id = result["id"]
            logger.info(
                "[%d/%d] %s dispatching_llm %s",
                idx,
                total_pending,
                control_id,
                self.llm_provider,
            )

            evidence = result.get("evidence", {}) or {}
            consultation = evidence.get("llm_consultation") or {}
            if not consultation:
                logger.warning(
                    "%s PENDING but no llm_consultation in evidence; skipping",
                    control_id,
                )
                continue

            response = await self._dispatch_llm_step(consultation)

            # Build ControlSpec + CheckContext for the continuation call.
            effective = effective_config.controls.get(control_id)
            if effective is None:
                logger.warning(
                    "%s PENDING but control not in framework config; skipping",
                    control_id,
                )
                continue
            control_spec = control_from_effective(control_id, effective, framework=effective_config.framework_name)

            check_ctx = CheckContext(
                owner=owner,
                repo=repo,
                local_path=self.local_path,
                default_branch=default_branch,
                control_id=control_id,
            )

            sieve_result = orchestrator.verify_with_llm_response(
                control_spec,
                check_ctx,
                response,
                consultation=consultation,
                source="harness",
            )
            if sieve_result.candidate and repository is not None:
                from darnit.trust.judgments import store_candidate

                try:
                    store_candidate(repository, control_id, sieve_result.candidate, checkout=self.local_path)
                except (OSError, ValueError) as exc:
                    logger.warning("%s PASS candidate not stored: %s", control_id, exc)
            final_dict = sieve_result.to_legacy_dict()
            final_dict["evidence"] = {**evidence, **final_dict.get("evidence", {})}
            if "assertion" in result:
                final_dict["assertion"] = result["assertion"]
            updated[control_id] = final_dict

            logger.info(
                "[%d/%d] %s resolved_%s (%s)",
                idx,
                total_pending,
                control_id,
                final_dict.get("status", "unknown").lower().replace("/", "_"),
                final_dict.get("authority", "unknown"),
            )

        # Replace pending entries with their final versions.
        return [updated.get(r["id"], r) for r in results]

    def _judgment_repository(self) -> str | None:
        """Canonical identity PASS candidates are stored under, or None when
        the operator (or CI metadata) did not name the repository."""
        if self.operator_config is None:
            return None
        from darnit.trust.decision import decide_trust

        identity = decide_trust(self.target, self.operator_config.config, self.local_path).repository
        return identity.canonical if identity is not None and identity.trusted_eligible else None

    # ------------------------------------------------------------------
    # Collect (T014)
    # ------------------------------------------------------------------

    def _enumerate_framework_pending(self) -> list[Any]:
        """Return framework-declared context questions unresolved so far.

        Extracted to a method so isolated tests can monkeypatch it and
        assert on only the questions their fixtures synthesized. Failure
        is not fatal -- returns [] on any error and logs at DEBUG.
        """
        try:
            from darnit.config.context_storage import get_pending_context

            return list(get_pending_context(self.local_path, target=self.target))
        except Exception as exc:
            logger.debug("get_pending_context failed: %s", exc)
            return []

    async def _collect_unanswered(
        self,
        results: list[dict[str, Any]],
    ) -> tuple[
        list[dict[str, Any]],
        list[PendingFeedbackEntry],
        list[AnsweredFeedbackEntry],
        dict[str, str],
    ]:
        """Apply resolver answers to any feedback questions in the results.

        Two-phase per contract QR-19:
          1. AnswerSource chain (feature 026 -- passive lookup by key).
          2. QuestionResolver chain (feature 027 -- active resolution).

        Contract QR-19: (1) runs strictly before (2); a question answered by
        (1) never reaches the resolver chain.

        Per data-model.md "State transitions" COLLECT_UNANSWERED: does NOT
        re-audit. A control's verdict RETAINS its pre-Collect status. The
        answer is captured in context_values + on the question object + in
        the report's answered_feedback list; it does NOT retroactively change
        the verdict. Also does NOT persist to .project/ (research.md R4
        idempotence argument).

        Feedback questions come from two sources (PR #365 review fix):

        1. Any ``result["feedback_questions"]`` a caller has already
           attached (unchanged legacy path).
        2. The framework's own pending-context enumerator
           (``darnit.config.context_storage.get_pending_context``). Before
           this fix, ``--answers`` had nothing to match against and was
           effectively inert because sieve results never carry
           ``feedback_questions``.

        Each source funnels through Phase 1 (AnswerSource chain, same
        semantics as before) and then Phase 2 (QuestionResolver chain,
        added in PR #367).

        Returns (mutated_results, pending_feedback, answered_feedback,
        context_values).
        """
        context_values: dict[str, str] = {}
        remaining_pending: list[PendingFeedbackEntry] = []
        answered: list[AnsweredFeedbackEntry] = []

        # Collect questions that survive the AnswerSource pass. These will
        # be offered to the QuestionResolver chain (phase 2). Each element:
        # (result_dict, question_dict_or_obj, ctx_key, question_text)
        unresolved: list[tuple[dict[str, Any], Any, str, str]] = []

        # (1) Legacy attach path: caller-populated feedback_questions.
        for result in results:
            questions = result.get("feedback_questions", []) or []
            for q in questions:
                if isinstance(q, dict):
                    ctx_key = q.get("context_key")
                    already = q.get("answered", False)
                    q_text = q.get("question", "")
                else:
                    ctx_key = getattr(q, "context_key", None)
                    already = getattr(q, "answered", False)
                    q_text = getattr(q, "question", "")
                if not ctx_key or already:
                    continue

                # Phase 1: AnswerSource chain.
                answer, source_name = self.answer_resolver.resolve(ctx_key)
                if answer is not None:
                    context_values[ctx_key] = answer
                    if isinstance(q, dict):
                        q["answered"] = True
                        q["answer"] = answer
                        q["answered_by"] = source_name
                    else:
                        q.answered = True
                        q.answer = answer
                    answered.append(
                        AnsweredFeedbackEntry(
                            control_id=result.get("id", ""),
                            context_key=str(ctx_key),
                            question=str(q_text),
                            answer=str(answer),
                            origin=str(source_name or "unknown"),
                        ),
                    )
                else:
                    unresolved.append(
                        (result, q, str(ctx_key), str(q_text)),
                    )

        # (2) Framework pending-context enumerator: read `[context.*]` keys
        # that the framework declared and that current .project/project.yaml
        # has not yet answered. Route each through the answer resolver so
        # `--answers` and the auto-discovered `.project/project.yaml` are
        # actually consulted (PR #365 review fix). Anything the resolver
        # can't answer joins the `unresolved` list so it also gets the
        # QuestionResolver chain (PR #367).
        #
        # Extracted through `_enumerate_framework_pending()` so isolated
        # resolver-chain tests can monkeypatch it to [] and assert on just
        # the questions they synthesized.
        pending_ctx = self._enumerate_framework_pending()

        seen_ctx_keys = (
            set(context_values.keys())
            | {ctx_key for _r, _q, ctx_key, _t in unresolved}
        )
        for req in pending_ctx:
            ctx_key = req.key
            if ctx_key in seen_ctx_keys:
                continue
            seen_ctx_keys.add(ctx_key)

            answer, source_name = self.answer_resolver.resolve(ctx_key)
            if answer is not None:
                context_values[ctx_key] = answer
                answered.append(
                    AnsweredFeedbackEntry(
                        control_id=(req.control_ids[0] if req.control_ids else ""),
                        context_key=str(ctx_key),
                        question=str(
                            getattr(req.definition, "prompt", None)
                            or getattr(req.definition, "hint", None)
                            or ctx_key
                        ),
                        answer=str(answer),
                        origin=str(source_name or "unknown"),
                    ),
                )
                continue

            question_text = (
                getattr(req.definition, "prompt", None)
                or getattr(req.definition, "hint", None)
                or ctx_key
            )
            synth_q = {
                "control_id": (req.control_ids[0] if req.control_ids else ""),
                "context_key": ctx_key,
                "question": str(question_text),
                "answered": False,
            }
            synth_result = {"id": (req.control_ids[0] if req.control_ids else "")}
            unresolved.append((synth_result, synth_q, str(ctx_key), str(question_text)))

        # Phase 2: QuestionResolver chain.
        if unresolved and self.question_resolvers:
            resolver_answered, resolver_pending, resolver_ctx = await self._run_resolver_chain(
                unresolved,
            )
            answered.extend(resolver_answered)
            remaining_pending.extend(resolver_pending)
            context_values.update(resolver_ctx)
        elif unresolved:
            # No resolver chain configured; every unresolved question stays
            # pending with an empty trail.
            for _result, _q, ctx_key, q_text in unresolved:
                remaining_pending.append(
                    PendingFeedbackEntry(
                        control_id=_result.get("id", ""),
                        context_key=ctx_key,
                        question=q_text,
                    ),
                )

        return results, remaining_pending, answered, context_values

    async def _run_resolver_chain(
        self,
        unresolved: list[tuple[dict[str, Any], Any, str, str]],
    ) -> tuple[
        list[AnsweredFeedbackEntry],
        list[PendingFeedbackEntry],
        dict[str, str],
    ]:
        """Offer each unresolved question to the resolver chain in order.

        Emits FR-013a bookend lines on `darnit.harness` INFO. Wraps each
        resolver call in `asyncio.wait_for` when `per_resolver_timeout_s` is
        set (FR-011). Builds a `resolution_trail` per question with one
        `ResolutionTrailEntry` per resolver visited.

        The interactive resolver gets `(position, total)` threaded in via
        keyword args so its prompt payload can carry the position indicator
        (FR-013b). Other resolvers only receive the question.
        """
        # Local imports to avoid circular import at module load.
        from darnit.harness.interactive_resolver import InteractiveTerminalResolver

        total = len(unresolved)
        logger.info(
            "harness: starting interactive collection (%d pending questions)",
            total,
        )

        answered_out: list[AnsweredFeedbackEntry] = []
        pending_out: list[PendingFeedbackEntry] = []
        ctx_values: dict[str, str] = {}
        counts = {"answered": 0, "skipped": 0, "aborted": 0}

        aborted = False
        for idx, (result, q, ctx_key, q_text) in enumerate(unresolved, start=1):
            if aborted:
                # Preserve Ctrl+C semantics: skip the rest without offering
                # to any resolver. Question stays pending with no trail.
                pending_out.append(
                    PendingFeedbackEntry(
                        control_id=result.get("id", ""),
                        context_key=ctx_key,
                        question=q_text,
                    ),
                )
                # PR #367 review fix: bump the aborted counter here too --
                # previously only the question that triggered the abort
                # got counted, so the exit-summary undercounted aborts by
                # (total - 1).
                counts["aborted"] += 1
                continue

            trail: list[ResolutionTrailEntry] = []
            resolved_answer: Answer | None = None

            for resolver in self.question_resolvers:
                # Thread position + total into the interactive resolver.
                extra_kwargs: dict[str, Any] = {}
                if isinstance(resolver, InteractiveTerminalResolver):
                    extra_kwargs = {"position": idx, "total": total}

                try:
                    coro = resolver.resolve(q, **extra_kwargs)
                    if self.per_resolver_timeout_s is not None:
                        result_ans = await asyncio.wait_for(
                            coro,
                            timeout=self.per_resolver_timeout_s,
                        )
                    else:
                        result_ans = await coro
                except InteractiveAborted:
                    trail.append(
                        ResolutionTrailEntry(
                            resolver_name=getattr(resolver, "name", "<unknown>"),
                            outcome="skipped",
                        ),
                    )
                    aborted = True
                    break
                except TimeoutError:
                    trail.append(
                        ResolutionTrailEntry(
                            resolver_name=getattr(resolver, "name", "<unknown>"),
                            outcome="errored",
                            error_summary=(
                                f"resolver timed out after {self.per_resolver_timeout_s}s"
                            ),
                        ),
                    )
                    continue
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "resolver %s raised %s during resolve()",
                        getattr(resolver, "name", "<unknown>"),
                        type(exc).__name__,
                    )
                    safe = _redact_secrets(str(exc))[:200] or "(no error message)"
                    trail.append(
                        ResolutionTrailEntry(
                            resolver_name=resolver.name,
                            outcome="errored",
                            error_summary=safe,
                        ),
                    )
                    continue

                # Success path: None => skip, Answer with non-empty stripped
                # value => answered, empty/whitespace-only Answer => skip
                # (FR-006a, symmetric with interactive prompt handling).
                if result_ans is None:
                    trail.append(
                        ResolutionTrailEntry(
                            resolver_name=resolver.name, outcome="skipped",
                        ),
                    )
                    continue
                if not result_ans.value.strip():
                    trail.append(
                        ResolutionTrailEntry(
                            resolver_name=resolver.name, outcome="skipped",
                        ),
                    )
                    continue

                # Answered.
                trail.append(
                    ResolutionTrailEntry(
                        resolver_name=resolver.name, outcome="answered",
                    ),
                )
                resolved_answer = result_ans
                break

            # Record on the question dict + context_values regardless of shape.
            if resolved_answer is not None:
                ctx_values[ctx_key] = resolved_answer.value
                if isinstance(q, dict):
                    q["answered"] = True
                    q["answer"] = resolved_answer.value
                    q["answered_by"] = resolved_answer.origin
                else:
                    q.answered = True
                    q.answer = resolved_answer.value

                answered_out.append(
                    AnsweredFeedbackEntry(
                        control_id=result.get("id", ""),
                        context_key=ctx_key,
                        question=q_text,
                        answer=resolved_answer.value,
                        origin=resolved_answer.origin,
                        resolution_trail=trail,
                    ),
                )
                counts["answered"] += 1
            else:
                pending_out.append(
                    PendingFeedbackEntry(
                        control_id=result.get("id", ""),
                        context_key=ctx_key,
                        question=q_text,
                        resolution_trail=trail,
                    ),
                )
                if aborted:
                    counts["aborted"] += 1
                else:
                    counts["skipped"] += 1

        # Close any resolvers exposing a close() method (e.g., interactive).
        for resolver in self.question_resolvers:
            close_fn = getattr(resolver, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "resolver %s raised during close(): %s",
                        getattr(resolver, "name", "?"),
                        type(exc).__name__,
                    )

        logger.info(
            "harness: finished interactive collection: %d answered, %d skipped, %d aborted",
            counts["answered"],
            counts["skipped"],
            counts["aborted"],
        )

        return answered_out, pending_out, ctx_values

    # ------------------------------------------------------------------
    # Report assembly (T018)
    # ------------------------------------------------------------------

    def _assemble_report(
        self,
        results: list[dict[str, Any]],
        target_owner: str,
        target_repo: str,
        pending_feedback: list[PendingFeedbackEntry],
        answered_feedback: list[AnsweredFeedbackEntry] | None = None,
    ) -> HarnessReport:
        from darnit.tools.audit import calculate_compliance

        summary_counts = {"PASS": 0, "FAIL": 0, "WARN": 0, "N/A": 0, "ERROR": 0, "PENDING": 0}
        for r in results:
            status = r.get("status", "ERROR")
            summary_counts[status] = summary_counts.get(status, 0) + 1

        summary = HarnessSummary(
            total=len(results),
            pass_=summary_counts["PASS"],
            fail=summary_counts["FAIL"],
            warn=summary_counts["WARN"] + summary_counts["PENDING"],
            n_a=summary_counts["N/A"],
            error=summary_counts["ERROR"],
        )

        # Per the exit-code contract (cli.md CLI-11), SUCCESS requires "all
        # applicable controls PASS or N/A". Feature 041: that is decided by
        # calculate_compliance, the rule every driver shares, for every
        # level with an applicable control; FAIL, WARN, ERROR, PENDING
        # (PASS candidates included), and pending claims are non-compliant.
        levels = {r.get("level") or 1 for r in results}
        compliance = calculate_compliance(results, level=max(levels, default=1))
        applicable_levels = {r.get("level") or 1 for r in results if r.get("status") != "N/A"}
        applicable_levels |= {
            r.get("level") or 1 for r in results if (r.get("assertion") or {}).get("outcome") == "pending"
        }
        if all(compliance.get(lvl, False) for lvl in applicable_levels):
            exit_class = HarnessExitCode.SUCCESS
        else:
            exit_class = HarnessExitCode.AUDIT_FAILURES

        resolvers_used = [
            getattr(r, "name", "unknown") for r in self.question_resolvers
        ]

        metadata = (
            audit_report_metadata(self.operator_config, self.local_path, self.target, self.framework_name)
            if self.operator_config
            else {}
        )

        llm_calls_info: dict[str, Any] = {
            "total": self.llm_calls_total,
            "provider": self.llm_provider,
        }
        if self.llm_credential:
            llm_calls_info["credential"] = self.llm_credential

        return HarnessReport(
            **metadata,
            target={
                "local_path": self.local_path,
                "owner": target_owner or None,
                "repo": target_repo or None,
            },
            summary=summary,
            controls=results,
            pending_feedback=pending_feedback,
            answer_sources_used=self.answer_resolver.sources_used(),
            llm_calls=llm_calls_info,
            exit_class=int(exit_class),
            resolvers_used=resolvers_used,
            answered_feedback=answered_feedback or [],
            compliance=compliance,
        )

    # ------------------------------------------------------------------
    # Public entry point (T015)
    # ------------------------------------------------------------------

    async def run(self) -> HarnessReport:
        """Run the harness end-to-end.

        Lifecycle per data-model.md "State transitions":
        1. Credentials check (missing key -> raise HarnessSetupError)
        2. Initial audit (stop_on_llm=True; bounded by total_run_timeout_s)
        3. LLM continuation loop (bounded by total_run_timeout_s)
        4. Collect unanswered (NOT bounded; interactive operator think-time
           MUST NOT count against the audit budget -- PR #367 review
           blocker fix)
        5. Assemble + return report

        Raises HarnessSetupError on class-2 conditions; caller in
        ``cmd_harness`` catches and maps to exit code + stderr summary.
        """
        # Operator [llm] settings first, so the credential check looks for the
        # key of the provider this run will call (#764).
        self._resolve_operator_config()
        cred_error = self._check_credentials()
        if cred_error is not None:
            raise HarnessSetupError(cred_error)

        logger.info("harness: starting audit of %s", self.local_path)
        logger.info(self.answer_resolver.summary())

        # Steps 2-3 (initial audit + LLM continuation) are bounded by
        # total_run_timeout_s -- these are non-interactive and can hang
        # on a bad repo or a stuck LLM call. Step 4 (collect) is NOT
        # bounded, since interactive resolvers block on operator input
        # and there is no useful ceiling on that. Per-resolver preemption
        # is handled inside `_run_resolver_chain` via
        # `per_resolver_timeout_s`.
        try:
            audit_output = await asyncio.wait_for(
                self._run_audit_and_llm(),
                timeout=self.total_run_timeout_s,
            )
        except TimeoutError as exc:
            logger.error(
                "harness: audit exceeded total-run timeout of %ds",
                self.total_run_timeout_s,
            )
            raise HarnessRunTimeout(
                f"audit exceeded total-run timeout of {self.total_run_timeout_s}s",
            ) from exc

        results, owner, repo, _default_branch = audit_output

        # Collect unanswered feedback questions (NOT bounded).
        results, pending_feedback, answered_feedback, _context_values = await self._collect_unanswered(results)

        # Assemble report
        return self._assemble_report(
            results, owner, repo, pending_feedback, answered_feedback,
        )

    async def _run_audit_and_llm(
        self,
    ) -> tuple[list[dict[str, Any]], str, str, str]:
        """Run the initial audit + LLM continuation loop (non-interactive).

        Bounded by ``total_run_timeout_s`` at the call site. Interactive
        collect is intentionally NOT in here -- see `run()` docstring.
        """
        # Initial audit. run_sieve_audit is synchronous and calls out to gh/git
        # shell handlers that can block for arbitrary time on a bad repo.
        # Run it in a worker thread so `asyncio.wait_for(total_run_timeout_s)`
        # around _run_audit_and_llm can actually preempt a stuck audit.
        results, owner, repo, default_branch = await asyncio.to_thread(
            self._initial_audit,
        )
        total_controls = len(results)
        for idx, r in enumerate(results, start=1):
            status = r.get("status", "unknown")
            control_id = r.get("id", "unknown")
            # Map status -> phase verb. Explicit table so "N/A" and friends
            # don't get mangled by string replaces.
            _phase_verb_map = {
                "PASS": "resolved_pass",
                "FAIL": "resolved_fail",
                "WARN": "resolved_warn",
                "N/A": "resolved_na",
                "ERROR": "resolved_error",
                "PENDING": "resolved_pending",
            }
            phase_verb = _phase_verb_map.get(status, f"resolved_{status.lower()}")
            logger.info(
                "[%d/%d] %s %s",
                idx,
                total_controls,
                control_id,
                phase_verb,
            )

        # LLM continuation loop
        results = await self._llm_continuation_loop(results, owner, repo, default_branch)
        return results, owner, repo, default_branch


class HarnessRunTimeout(Exception):
    """Raised when total_run_timeout_s is exceeded during .run().

    Caller maps to exit code INTERNAL_ERROR.
    """


__all__ = [
    "HarnessRun",
    "HarnessSetupError",
    "HarnessRunTimeout",
]
