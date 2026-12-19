"""
Per-run limits (agent backlog RUN-4, decision D-8).

The daily ``SpendBudget`` still applies to every pipeline call underneath;
this caps a single run. Limits come from ``Settings`` only: nothing in a
request, a plan or a tool's output can raise them (invariant I-5).

Checked before every step and before every LLM call (``GuardedProvider``),
against the usage persisted on the run plus what the current step has
spent so far.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from agentic_data_analyst.agent.models import ASK_DATA, RunErrorCode, RunUsage
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.errors import LLMUnavailableError, RunStoppedError
from agentic_data_analyst.services.llm_client import (
    ChatProvider,
    Completion,
    LLMUsage,
    ResponseFormat,
)


@dataclass(frozen=True)
class RunBudget:
    max_steps: int
    max_ask_data_calls: int
    max_tokens: int
    max_seconds: int

    @classmethod
    def from_settings(cls, cfg: Settings) -> "RunBudget":
        return cls(
            max_steps=cfg.agent_max_steps,
            max_ask_data_calls=cfg.agent_max_ask_data_calls,
            max_tokens=cfg.agent_max_run_tokens,
            max_seconds=cfg.agent_max_run_seconds,
        )

    def deadline(self, started_at: datetime) -> datetime:
        return started_at + timedelta(seconds=self.max_seconds)

    def check(
        self,
        usage: RunUsage,
        *,
        started_at: datetime,
        now: datetime,
        in_flight_tokens: int = 0,
    ) -> None:
        """
        Raises:
            RunStoppedError: out of tokens (budget_exhausted) or time
                (deadline_exceeded).
        """
        if usage.tokens + in_flight_tokens >= self.max_tokens:
            raise RunStoppedError(
                RunErrorCode.BUDGET_EXHAUSTED,
                f"The run used its token budget ({self.max_tokens} tokens).",
            )
        if now >= self.deadline(started_at):
            raise RunStoppedError(
                RunErrorCode.DEADLINE_EXCEEDED,
                f"The run took longer than {self.max_seconds} seconds.",
            )

    def check_step(self, usage: RunUsage, tool: str) -> None:
        """Before starting a step: the step and data-question caps."""
        if usage.steps_completed >= self.max_steps:
            raise RunStoppedError(
                RunErrorCode.BUDGET_EXHAUSTED,
                f"The run reached its step limit ({self.max_steps}).",
            )
        if tool == ASK_DATA and usage.ask_data_calls >= self.max_ask_data_calls:
            raise RunStoppedError(
                RunErrorCode.BUDGET_EXHAUSTED,
                f"The run reached its data question limit ({self.max_ask_data_calls}).",
            )


class GuardedProvider:
    """
    A ``ChatProvider`` that calls ``before_call`` (cancellation and budget
    checks) before each completion, and adds up what the step spent. Wraps
    the process's shared provider for one step; closing it closes nothing.

    When the model is unavailable for a reason that may pass, ``wait`` is
    called with the number of earlier tries: True once it has waited, for
    another try (RELY-1).
    """

    def __init__(
        self,
        inner: ChatProvider,
        before_call: Callable[[], None],
        wait: Callable[[int], bool] = lambda _attempt: False,
    ) -> None:
        self._inner = inner
        self._before_call = before_call
        self._wait = wait
        self.usage = LLMUsage()

    @property
    def name(self) -> str:
        return self._inner.name

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        model: str,
        max_tokens: int,
        response_format: ResponseFormat | None = None,
    ) -> Completion:
        attempt = 0
        while True:
            self._before_call()
            try:
                completion = self._inner.complete(
                    system=system,
                    prompt=prompt,
                    model=model,
                    max_tokens=max_tokens,
                    response_format=response_format,
                )
            except LLMUnavailableError as exc:
                if not exc.retryable or not self._wait(attempt):
                    raise
                attempt += 1
                continue
            self.usage += completion.usage
            return completion

    def close(self) -> None:
        """The inner provider belongs to the process."""
