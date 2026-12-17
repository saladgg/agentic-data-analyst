"""
Analysis runs (agent backlog RUN-7, RUN-9, VAL-1, RPT-6, HITL-1, HITL-2).
Mounted under /api/v1 only when AGENT_ENABLED.

Submitting, cancelling, deleting, answering, deciding and generating a
report count against the client's rate limit. Reading a run doesn't: clients poll, and
a poll is a single indexed read. Every read is scoped to the calling
client; another client's run is 404.
"""

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query, Response

from ai_bi_analytics.agent.models import RunStatus
from ai_bi_analytics.agent.report.models import Profile, Report
from ai_bi_analytics.agent.report.phrases import plain, statement
from ai_bi_analytics.agent.report.render import render_html, render_markdown
from ai_bi_analytics.agent.service import (
    AgentServices,
    answer_run,
    decide_approval,
    generate_report,
    submit_run,
)
from ai_bi_analytics.agent.service import cancel_run as cancel
from ai_bi_analytics.agent.service import delete_run as delete
from ai_bi_analytics.api.deps import (
    get_agent,
    get_app_settings,
    get_spend_budget,
    rate_limited_client,
    verify_api_key,
)
from ai_bi_analytics.core.config import Settings
from ai_bi_analytics.core.security import Principal
from ai_bi_analytics.schemas.errors import RUN_ERROR_RESPONSES
from ai_bi_analytics.schemas.runs import (
    AnalysisRequest,
    AnswersRequest,
    ApprovalOut,
    ClarificationOut,
    DecisionRequest,
    EventListResponse,
    EventOut,
    EvidenceDetail,
    EvidenceListResponse,
    EvidenceOut,
    FindingListResponse,
    FindingOut,
    MetricListResponse,
    MetricOut,
    OversightResponse,
    PlanHistoryResponse,
    PlanOut,
    RunListItem,
    RunListResponse,
    RunResponse,
    StepListResponse,
    StepOut,
)
from ai_bi_analytics.services.budget import SpendBudget

router = APIRouter(tags=["runs"], responses=RUN_ERROR_RESPONSES)

IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        max_length=128,
        pattern=r"^[A-Za-z0-9._:-]+$",
        description=(
            "Makes a retried submission return the original run instead of "
            "starting another. Reusing a key with a different body is 422."
        ),
    ),
]


@router.post(
    "/runs",
    status_code=202,
    response_model=RunResponse,
    responses={
        200: {
            "model": RunResponse,
            "description": "A repeat of an earlier Idempotency-Key.",
        }
    },
)
def create_run(
    payload: AnalysisRequest,
    response: Response,
    background: BackgroundTasks,
    idempotency_key: IdempotencyKey = None,
    principal: Principal = Depends(rate_limited_client),
    agent: AgentServices = Depends(get_agent),
    budget: SpendBudget = Depends(get_spend_budget),
    cfg: Settings = Depends(get_app_settings),
) -> RunResponse:
    """
    Queues an analysis and returns at once; poll ``GET /runs/{id}``. The
    client's daily token budget must not be used up already.
    """
    budget.check(principal.client_id)
    run, created = submit_run(
        agent,
        cfg,
        client_id=principal.client_id,
        objective=payload.objective,
        as_of=payload.as_of or datetime.now(UTC).date(),
        plan_approval=payload.plan_approval,
        idempotency_key=idempotency_key,
    )
    response.headers["Location"] = f"/api/v1/runs/{run.id}"
    if not created:
        response.status_code = 200
        response.headers["Idempotent-Replayed"] = "true"
    elif cfg.agent_execution == "inline":
        background.add_task(agent.worker.run_inline, run.id)
    return RunResponse.from_run(run)


@router.get("/runs", response_model=RunListResponse)
def list_runs(
    status: RunStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    principal: Principal = Depends(verify_api_key),
    agent: AgentServices = Depends(get_agent),
) -> RunListResponse:
    """The client's runs, newest first, each with its main finding."""
    runs = agent.store.list_runs(principal.client_id, status=status, limit=limit)
    completed = [r.id for r in runs if r.status is RunStatus.COMPLETED]
    found = agent.store.headlines(principal.client_id, completed)
    headlines = {i: plain(statement(*finding)) for i, finding in found.items()}
    return RunListResponse(
        runs=[
            RunListItem(
                **RunResponse.from_run(r).model_dump(), headline=headlines.get(r.id)
            )
            for r in runs
        ]
    )


