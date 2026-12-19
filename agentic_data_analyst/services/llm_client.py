"""
LLM access (audit ARCH-3, PERF-2).

Two layers:

- ``ChatProvider``: one chat completion against a vendor API. Providers
  register by name (``register_provider``) and ``LLM_PROVIDER`` selects
  one. A provider owns one SDK client (and its HTTP pool) for the life of
  the process, with a request timeout and bounded retries of failures
  that can pass by themselves (an outage, a rate limit; not a used-up
  quota, agent backlog RELY-1).
- ``LLMClient``: the tasks, each with its own model and token cap:
  ``generate_sql`` (structured output) and ``explain`` for the pipeline,
  ``plan`` and ``narrate`` for analysis runs. All return the provider's token
  usage.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

import openai
from openai import OpenAI
from opentelemetry import trace

from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.errors import LLMUnavailableError
from agentic_data_analyst.core.retry import backoff_seconds
from agentic_data_analyst.services.explanation import (
    EXPLANATION_RULES,
    build_explanation_prompt,
)
from agentic_data_analyst.services.nl_to_sql import (
    SQL_GENERATION_RULES,
    SQL_RESPONSE_SCHEMA,
    PreviousAttempt,
    build_sql_prompt,
    parse_sql_response,
)
from agentic_data_analyst.services.query_executor import QueryResult
from agentic_data_analyst.services.semantic_context import SemanticContext

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)


@dataclass(frozen=True)
class LLMUsage:
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: "LLMUsage") -> "LLMUsage":
        return LLMUsage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
        )


@dataclass(frozen=True)
class ResponseFormat:
    """A JSON schema the completion must follow (structured output)."""

    name: str
    schema: dict[str, Any]


SQL_RESPONSE_FORMAT = ResponseFormat("sql_query", SQL_RESPONSE_SCHEMA)


@dataclass(frozen=True)
class Completion:
    text: str
    usage: LLMUsage = field(default_factory=LLMUsage)


class ChatProvider(Protocol):
    @property
    def name(self) -> str:
        """Provider id, e.g. for the GenAI ``gen_ai.system`` attribute."""
        ...  # pragma: no cover

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        model: str,
        max_tokens: int,
        response_format: ResponseFormat | None = None,
    ) -> Completion:
        """
        One chat completion.

        Args:
            system: Instructions, sent as the system message.
            prompt: The user message (may contain untrusted, tagged data).

        Raises:
            LLMUnavailableError: the provider failed or returned nothing.
        """
        ...  # pragma: no cover

    def close(self) -> None: ...  # pragma: no cover


ProviderFactory = Callable[[Settings], ChatProvider]
_PROVIDERS: dict[str, ProviderFactory] = {}


def register_provider(name: str) -> Callable[[ProviderFactory], ProviderFactory]:
    """Makes a provider selectable with ``LLM_PROVIDER=<name>``."""

    def decorator(factory: ProviderFactory) -> ProviderFactory:
        _PROVIDERS[name] = factory
        return factory

    return decorator


def registered_providers() -> list[str]:
    return sorted(_PROVIDERS)


def build_provider(cfg: Settings) -> ChatProvider:
    try:
        factory = _PROVIDERS[cfg.llm_provider]
    except KeyError:
        raise ValueError(
            f"Unsupported LLM_PROVIDER {cfg.llm_provider!r}; "
            f"registered: {', '.join(registered_providers())}"
        ) from None
    return factory(cfg)


RETRY_STATUSES = frozenset({408, 409, 429})
# These come as a 429 too, but waiting doesn't help: someone has to pay.
# OpenAI's code varies (credit_balance_exhausted since 2026); its type stays
# insufficient_quota.
QUOTA_CODES = frozenset(
    {"insufficient_quota", "billing_hard_limit_reached", "credit_balance_exhausted"}
)
RETRY_BASE_SECONDS = 0.5
# The longest the provider may make a caller wait (Retry-After).
MAX_RETRY_AFTER_SECONDS = 30.0


def is_quota(exc: openai.APIError) -> bool:
    """Whether the account has run out: retrying only spends the retries."""
    return exc.code in QUOTA_CODES or exc.type == "insufficient_quota"


def is_transient(exc: openai.APIError) -> bool:
    """Whether the same request may succeed a moment later."""
    if isinstance(exc, openai.APIConnectionError):  # includes timeouts
        return True
    if not isinstance(exc, openai.APIStatusError) or is_quota(exc):
        return False
    return exc.status_code in RETRY_STATUSES or exc.status_code >= 500


def _public_message(exc: openai.APIError) -> str | None:
    """What the caller may know: whether waiting helps, never account details."""
    if is_quota(exc):
        return (
            "The language model's account has no credit left; an operator "
            "has to add some."
        )
    if not is_transient(exc):
        return (
            "The language model refused the request; an operator has to "
            "check its key and settings."
        )
    return None


def retry_delay(exc: openai.APIError, attempt: int) -> float:
    """What the provider asks for, if that is reasonable; else a backoff."""
    if isinstance(exc, openai.APIStatusError):
        try:
            asked = float(exc.response.headers.get("retry-after", ""))
        except ValueError:
            asked = 0.0
        if 0 < asked <= MAX_RETRY_AFTER_SECONDS:
            return asked
    return backoff_seconds(attempt, RETRY_BASE_SECONDS)


@register_provider("openai")
class OpenAIProvider:
    """OpenAI chat completions."""

    name = "openai"

    def __init__(self, cfg: Settings) -> None:
        key = cfg.openai_api_key.get_secret_value() if cfg.openai_api_key else ""
        self._client: OpenAI | None = None
        self._max_retries = cfg.llm_max_retries
        self._sleep = time.sleep
        if not key:
            # The app still starts (health checks, local work without a
            # key); queries fail with llm_unavailable. Outside development
            # the startup checks refuse to boot instead.
            logger.warning("OPENAI_API_KEY is not set; LLM requests will fail")
            return
        # One client, one HTTP pool, per process (audit PERF-2). The SDK's
        # own retries are off: it retries every 429, a used-up quota too.
        self._client = OpenAI(
            api_key=key,
            timeout=cfg.llm_timeout_seconds,
            max_retries=0,
        )

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        model: str,
        max_tokens: int,
        response_format: ResponseFormat | None = None,
    ) -> Completion:
        if self._client is None:
            raise LLMUnavailableError("The language model is not configured.")

        request: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": max_tokens,
            "temperature": 0.0,
        }
        if response_format is not None:
            request["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": response_format.name,
                    "schema": response_format.schema,
                    "strict": True,
                },
            }

        # openai 3.x's HTTP client has no auto-instrumentation, so the call
        # gets a manual span (GenAI semantic-convention attribute names),
        # a latency histogram and token counters (audit OPS-2).
        with tracer.start_as_current_span(f"chat {model}") as span:
            span.set_attribute("gen_ai.system", self.name)
            span.set_attribute("gen_ai.operation.name", "chat")
            span.set_attribute("gen_ai.request.model", model)
            span.set_attribute("gen_ai.request.max_tokens", max_tokens)
            started = time.perf_counter()
            outcome = "error"
            try:
                try:
                    response = self._create(request)
                except openai.APIError as exc:
                    # Provider errors carry request ids, quota and account
                    # details; keep them in the log, not the response
                    # (audit SEC-4).
                    raise LLMUnavailableError(
                        _public_message(exc), retryable=is_transient(exc)
                    ) from exc

                usage = _usage(getattr(response, "usage", None))
                _record_usage(span, model, usage)
                choice = response.choices[0]
                if choice.finish_reason == "length":
                    logger.warning(
                        "LLM output hit max_tokens",
                        extra={"model": model, "max_tokens": max_tokens},
                    )
                content = choice.message.content
                if not content:
                    raise LLMUnavailableError("The language model returned no answer.")
                outcome = "ok"
                return Completion(content.strip(), usage)
            finally:
                metrics.llm_duration.record(
                    time.perf_counter() - started,
                    {"model": model, "outcome": outcome},
                )

    def _create(self, request: dict[str, Any]) -> Any:
        """One completion, tried again after failures that may pass."""
        attempt = 0
        while True:
            try:
                return cast(OpenAI, self._client).chat.completions.create(**request)
            except openai.APIError as exc:
                if is_quota(exc):
                    logger.error("The LLM provider's quota is used up (%s)", exc.code)
                if attempt >= self._max_retries or not is_transient(exc):
                    raise
                delay = retry_delay(exc, attempt)
                attempt += 1
                logger.warning(
                    "LLM request failed (%s); retry %d of %d in %.1f s",
                    type(exc).__name__,
                    attempt,
                    self._max_retries,
                    delay,
                )
                self._sleep(delay)

    def close(self) -> None:
        if self._client is not None:
            self._client.close()


def _usage(usage: object) -> LLMUsage:
    counts = [getattr(usage, f, None) for f in ("prompt_tokens", "completion_tokens")]
    return LLMUsage(*(c if isinstance(c, int) else 0 for c in counts))


def _record_usage(span: trace.Span, model: str, usage: LLMUsage) -> None:
    for token_type, count in (
        ("input", usage.input_tokens),
        ("output", usage.output_tokens),
    ):
        if count:
            span.set_attribute(f"gen_ai.usage.{token_type}_tokens", count)
            metrics.llm_tokens.add(count, {"model": model, "type": token_type})


@dataclass(frozen=True)
class GeneratedSQL:
    sql: str
    # As reported by the model: informational only; the SQL guard decides
    # what the query may read.
    tables_used: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    usage: LLMUsage = field(default_factory=LLMUsage)


@dataclass(frozen=True)
class Explanation:
    text: str
    usage: LLMUsage = field(default_factory=LLMUsage)


class LLMClient:
    """The pipeline's LLM tasks, each with its own model and token cap."""

    def __init__(self, provider: ChatProvider, cfg: Settings) -> None:
        self.provider = provider
        self._cfg = cfg

    def generate_sql(
        self,
        question: str,
        schema_description: str,
        *,
        context: SemanticContext | None = None,
        previous: PreviousAttempt | None = None,
    ) -> GeneratedSQL:
        """
        Args:
            context: Glossary and examples for the prompt (audit FEAT-3).
            previous: The last failed attempt, for self-correction (FEAT-2).
        """
        context = context or SemanticContext()
        completion = self.provider.complete(
            system=SQL_GENERATION_RULES,
            prompt=build_sql_prompt(
                question,
                schema_description,
                glossary=context.glossary_text,
                examples=context.examples_text,
                previous=previous,
            ),
            model=self._cfg.llm_sql_model,
            max_tokens=self._cfg.llm_sql_max_tokens,
            response_format=SQL_RESPONSE_FORMAT,
        )
        parsed = parse_sql_response(completion.text)
        return GeneratedSQL(
            sql=parsed.sql,
            tables_used=parsed.tables_used,
            assumptions=parsed.assumptions,
            usage=completion.usage,
        )

    def explain(self, question: str, sql: str, result: QueryResult) -> Explanation:
        completion = self.provider.complete(
            system=EXPLANATION_RULES,
            prompt=build_explanation_prompt(
                question, sql, result, self._cfg.explanation_sample_rows
            ),
            model=self._cfg.llm_explain_model,
            max_tokens=self._cfg.llm_explain_max_tokens,
        )
        return Explanation(completion.text, completion.usage)

    def plan(
        self, *, system: str, prompt: str, response_format: ResponseFormat
    ) -> Completion:
        """
        The analysis planner's call (agent backlog PLAN-1). The agent owns
        the rules, prompt and schema (agent/planner.py); this owns the
        model and the token cap.
        """
        return self.provider.complete(
            system=system,
            prompt=prompt,
            model=self._cfg.llm_plan_model,
            max_tokens=self._cfg.llm_plan_max_tokens,
            response_format=response_format,
        )

    def narrate(
        self, *, system: str, prompt: str, response_format: ResponseFormat
    ) -> Completion:
        """
        The report narrator's call (agent backlog RPT-3). Like ``plan``:
        the agent owns the prompt and schema (agent/report/narrator.py).
        """
        return self.provider.complete(
            system=system,
            prompt=prompt,
            model=self._cfg.llm_narrate_model,
            max_tokens=self._cfg.llm_narrate_max_tokens,
            response_format=response_format,
        )

    def close(self) -> None:
        self.provider.close()
