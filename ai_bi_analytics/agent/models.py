"""
Analysis runs: the domain model (agent backlog RUN-1).

A run turns an objective into a plan of steps and executes them. Its
status moves through a fixed transition table; anything else is a bug, so
``check_transition`` raises rather than letting a run reach an
inconsistent state.

    queued ─► planning ─► executing ─► analysing ─► reporting ─► completed
                              │  ▲
                              ▼  │
                          replanning
    any non-terminal ─► failed | cancelled

A planner turns the objective into a ``Plan``; a failed data step can send
the run back for a bounded number of re-plans (agent backlog PLAN-4).
Every run passes through ``analysing``, where code assembles findings from
the computed metrics and validates them, so a run can't complete with a
critical validation failure (invariant I-9), then through ``reporting``,
which writes its report. ``needs_input`` and ``awaiting_approval`` are
added with the phase that uses them; see docs/todos/02_agentic_data_analyst.md §6.2.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any


class RunStatus(StrEnum):
    QUEUED = "queued"
    PLANNING = "planning"
    EXECUTING = "executing"
    REPLANNING = "replanning"
    ANALYSING = "analysing"
    REPORTING = "reporting"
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
        {
            RunStatus.REPLANNING,
            RunStatus.ANALYSING,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }
    ),
    RunStatus.REPLANNING: frozenset(
        {RunStatus.EXECUTING, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.ANALYSING: frozenset(
        {RunStatus.REPORTING, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.REPORTING: frozenset(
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
    PLAN_INVALID = "plan_invalid"
    TOOL_FAILED = "tool_failed"
    VALIDATION_FAILED = "validation_failed"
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
    # The tool's arguments, validated against its input model.
    input: dict[str, Any]
    # Steps that must complete first (this plan's, or earlier plans').
    depends_on: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tool": self.tool,
            "input": dict(self.input),
            "depends_on": list(self.depends_on),
        }


@dataclass(frozen=True)
class PlanPeriod:
    """The dates the objective is about, resolved against ``as_of``."""

    start: date
    end: date

    def to_json(self) -> dict[str, str]:
        return {"from": self.start.isoformat(), "to": self.end.isoformat()}


@dataclass(frozen=True)
class Plan:
    steps: tuple[PlanStep, ...]
    objective_restated: str = ""
    assumptions: tuple[str, ...] = ()
    # Set when the data can't answer (part of) the objective. A plan with
    # no steps and a limitation completes with that limitation.
    limitation: str | None = None
    # None when the objective isn't about a period.
    period: PlanPeriod | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "objective_restated": self.objective_restated,
            "period": self.period.to_json() if self.period else None,
            "assumptions": list(self.assumptions),
            "limitation": self.limitation,
            "steps": [s.to_json() for s in self.steps],
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Plan":
        """Reads stored plans, including Phase 1's ``{"steps": [...]}`` ones."""
        period = data.get("period")
        return cls(
            steps=tuple(
                PlanStep(
                    s["id"],
                    s["tool"],
                    dict(s["input"]),
                    tuple(s.get("depends_on", ())),
                )
                for s in data["steps"]
            ),
            objective_restated=data.get("objective_restated", ""),
            assumptions=tuple(data.get("assumptions", ())),
            limitation=data.get("limitation"),
            period=PlanPeriod(
                date.fromisoformat(period["from"]), date.fromisoformat(period["to"])
            )
            if period
            else None,
        )


ASK_DATA = "ask_data"
COMPUTE = "compute"
DESCRIBE_SCOPE = "describe_scope"


def single_question_plan(objective: str) -> Plan:
    """Ask the objective as one question: Phase 1's fixed plan (RUN-8)."""
    return Plan((PlanStep("s1", ASK_DATA, {"question": objective}),))


@dataclass(frozen=True)
class PlanVersion:
    """One plan a run had; later versions supersede earlier ones."""

    version: int
    plan: Plan
    created_at: datetime
    # Why this plan replaced the previous one (None for the first).
    reason: str | None = None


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
    plan_version: int = 0
    usage: RunUsage = field(default_factory=RunUsage)
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    lease_expiries: int = 0
    trace_context: dict[str, str] = field(default_factory=dict)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL

    @property
    def replans(self) -> int:
        return max(self.plan_version - 1, 0)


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