@router.get("/runs/{run_id}", response_model=RunResponse)
def get_run(
    run_id: uuid.UUID,
    principal: Principal = Depends(verify_api_key),
    agent: AgentServices = Depends(get_agent),
) -> RunResponse:
    return RunResponse.from_run(agent.store.get_run(principal.client_id, str(run_id)))


@router.get("/runs/{run_id}/steps", response_model=StepListResponse)
def get_steps(
    run_id: uuid.UUID,
    principal: Principal = Depends(verify_api_key),
    agent: AgentServices = Depends(get_agent),
) -> StepListResponse:
    """Each executed step with its output (ask_data: points at its evidence)."""
    steps = agent.store.list_steps(principal.client_id, str(run_id))
    return StepListResponse(steps=[StepOut.from_step(s) for s in steps])


@router.get("/runs/{run_id}/plan", response_model=PlanHistoryResponse)
def get_plan(
    run_id: uuid.UUID,
    principal: Principal = Depends(verify_api_key),
    agent: AgentServices = Depends(get_agent),
) -> PlanHistoryResponse:
    """The current plan and the ones re-planning replaced."""
    versions = agent.store.list_plans(principal.client_id, str(run_id))
    plans = [PlanOut.from_version(v) for v in versions]
    return PlanHistoryResponse(
        current=plans[-1] if plans else None, superseded=plans[:-1]
    )


@router.get("/runs/{run_id}/evidence", response_model=EvidenceListResponse)
def list_evidence(
    run_id: uuid.UUID,
    principal: Principal = Depends(verify_api_key),
    agent: AgentServices = Depends(get_agent),
) -> EvidenceListResponse:
    """The query results the run relied on, with provenance (no rows)."""
    evidence = agent.store.list_evidence(principal.client_id, str(run_id))
    return EvidenceListResponse(
        evidence=[EvidenceOut.from_evidence(e) for e in evidence]
    )


@router.get("/runs/{run_id}/evidence/{evidence_id}", response_model=EvidenceDetail)
def get_evidence(
    run_id: uuid.UUID,
    evidence_id: uuid.UUID,
    principal: Principal = Depends(verify_api_key),
    agent: AgentServices = Depends(get_agent),
) -> EvidenceDetail:
    """One query result, with its rows."""
    evidence = agent.store.get_evidence(
        principal.client_id, str(run_id), str(evidence_id)
    )
    return EvidenceDetail.from_evidence(evidence)


@router.get("/runs/{run_id}/metrics", response_model=MetricListResponse)
def list_metrics(
    run_id: uuid.UUID,
    principal: Principal = Depends(verify_api_key),
    agent: AgentServices = Depends(get_agent),
) -> MetricListResponse:
    """Every number the run computed, with the evidence behind it."""
    metrics = agent.store.list_metrics(principal.client_id, str(run_id))
    return MetricListResponse(metrics=[MetricOut.from_metric(m) for m in metrics])


@router.get("/runs/{run_id}/findings", response_model=FindingListResponse)
def list_findings(
    run_id: uuid.UUID,
    principal: Principal = Depends(verify_api_key),
    agent: AgentServices = Depends(get_agent),
) -> FindingListResponse:
    """What the run found, once it has finished; empty until then."""
    findings = agent.store.list_findings(principal.client_id, str(run_id))
    metrics = {
        m.id: m for m in agent.store.list_metrics(principal.client_id, str(run_id))
    }
    return FindingListResponse(
        findings=[FindingOut.from_finding(f, metrics) for f in findings]
    )


class ReportFormat(StrEnum):
    JSON = "json"
    MARKDOWN = "markdown"
    HTML = "html"


RENDERERS = {
    ReportFormat.MARKDOWN: (render_markdown, "text/markdown", "md"),
    ReportFormat.HTML: (render_html, "text/html", "html"),
}


@router.get(
    "/runs/{run_id}/report",
    response_model=Report,
    responses={
        200: {
            "description": "The report; Markdown and HTML come as downloads.",
            "content": {"text/markdown": {}, "text/html": {}},
        }
    },
)
def get_report(
    run_id: uuid.UUID,
    format: ReportFormat = ReportFormat.JSON,
    profile: Profile = Profile.ANALYST,
    principal: Principal = Depends(verify_api_key),
    agent: AgentServices = Depends(get_agent),
) -> Report | Response:
    """
    The run's report, rendered from what is stored. 404 until the run has
    completed. Every run gets the ``analyst`` profile; POST makes others.
    """
    report = agent.store.get_report(principal.client_id, str(run_id), profile)
    if format is ReportFormat.JSON:
        return report
    render, media_type, extension = RENDERERS[format]
    # A download, not a page: this origin's CSP blocks the page's charts,
    # and the file carries its own.
    filename = f"report-{run_id}-{profile}.{extension}"
    return Response(
        render(report),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/runs/{run_id}/report",
    status_code=201,
    response_model=Report,
    responses={200: {"model": Report, "description": "That report already existed."}},
)
def create_report(
    run_id: uuid.UUID,
    response: Response,
    profile: Profile = Profile.EXECUTIVE,
    principal: Principal = Depends(rate_limited_client),
    agent: AgentServices = Depends(get_agent),
) -> Report:
    """Makes another profile from the stored report: no query, no model."""
    report, created = generate_report(agent, principal.client_id, str(run_id), profile)
    if not created:
        response.status_code = 200
    return report


