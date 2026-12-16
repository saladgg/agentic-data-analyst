"""
Request and response schemas for analysis runs (agent backlog RUN-7,
RUN-9, VAL-1).
"""

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from ai_bi_analytics.agent.models import (
    Caveat,
    Evidence,
    Finding,
    FindingKind,
    Metric,
    PlanPeriod,
    PlanStep,
    PlanVersion,
    Run,
    RunEvent,
    RunStatus,
    Step,
    StepStatus,
)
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
            "budget_exhausted, deadline_exceeded, plan_invalid, tool_failed, "
            "validation_failed, worker_lost or internal."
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
    depends_on: list[str] = Field(description="Steps that run first.")

    @classmethod
    def from_step(cls, step: PlanStep) -> "PlanStepOut":
        return cls(
            id=step.id,
            tool=step.tool,
            input=step.input,
            depends_on=list(step.depends_on),
        )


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
        description=(
            "The current plan's steps; null until the run is planned. "
            "GET /runs/{id}/plan has the full plan and earlier versions."
        )
    )
    plan_version: int = Field(
        description="1 for the first plan, +1 per re-plan; 0 before planning."
    )
    limitation: str | None = Field(
        description=(
            "What the data can't answer, as the planner judged it. A "
            "completed run with no steps has only this."
        )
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
            plan=[PlanStepOut.from_step(s) for s in run.plan.steps]
            if run.plan
            else None,
            plan_version=run.plan_version,
            limitation=run.plan.limitation if run.plan else None,
        )


class RunListItem(RunResponse):
    headline: str | None = Field(
        default=None,
        description=(
            "The run's first finding in one sentence, the same words as in its "
            "report; null until it completes, and when it found nothing."
        ),
    )


class RunListResponse(BaseModel):
    runs: list[RunListItem]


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
            "The tool's output. ask_data: the evidence id, the SQL that ran, "
            "row count, columns and their roles; the rows are at "
            "GET /runs/{id}/evidence/{evidence_id}. compute: the ids of the "
            "metrics it made, at GET /runs/{id}/metrics."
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
        description=(
            "status, plan, step_started, step_finished, validation or cancel_requested."
        )
    )
    payload: dict[str, Any]

    @classmethod
    def from_event(cls, event: RunEvent) -> "EventOut":
        return cls(id=event.id, at=event.at, type=event.type, payload=event.payload)


class EventListResponse(BaseModel):
    events: list[EventOut]
    next_after: int = Field(description="Pass as ?after= to get only newer events.")


class PeriodOut(BaseModel):
    start: date
    end: date

    @classmethod
    def from_period(cls, period: PlanPeriod) -> "PeriodOut":
        return cls(start=period.start, end=period.end)


class PlanOut(BaseModel):
    version: int
    created_at: datetime
    reason: str | None = Field(
        description="Why this plan replaced the previous one (re-plans only)."
    )
    objective_restated: str
    period: PeriodOut | None = Field(
        description="The dates the objective covers, resolved against as_of."
    )
    assumptions: list[str]
    limitation: str | None
    steps: list[PlanStepOut]

    @classmethod
    def from_version(cls, version: PlanVersion) -> "PlanOut":
        plan = version.plan
        return cls(
            version=version.version,
            created_at=version.created_at,
            reason=version.reason,
            objective_restated=plan.objective_restated,
            period=PeriodOut.from_period(plan.period) if plan.period else None,
            assumptions=list(plan.assumptions),
            limitation=plan.limitation,
            steps=[PlanStepOut.from_step(s) for s in plan.steps],
        )


class PlanHistoryResponse(BaseModel):
    current: PlanOut | None = Field(description="Null until the run is planned.")
    superseded: list[PlanOut] = Field(description="Earlier plans, oldest first.")


class ColumnOut(BaseModel):
    name: str
    type: str = Field(description="number, text, date, boolean or null.")


