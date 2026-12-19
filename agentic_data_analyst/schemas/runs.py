"""
Request and response schemas for analysis runs (agent backlog RUN-7,
RUN-9, VAL-1, HITL-1, HITL-2).
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from agentic_data_analyst.agent.models import (
    Ambiguity,
    Approval,
    ApprovalKind,
    Caveat,
    Clarification,
    Decision,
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
    RunUsage,
    Step,
    StepStatus,
)
from agentic_data_analyst.core.config import get_settings
from agentic_data_analyst.schemas.query import clean_user_text

MAX_ANSWER_LENGTH = 500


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
    plan_approval: bool = Field(
        default=False,
        description=(
            "Wait for your approval before running the plan, and any plan "
            "that replaces it. The run stops in awaiting_approval."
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
            "validation_failed, worker_lost, llm_unavailable, "
            "dependency_unavailable, not_approved or internal. Of a "
            "cancelled run: input_expired, approval_expired or approval_rejected."
        )
    )
    message: str


class TaskUsageOut(BaseModel):
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: str | None


class RunUsageOut(BaseModel):
    input_tokens: int
    output_tokens: int
    ask_data_calls: int
    steps_completed: int
    by_task: dict[str, TaskUsageOut] = Field(
        description=(
            "The tokens by what they were for: plan, sql or narrate. Empty for "
            "runs from before this was recorded."
        )
    )
    estimated_cost_usd: str | None = Field(
        description=(
            "From the server's price list, at the time; null when a model the "
            "run used has no price in it."
        )
    )

    @classmethod
    def from_usage(cls, usage: RunUsage) -> "RunUsageOut":
        return cls(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            ask_data_calls=usage.ask_data_calls,
            steps_completed=usage.steps_completed,
            by_task={
                task: TaskUsageOut(
                    input_tokens=spent.input_tokens,
                    output_tokens=spent.output_tokens,
                    estimated_cost_usd=_usd(spent.cost_usd),
                )
                for task, spent in usage.by_task.items()
            },
            estimated_cost_usd=_usd(usage.cost_usd),
        )


def _usd(cost: Decimal | None) -> str | None:
    return None if cost is None else format(cost, ".6f")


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
    failed or cancelled. In needs_input and awaiting_approval it waits for
    you: ``GET /runs/{id}/oversight`` says for what.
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
        description=(
            "Why the run failed, or was cancelled without a cancel request; "
            "otherwise null."
        )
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
    plan_approval: bool = Field(description="Whether you asked to approve its plans.")
    wait_expires_at: datetime | None = Field(
        description="While it waits for you: when it is cancelled if you don't reply."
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
            usage=RunUsageOut.from_usage(run.usage),
            plan=[PlanStepOut.from_step(s) for s in run.plan.steps]
            if run.plan
            else None,
            plan_version=run.plan_version,
            limitation=run.plan.limitation if run.plan else None,
            plan_approval=run.plan_approval,
            wait_expires_at=run.wait_expires_at,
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
            "status, plan, step_started, step_finished, validation, report, "
            "cancel_requested, clarification_requested, clarification_answered, "
            "approval_requested or approval_decided."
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


class QuestionOut(BaseModel):
    about: Ambiguity
    text: str
    options: list[str] = Field(
        description="Suggested answers; any other text is an answer too."
    )


class ClarificationOut(BaseModel):
    questions: list[QuestionOut]
    asked_at: datetime
    expires_at: datetime
    answers: list[str] | None = Field(
        description="One per question, in order; null until answered."
    )
    answered_at: datetime | None
    answered_by: str | None = Field(description="The client id of the API key.")

    @classmethod
    def from_clarification(cls, asked: Clarification) -> "ClarificationOut":
        return cls(
            questions=[
                QuestionOut(about=q.about, text=q.text, options=list(q.options))
                for q in asked.questions
            ],
            asked_at=asked.asked_at,
            expires_at=asked.expires_at,
            answers=None if asked.answers is None else list(asked.answers),
            answered_at=asked.answered_at,
            answered_by=asked.answered_by,
        )


class ApprovalOut(BaseModel):
    """One plan put to you before it runs, and what was decided."""

    id: str
    kind: ApprovalKind = Field(
        description=(
            "plan (you asked to approve it) or spend (its estimated tokens are "
            "over the server's threshold)."
        )
    )
    reason: str
    plan_version: int
    objective_restated: str
    assumptions: list[str]
    steps: list[PlanStepOut] = Field(
        description="What was put to you; exactly these steps run once approved."
    )
    estimated_tokens: int = Field(
        description=(
            "An estimate of the run's LLM tokens once these steps have run, "
            "those already spent included and the report's text not."
        )
    )
    created_at: datetime
    expires_at: datetime
    decision: Decision | None = Field(
        description=(
            "Null while it waits. expired: nobody decided in time. withdrawn: "
            "the run was cancelled first."
        )
    )
    decided_by: str | None = Field(description="The client id of the API key.")
    decided_at: datetime | None
    comment: str | None

    @classmethod
    def from_approval(cls, approval: Approval) -> "ApprovalOut":
        return cls(
            id=approval.id,
            kind=approval.kind,
            reason=approval.reason,
            plan_version=approval.plan_version,
            objective_restated=approval.plan.objective_restated,
            assumptions=list(approval.plan.assumptions),
            steps=[PlanStepOut.from_step(s) for s in approval.plan.steps],
            estimated_tokens=approval.estimated_tokens,
            created_at=approval.created_at,
            expires_at=approval.expires_at,
            decision=approval.decision,
            decided_by=approval.decided_by,
            decided_at=approval.decided_at,
            comment=approval.comment,
        )


class OversightResponse(BaseModel):
    """What the run asked people, and what they said."""

    clarification: ClarificationOut | None = Field(
        description="Null if it asked nothing."
    )
    approvals: list[ApprovalOut] = Field(description="Oldest first.")


class AnswersRequest(BaseModel):
    answers: list[str] = Field(
        min_length=1,
        max_length=10,
        description=(
            "One per question, in the order asked: an option or your own words, "
            f"at most {MAX_ANSWER_LENGTH} characters each."
        ),
    )

    @field_validator("answers")
    @classmethod
    def clean_answers(cls, values: list[str]) -> list[str]:
        return [
            clean_user_text(v, "each answer", MAX_ANSWER_LENGTH, min_length=1)
            for v in values
        ]


class DecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str | None = Field(
        default=None,
        max_length=MAX_ANSWER_LENGTH,
        description="Kept with the decision. No model reads it.",
    )

    @field_validator("comment")
    @classmethod
    def clean_comment(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return (
            clean_user_text(value, "comment", MAX_ANSWER_LENGTH, min_length=0) or None
        )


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
