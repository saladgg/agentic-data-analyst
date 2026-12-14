"""
Analysis runs: the domain model (agent backlog RUN-1).

A run turns an objective into a plan of steps and executes them. Its
status moves through a fixed transition table; anything else is a bug, so
``check_transition`` raises rather than letting a run reach an
inconsistent state.

Phase 1 runs a fixed one-step plan (the objective asked as one question).
The planner, analysis and report states (``needs_input``,
``awaiting_approval``, ``replanning``, ``analysing``, ``reporting``) are
added to the table with the phases that use them; see
docs/todos/02_agentic_data_analyst.md §6.2.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any


class RunStatus(StrEnum):
    QUEUED = "queued"
    PLANNING = "planning"
    EXECUTING = "executing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL = frozenset({RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED})
ACTIVE = frozenset(RunStatus) - TERMINAL

TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.QUEUED: frozenset(
        {RunStatus.PLANNING, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.PLANNING: frozenset(
        {RunStatus.EXECUTING, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.EXECUTING: frozenset(
        {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.COMPLETED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
}


class IllegalTransitionError(RuntimeError):
    """A run was asked to move between states the table doesn't connect."""


def check_transition(current: RunStatus, target: RunStatus) -> None:
    if target not in TRANSITIONS[current]:
        raise IllegalTransitionError(f"{current} -> {target} is not allowed")


class StepStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class RunErrorCode(StrEnum):
    """Why a run failed (``Run.error_code``); stable, client-visible."""

    BUDGET_EXHAUSTED = "budget_exhausted"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    TOOL_FAILED = "tool_failed"
    WORKER_LOST = "worker_lost"
    INTERNAL = "internal"


# RunStoppedError code for a cancellation (it ends in CANCELLED, not FAILED).
CANCELLED_CODE = "cancelled"


@dataclass(frozen=True)
class RunUsage:
    """What a run has spent, persisted on the run row after every step."""

    input_tokens: int = 0
    output_tokens: int = 0
    ask_data_calls: int = 0
    steps_completed: int = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True)
class PlanStep:
    id: str
    tool: str
    input: dict[str, Any]


@dataclass(frozen=True)
class Plan:
    steps: tuple[PlanStep, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "steps": [
                {"id": s.id, "tool": s.tool, "input": dict(s.input)} for s in self.steps
            ]
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Plan":
        return cls(
            tuple(PlanStep(s["id"], s["tool"], dict(s["input"])) for s in data["steps"])
        )


ASK_DATA = "ask_data"


def single_question_plan(objective: str) -> Plan:
    """Phase 1's fixed plan: ask the objective as one question (RUN-8)."""
    return Plan((PlanStep("s1", ASK_DATA, {"question": objective}),))


@dataclass(frozen=True)
class Run:
    id: str
    client_id: str
    status: RunStatus
    objective: str
    as_of: date
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    cancel_requested_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None
    plan: Plan | None = None
    usage: RunUsage = field(default_factory=RunUsage)
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    lease_expiries: int = 0
    trace_context: dict[str, str] = field(default_factory=dict)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL


@dataclass(frozen=True)
class Step:
    run_id: str
    step_id: str
    position: int
    tool: str
    input: dict[str, Any]
    status: StepStatus
    started_at: datetime
    finished_at: datetime | None = None
    output: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class RunEvent:
    """One row of a run's append-only history (decision D-9)."""

    id: int
    run_id: str
    at: datetime
    type: str
    payload: dict[str, Any]
