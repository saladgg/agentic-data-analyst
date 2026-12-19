"""
The tool contract and registry (agent backlog TOOL-1; design doc §6.4).

A tool is a read-only operation a plan step names: a name, a description
and an input JSON schema the planner sees, an input and output model, and
a timeout. ``ToolContext`` is everything a tool may use. The runner builds
it from the **run row**, never from plan content, so a plan can't change
whose scope, budget or data a step runs against (invariant I-2).

Failures a tool expects are a ``ToolError`` with a code from a closed set
(``ToolErrorCode``). Some of them send the run back to the planner
(``REPLANNABLE``); the rest fail it.
"""

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Protocol, cast

from pydantic import BaseModel
from redis.exceptions import RedisError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from agentic_data_analyst.agent.models import Evidence, Metric
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.errors import AppError, RunStoppedError
from agentic_data_analyst.db.errors import translate_db_error
from agentic_data_analyst.services.audit import AuditLog
from agentic_data_analyst.services.pipeline import QueryPipeline


class ToolErrorCode(StrEnum):
    UNSAFE_SQL = "unsafe_sql"
    QUERY_FAILED = "query_failed"
    QUERY_TOO_EXPENSIVE = "query_too_expensive"
    QUERY_TIMEOUT = "query_timeout"
    LLM_UNAVAILABLE = "llm_unavailable"
    DEPENDENCY_UNAVAILABLE = "dependency_unavailable"
    BUDGET_EXCEEDED = "budget_exceeded"
    CONTRACT_MISMATCH = "contract_mismatch"
    TRUNCATED_INPUT = "truncated_input"
    # compute: the input step's result can't be used for the operation.
    INVALID_INPUT = "invalid_input"
    # compute: the data has nothing for a requested period (asked once).
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


# Failures a different plan can avoid: the question, not the system, was
# the problem (PLAN-4). The others (outages, timeouts, budgets) fail the run.
REPLANNABLE = frozenset(
    {
        ToolErrorCode.CONTRACT_MISMATCH,
        ToolErrorCode.QUERY_FAILED,
        ToolErrorCode.UNSAFE_SQL,
        ToolErrorCode.QUERY_TOO_EXPENSIVE,
        ToolErrorCode.TRUNCATED_INPUT,
        ToolErrorCode.INVALID_INPUT,
        ToolErrorCode.INSUFFICIENT_EVIDENCE,
    }
)


class ToolError(Exception):
    """An expected tool failure; ``message`` is client-safe."""

    def __init__(self, code: ToolErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    @property
    def replannable(self) -> bool:
        return self.code in REPLANNABLE


def tool_error(exc: Exception) -> ToolError | None:
    """
    The closed-set form of a failure from below a tool (the pipeline, the
    database, Redis); None for one that isn't expected (a bug). A stopped
    run is not a tool failure: callers re-raise ``RunStoppedError``.
    """
    if isinstance(exc, ToolError):
        return exc
    error: AppError | None = None
    if isinstance(exc, AppError) and not isinstance(exc, RunStoppedError):
        error = exc
    elif isinstance(exc, DBAPIError):
        error = translate_db_error(exc)
    elif isinstance(exc, RedisError):
        return ToolError(
            ToolErrorCode.DEPENDENCY_UNAVAILABLE,
            "A dependency is temporarily unavailable.",
        )
    if error is None:
        return None
    try:
        code = ToolErrorCode(error.code)
    except ValueError:
        return None
    return ToolError(code, error.public_message)


@dataclass(frozen=True)
class StepResult:
    """A completed step's stored result, as another step's input."""

    step_id: str
    tool: str
    # ask_data: the query result, and the period granularity it expected.
    evidence: Evidence | None = None
    period_hint: str | None = None
    # compute: the metrics.
    metrics: tuple[Metric, ...] = ()


@dataclass
class ToolContext:
    """What a tool may use. Built by the runner from the run row."""

    cfg: Settings
    client_id: str
    run_id: str
    step_id: str
    as_of: date
    # When this step must have finished (its timeout or the run's
    # deadline, whichever is earlier).
    deadline: datetime
    clock: Callable[[], datetime]
    sessions: sessionmaker[Session]
    pipeline: QueryPipeline
    audit: AuditLog | None
    # Stops the step if the run was cancelled, taken over or is out of
    # budget (RunStoppedError, StaleRunError). Called before each LLM call
    # by the runner's guarded provider, and by tools between stages.
    checkpoint: Callable[[], None]
    # Stores evidence; RunStoppedError when it would pass the run's cap.
    save_evidence: Callable[[Evidence], None]
    # A completed step of this run, by id (KeyError for any other).
    load_step: Callable[[str], StepResult]
    save_metrics: Callable[[tuple[Metric, ...]], None]
    # Whether a step may still send the run back to ask for data it lacks
    # (insufficient_evidence): once per run, if the budget allows.
    may_follow_up: bool

    def check_time(self) -> None:
        """
        Raises:
            ToolError: query_timeout, past the step's deadline.
        """
        if self.clock() >= self.deadline:
            raise ToolError(ToolErrorCode.QUERY_TIMEOUT, "The step ran out of time.")


class Tool(Protocol):
    @property
    def name(self) -> str: ...  # pragma: no cover

    @property
    def description(self) -> str:
        """Shown to the planner: ours, static, never model or user text."""
        ...  # pragma: no cover

    @property
    def input_model(self) -> type[BaseModel]: ...  # pragma: no cover

    @property
    def output_model(self) -> type[BaseModel]: ...  # pragma: no cover

    @property
    def side_effects(self) -> str:
        """Only read-only tools ("none") exist; the registry enforces it."""
        ...  # pragma: no cover

    @property
    def timeout_seconds(self) -> float: ...  # pragma: no cover

    def run(self, args: BaseModel, ctx: ToolContext) -> BaseModel:
        """
        Raises:
            ToolError: an expected failure (closed set).
            RunStoppedError, StaleRunError: from ``ctx.checkpoint``.
        """
        ...  # pragma: no cover


class ToolRegistry:
    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        """
        Raises:
            ValueError: the tool can change something, or the name is taken.
        """
        if tool.side_effects != "none":
            raise ValueError(
                f"Tool {tool.name!r} has side effects ({tool.side_effects}); "
                "only read-only tools can be registered"
            )
        if tool.name in self._tools:
            raise ValueError(f"Tool {tool.name!r} is already registered")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        """Raises KeyError for an unknown tool."""
        return self._tools[name]

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def catalogue(self) -> str:
        """The planner's view of the tools: name, description, input schema."""
        return "\n\n".join(
            f"{tool.name}: {tool.description}\ninput: "
            + json.dumps(_input_schema(tool), separators=(",", ":"))
            for tool in self._tools.values()
        )


def _input_schema(tool: Tool) -> dict[str, Any]:
    """The input's properties, with references inlined and titles dropped."""
    schema = tool.input_model.model_json_schema()
    defs = schema.get("$defs", {})

    def inline(node: Any) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                return inline(defs[ref.removeprefix("#/$defs/")])
            return {k: inline(v) for k, v in node.items() if k != "title"}
        if isinstance(node, list):
            return [inline(item) for item in node]
        return node

    return cast(dict[str, Any], inline(schema.get("properties", {})))