@dataclass(frozen=True)
class Column:
    name: str
    # number, text, date, boolean or null (all values null).
    type: str


@dataclass(frozen=True)
class Evidence:
    """
    One query result a run relied on, with where it came from (agent
    backlog EVD-1). Immutable once written. Rows hold JSON values: exact
    numbers (Postgres ``numeric``) are decimal strings and dates ISO
    strings; ``columns`` says which is which.
    """

    id: str
    run_id: str
    client_id: str
    step_id: str
    question: str
    sql: str
    assumptions: tuple[str, ...]
    columns: tuple[Column, ...]
    rows: tuple[dict[str, Any], ...]
    row_count: int
    truncated: bool
    source: str
    executed_at: datetime
    scope_fingerprint: str
    context_fingerprint: str
    sql_model: str | None
    size_bytes: int
    created_at: datetime
    # The result columns playing each role the step expected (TOOL-4).
    roles: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Caveat:
    """Something a reader must know about a number; ``code`` is stable."""

    code: str
    message: str

    def to_json(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


class Unit(StrEnum):
    # The measure's own unit (whatever the column holds: money, orders).
    MEASURE = "measure"
    PERCENT = "percent"
    COUNT = "count"


class Undefined(StrEnum):
    """Why a metric has no value. Never inf, NaN or a guessed zero."""

    ZERO_DENOMINATOR = "zero_denominator"
    NEGATIVE_DENOMINATOR = "negative_denominator"
    MISSING_VALUE = "missing_value"
    NO_VALUES = "no_values"


@dataclass(frozen=True)
class Denominator:
    """What a percentage is a percentage of."""

    label: str
    value: Decimal

    def to_json(self) -> dict[str, str]:
        return {"label": self.label, "value": format(self.value, "f")}


@dataclass(frozen=True)
class Metric:
    """
    One exact number computed from evidence (agent backlog CALC-1), or the
    reason it has none. Immutable once written. ``id`` is unique in the run.
    """

    id: str
    run_id: str
    client_id: str
    step_id: str
    op: str
    # total, share, value, abs_change, pct_change, count, min, max, mean
    # or median.
    name: str
    measure: str
    unit: Unit
    evidence_ids: tuple[str, ...]
    created_at: datetime
    value: Decimal | None = None
    undefined: Undefined | None = None
    # None: over every segment (or the data has none).
    segment: str | None = None
    # A period ("2025-12") or a range ("2025-07/2025-12").
    period: str | None = None
    comparison_period: str | None = None
    denominator: Denominator | None = None
    # The metric a ranking picked.
    source_metric_id: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    caveats: tuple[Caveat, ...] = ()

    def __post_init__(self) -> None:
        if (self.value is None) == (self.undefined is None):
            raise ValueError("a metric has a value or a reason it is undefined")
        if self.value is not None and not self.value.is_finite():
            raise ValueError("a metric's value must be finite")
        if not self.evidence_ids:
            raise ValueError("a metric needs evidence")


class FindingKind(StrEnum):
    OBSERVATION = "observation"
    COMPARISON = "comparison"
    ANOMALY = "anomaly"
    LIMITATION = "limitation"


@dataclass(frozen=True)
class Finding:
    """
    What the metrics show (agent backlog VAL-1). Built by code, never by a
    model; the first metric is the headline. A finding without a metric or
    evidence can't be constructed.
    """

    id: str
    run_id: str
    client_id: str
    kind: FindingKind
    # What it says: largest_decrease, largest_share, total, undefined, ...
    topic: str
    measure: str
    metric_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    created_at: datetime
    segment: str | None = None
    validated: bool = False
    caveats: tuple[Caveat, ...] = ()

    def __post_init__(self) -> None:
        if not self.metric_ids or not self.evidence_ids:
            raise ValueError("a finding needs at least one metric and its evidence")
