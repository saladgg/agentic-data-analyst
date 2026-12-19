"""
What a client can do, whatever it speaks: the HTTP routes and the MCP
tools (agent backlog MCP-1, decision D-12) both call these, so neither holds
logic of its own. Authentication and the rate limit stay with each
transport; the client id passed in here is the authenticated one.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy.orm import Session

from agentic_data_analyst.agent.models import Run
from agentic_data_analyst.agent.report.models import Profile, Report
from agentic_data_analyst.agent.report.render import render_html, render_markdown
from agentic_data_analyst.agent.service import (
    AgentServices,
    answer_run,
    decide_approval,
    generate_report,
    submit_run,
)
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.errors import ReportNotFoundError, UnsafeSQLError
from agentic_data_analyst.schemas.catalogue import (
    CatalogueColumn,
    CatalogueResponse,
    CatalogueTable,
)
from agentic_data_analyst.schemas.query import QueryRequest, QueryResponse
from agentic_data_analyst.schemas.runs import (
    AnalysisRequest,
    AnswersRequest,
    ApprovalOut,
    ClarificationOut,
    DecisionRequest,
    OversightResponse,
    RunResponse,
)
from agentic_data_analyst.services.audit import AuditLog, audited
from agentic_data_analyst.services.budget import SpendBudget
from agentic_data_analyst.services.pipeline import QueryPipeline
from agentic_data_analyst.services.schema_loader import QueryScope

# Runs a run's next part later, for AGENT_EXECUTION=inline: FastAPI's
# background tasks, or a thread.
Schedule = Callable[[Callable[[str], object], str], object]


def describe_scope(
    pipeline: QueryPipeline, db: Session, client_id: str
) -> CatalogueResponse:
    """
    The client's own view: the same scope the guard enforces, so nothing
    it may not query is named, and the example questions it covers.
    """
    scope = pipeline.scope(db, client_id)
    return CatalogueResponse(
        tables=[
            CatalogueTable(
                name=name,
                description=scope.table_comments.get(name),
                columns=[
                    CatalogueColumn(
                        name=column,
                        description=scope.column_comments.get(name, {}).get(column),
                    )
                    for column, _type in columns
                ],
            )
            for name, columns in scope.columns.items()
        ],
        questions=[
            example.question
            for example in pipeline.context.examples
            if _covered(example.sql, scope, pipeline)
        ],
    )


def _covered(sql: str, scope: QueryScope, pipeline: QueryPipeline) -> bool:
    try:
        pipeline.guard.check(sql, scope)
    except UnsafeSQLError:
        return False
    return True


def ask(
    pipeline: QueryPipeline,
    audit: AuditLog | None,
    cfg: Settings,
    db: Session,
    *,
    client_id: str,
    request: QueryRequest,
    endpoint: str,
) -> QueryResponse:
    """One question, answered and audited as ``endpoint``."""
    with audited(
        audit,
        cfg,
        client_id=client_id,
        endpoint=endpoint,
        question=request.question,
    ) as record:
        return pipeline.run(
            request.question,
            db=db,
            client_id=client_id,
            explain=request.explain,
            limit=request.limit,
            record=record,
        )


def _resume_inline(
    agent: AgentServices, cfg: Settings, run: Run, schedule: Schedule
) -> None:
    """Without a worker, the API process carries the run on itself."""
    if cfg.agent_execution == "inline" and not run.is_terminal:
        schedule(agent.worker.run_inline, run.id)


def start_analysis(
    agent: AgentServices,
    cfg: Settings,
    budget: SpendBudget,
    *,
    client_id: str,
    request: AnalysisRequest,
    schedule: Schedule,
    idempotency_key: str | None = None,
) -> tuple[RunResponse, bool]:
    """
    Queues a run, unless the client's daily token budget is used up.
    Returns it and whether it is new (False: an Idempotency-Key repeat).
    """
    budget.check(client_id)
    run, created = submit_run(
        agent,
        cfg,
        client_id=client_id,
        objective=request.objective,
        as_of=request.as_of or datetime.now(UTC).date(),
        plan_approval=request.plan_approval,
        idempotency_key=idempotency_key,
    )
    if created:
        _resume_inline(agent, cfg, run, schedule)
    return RunResponse.from_run(run), created


def run_status(agent: AgentServices, client_id: str, run_id: str) -> RunResponse:
    return RunResponse.from_run(agent.store.get_run(client_id, run_id))


def oversight(agent: AgentServices, client_id: str, run_id: str) -> OversightResponse:
    """The questions and plans the run put to the client, and the replies."""
    asked = agent.store.get_clarification(client_id, run_id)
    approvals = agent.store.list_approvals(client_id, run_id)
    return OversightResponse(
        clarification=ClarificationOut.from_clarification(asked) if asked else None,
        approvals=[ApprovalOut.from_approval(a) for a in approvals],
    )


def answer(
    agent: AgentServices,
    cfg: Settings,
    *,
    client_id: str,
    run_id: str,
    request: AnswersRequest,
    schedule: Schedule,
) -> RunResponse:
    run = answer_run(agent, client_id=client_id, run_id=run_id, answers=request.answers)
    _resume_inline(agent, cfg, run, schedule)
    return RunResponse.from_run(run)


def decide(
    agent: AgentServices,
    cfg: Settings,
    *,
    client_id: str,
    run_id: str,
    approval_id: str,
    request: DecisionRequest,
    schedule: Schedule,
) -> RunResponse:
    run, _ = decide_approval(
        agent,
        client_id=client_id,
        run_id=run_id,
        approval_id=approval_id,
        approve=request.decision == "approve",
        comment=request.comment,
    )
    _resume_inline(agent, cfg, run, schedule)
    return RunResponse.from_run(run)


class ReportFormat(StrEnum):
    JSON = "json"
    MARKDOWN = "markdown"
    HTML = "html"


RENDERERS: dict[ReportFormat, Callable[[Report], str]] = {
    ReportFormat.MARKDOWN: render_markdown,
    ReportFormat.HTML: render_html,
}


def stored_report(
    agent: AgentServices, client_id: str, run_id: str, profile: Profile
) -> Report:
    """
    The stored report of a completed run. 404 until it has completed, and
    for a profile nobody has made yet.
    """
    return agent.store.get_report(client_id, run_id, profile)


def report_text(
    agent: AgentServices,
    client_id: str,
    run_id: str,
    profile: Profile,
    fmt: ReportFormat,
) -> str:
    """
    A completed run's report as Markdown or HTML. A profile other than the
    stored one is made from it on the way: no query, no model.

    Raises:
        RunNotFoundError, ReportNotFoundError (the run hasn't completed).
    """
    try:
        report = stored_report(agent, client_id, run_id, profile)
    except ReportNotFoundError:
        report, _ = generate_report(agent, client_id, run_id, profile)
    return RENDERERS[fmt](report)
