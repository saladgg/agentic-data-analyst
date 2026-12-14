"""
Request and response schemas for analysis runs (agent backlog RUN-7).
"""

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from ai_bi_analytics.agent.models import Run, RunEvent, RunStatus, Step, StepStatus
from ai_bi_analytics.core.config import get_settings
from ai_bi_analytics.schemas.query import clean_user_text


class AnalysisRequest(BaseModel):
    objective: str = Field(
        description=(
            "What to find out, in plain language. Control characters are "
            "removed; length is limited by AGENT_MAX_OBJECTIVE_LENGTH."
        ),
        examples=["What was total revenue by country in 2025?"],
    )
    as_of: date | None = Field(
        default=None,
        description=(
            "The date relative periods ('the last six months') are measured "
            "from. Defaults to today (UTC) and is recorded on the run, so "
            "the analysis can be reproduced."
        ),
    )

    @field_validator("objective")
    @classmethod
    def clean_objective(cls, value: str) -> str:
        return clean_user_text(
            value, "objective", get_settings().agent_max_objective_length
        )


class RunErrorOut(BaseModel):
    code: str = Field(
        description=(
            "budget_exhausted, deadline_exceeded, tool_failed, worker_lost or internal."
        )
    )
    message: str


class RunUsageOut(BaseModel):
    input_tokens: int
    output_tokens: int
    ask_data_calls: int
    steps_completed: int


class PlanStepOut(BaseModel):
    id: str
    tool: str
    input: dict[str, Any]


class RunResponse(BaseModel):
    """
    A run's state. Poll it (or its events) until ``status`` is completed,
    failed or cancelled.
    """

    id: str
    status: RunStatus
    objective: str
    as_of: date
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    cancel_requested: bool
    error: RunErrorOut | None = Field(
        description="Why the run failed (failed runs only)."
    )
    usage: RunUsageOut
    plan: list[PlanStepOut] | None = Field(
        description="The steps the run will take; null until it is planned."
    )

    @classmethod
    def from_run(cls, run: Run) -> "RunResponse":
        return cls(
            id=run.id,
            status=run.status,
            objective=run.objective,
            as_of=run.as_of,
            created_at=run.created_at,
            started_at=run.started_at,
            finished_at=run.finished_at,
            cancel_requested=run.cancel_requested_at is not None,
            error=RunErrorOut(code=run.error_code, message=run.error_message or "")
            if run.error_code
            else None,
            usage=RunUsageOut(
                input_tokens=run.usage.input_tokens,
                output_tokens=run.usage.output_tokens,
                ask_data_calls=run.usage.ask_data_calls,
                steps_completed=run.usage.steps_completed,
            ),
            plan=[
                PlanStepOut(id=s.id, tool=s.tool, input=s.input) for s in run.plan.steps
            ]
            if run.plan
            else None,
        )


class RunListResponse(BaseModel):
    runs: list[RunResponse]


class StepOut(BaseModel):
    step_id: str
    position: int
    tool: str
    input: dict[str, Any]
    status: StepStatus
    started_at: datetime
    finished_at: datetime | None
    output: dict[str, Any] | None = Field(
        description=(
            "ask_data: the query result (sql, result, row_count, truncated, "
            "assumptions, source)."
        )
    )
    error: RunErrorOut | None
    input_tokens: int
    output_tokens: int

    @classmethod
    def from_step(cls, step: Step) -> "StepOut":
        return cls(
            step_id=step.step_id,
            position=step.position,
            tool=step.tool,
            input=step.input,
            status=step.status,
            started_at=step.started_at,
            finished_at=step.finished_at,
            output=step.output,
            error=RunErrorOut(code=step.error_code, message=step.error_message or "")
            if step.error_code
            else None,
            input_tokens=step.input_tokens,
            output_tokens=step.output_tokens,
        )


class StepListResponse(BaseModel):
    steps: list[StepOut]


class EventOut(BaseModel):
    id: int
    at: datetime
    type: str = Field(
        description="status, plan, step_started, step_finished or cancel_requested."
    )
    payload: dict[str, Any]

    @classmethod
    def from_event(cls, event: RunEvent) -> "EventOut":
        return cls(id=event.id, at=event.at, type=event.type, payload=event.payload)


class EventListResponse(BaseModel):
    events: list[EventOut]
    next_after: int = Field(description="Pass as ?after= to get only newer events.")