@router.get("/runs/{run_id}/events", response_model=EventListResponse)
def get_events(
    run_id: uuid.UUID,
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    principal: Principal = Depends(verify_api_key),
    agent: AgentServices = Depends(get_agent),
) -> EventListResponse:
    """The run's history, oldest first. Poll with ``after=next_after``."""
    events = agent.store.list_events(
        principal.client_id, str(run_id), after=after, limit=limit
    )
    return EventListResponse(
        events=[EventOut.from_event(e) for e in events],
        next_after=events[-1].id if events else after,
    )


@router.get("/runs/{run_id}/oversight", response_model=OversightResponse)
def get_oversight(
    run_id: uuid.UUID,
    principal: Principal = Depends(verify_api_key),
    agent: AgentServices = Depends(get_agent),
) -> OversightResponse:
    """The questions and plans the run put to you, and your replies."""
    asked = agent.store.get_clarification(principal.client_id, str(run_id))
    approvals = agent.store.list_approvals(principal.client_id, str(run_id))
    return OversightResponse(
        clarification=ClarificationOut.from_clarification(asked) if asked else None,
        approvals=[ApprovalOut.from_approval(a) for a in approvals],
    )


@router.post("/runs/{run_id}/input", status_code=202, response_model=RunResponse)
def answer_questions(
    run_id: uuid.UUID,
    payload: AnswersRequest,
    background: BackgroundTasks,
    principal: Principal = Depends(rate_limited_client),
    agent: AgentServices = Depends(get_agent),
    cfg: Settings = Depends(get_app_settings),
) -> RunResponse:
    """
    Answers a run in needs_input, which then plans with the answers. 409
    when it isn't waiting for them any more.
    """
    run = answer_run(
        agent,
        client_id=principal.client_id,
        run_id=str(run_id),
        answers=payload.answers,
    )
    if cfg.agent_execution == "inline":
        background.add_task(agent.worker.run_inline, run.id)
    return RunResponse.from_run(run)


@router.post(
    "/runs/{run_id}/approvals/{approval_id}",
    status_code=202,
    response_model=RunResponse,
)
def decide(
    run_id: uuid.UUID,
    approval_id: uuid.UUID,
    payload: DecisionRequest,
    background: BackgroundTasks,
    principal: Principal = Depends(rate_limited_client),
    agent: AgentServices = Depends(get_agent),
    cfg: Settings = Depends(get_app_settings),
) -> RunResponse:
    """
    Approves the plan a run in awaiting_approval waits with, and runs it
    exactly as shown, or rejects it, which cancels the run. Final either
    way: 409 once it is decided, expired or cancelled.
    """
    run, _ = decide_approval(
        agent,
        client_id=principal.client_id,
        run_id=str(run_id),
        approval_id=str(approval_id),
        approve=payload.decision == "approve",
        comment=payload.comment,
    )
    if cfg.agent_execution == "inline" and not run.is_terminal:
        background.add_task(agent.worker.run_inline, run.id)
    return RunResponse.from_run(run)


@router.post("/runs/{run_id}/cancel", status_code=202, response_model=RunResponse)
def cancel_run(
    run_id: uuid.UUID,
    principal: Principal = Depends(rate_limited_client),
    agent: AgentServices = Depends(get_agent),
) -> RunResponse:
    """
    A queued or waiting run is cancelled at once; a running one stops before its next
    step or LLM call. 409 when the run has already finished.
    """
    run = cancel(agent, client_id=principal.client_id, run_id=str(run_id))
    return RunResponse.from_run(run)


@router.delete("/runs/{run_id}", status_code=204)
def delete_run(
    run_id: uuid.UUID,
    principal: Principal = Depends(rate_limited_client),
    agent: AgentServices = Depends(get_agent),
) -> None:
    """
    Deletes a finished run and everything it stored: plans, query results,
    figures, report. 409 while it is unfinished. Can't be undone.
    """
    delete(agent, client_id=principal.client_id, run_id=str(run_id))