class EvidenceOut(BaseModel):
    """Where one query result came from (the rows are fetched separately)."""

    id: str
    step_id: str
    question: str = Field(description="The question as asked (after any rephrase).")
    sql: str = Field(description="The SQL that ran, with the client's row filters.")
    assumptions: list[str]
    columns: list[ColumnOut]
    roles: dict[str, str] = Field(
        description="The column playing each expected role (period, segment, measure)."
    )
    row_count: int
    truncated: bool
    source: str = Field(description="llm (run for this step) or cache.")
    executed_at: datetime = Field(description="When the query ran.")
    scope_fingerprint: str
    context_fingerprint: str
    sql_model: str | None
    size_bytes: int
    created_at: datetime

    @classmethod
    def fields_from(cls, evidence: Evidence) -> dict[str, Any]:
        return {
            "id": evidence.id,
            "step_id": evidence.step_id,
            "question": evidence.question,
            "sql": evidence.sql,
            "assumptions": list(evidence.assumptions),
            "columns": [ColumnOut(name=c.name, type=c.type) for c in evidence.columns],
            "roles": evidence.roles,
            "row_count": evidence.row_count,
            "truncated": evidence.truncated,
            "source": evidence.source,
            "executed_at": evidence.executed_at,
            "scope_fingerprint": evidence.scope_fingerprint,
            "context_fingerprint": evidence.context_fingerprint,
            "sql_model": evidence.sql_model,
            "size_bytes": evidence.size_bytes,
            "created_at": evidence.created_at,
        }

    @classmethod
    def from_evidence(cls, evidence: Evidence) -> "EvidenceOut":
        return cls(**cls.fields_from(evidence))


class EvidenceListResponse(BaseModel):
    evidence: list[EvidenceOut]


class EvidenceDetail(EvidenceOut):
    rows: list[dict[str, Any]] = Field(
        description=(
            "The result. Exact numbers are decimal strings and dates ISO "
            "strings; `columns` gives each column's type."
        )
    )

    @classmethod
    def from_evidence(cls, evidence: Evidence) -> "EvidenceDetail":
        return cls(**cls.fields_from(evidence), rows=list(evidence.rows))


class CaveatOut(BaseModel):
    code: str = Field(description="Stable, e.g. missing_periods or stale_evidence.")
    message: str

    @classmethod
    def all_from(cls, caveats: tuple[Caveat, ...]) -> list["CaveatOut"]:
        return [cls(code=c.code, message=c.message) for c in caveats]


class DenominatorOut(BaseModel):
    label: str
    value: str


class MetricOut(BaseModel):
    """One exact number, or the reason it is undefined."""

    id: str
    step_id: str
    op: str
    name: str = Field(
        description=(
            "total, share, value, abs_change, pct_change, count, min, max, "
            "mean or median."
        )
    )
    value: str | None = Field(description="A decimal string; null if undefined.")
    undefined: str | None = Field(
        description=(
            "zero_denominator, negative_denominator, missing_value or no_values."
        )
    )
    unit: str = Field(description="measure (the measure's own), percent or count.")
    measure: str
    segment: str | None = Field(description="Null: over all segments.")
    period: str | None = Field(description='e.g. "2025-12" or "2025-07/2025-12".')
    comparison_period: str | None
    denominator: DenominatorOut | None
    evidence_ids: list[str]
    source_metric_id: str | None = Field(description="rank: the metric it picked.")
    params: dict[str, Any]
    caveats: list[CaveatOut]

    @classmethod
    def from_metric(cls, metric: Metric) -> "MetricOut":
        return cls(
            id=metric.id,
            step_id=metric.step_id,
            op=metric.op,
            name=metric.name,
            value=None if metric.value is None else format(metric.value, "f"),
            undefined=metric.undefined,
            unit=metric.unit,
            measure=metric.measure,
            segment=metric.segment,
            period=metric.period,
            comparison_period=metric.comparison_period,
            denominator=DenominatorOut(**metric.denominator.to_json())
            if metric.denominator
            else None,
            evidence_ids=list(metric.evidence_ids),
            source_metric_id=metric.source_metric_id,
            params=metric.params,
            caveats=CaveatOut.all_from(metric.caveats),
        )


class MetricListResponse(BaseModel):
    metrics: list[MetricOut]


class FindingOut(BaseModel):
    """What the metrics show. Assembled and checked by code, not a model."""

    id: str
    kind: FindingKind
    topic: str = Field(description="e.g. largest_decrease, largest_share or total.")
    measure: str
    segment: str | None
    validated: bool = Field(
        description="False: a check found a wrong number, and the run failed."
    )
    caveats: list[CaveatOut]
    evidence_ids: list[str]
    metrics: list[MetricOut] = Field(description="The headline number first.")

    @classmethod
    def from_finding(cls, finding: Finding, metrics: dict[str, Metric]) -> "FindingOut":
        return cls(
            id=finding.id,
            kind=finding.kind,
            topic=finding.topic,
            measure=finding.measure,
            segment=finding.segment,
            validated=finding.validated,
            caveats=CaveatOut.all_from(finding.caveats),
            evidence_ids=list(finding.evidence_ids),
            metrics=[MetricOut.from_metric(metrics[i]) for i in finding.metric_ids],
        )


class FindingListResponse(BaseModel):
    findings: list[FindingOut]
