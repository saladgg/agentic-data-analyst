"""
The MCP tools. Each one authenticates nothing itself: it is told who is
calling (``principal``), counts the call against that client's rate limit
where the HTTP route does, and calls the same operation as the route
(``api/operations.py``). Errors reach the client as tool errors carrying
the API's code and its client-safe message.
"""

import logging
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import date
from typing import Annotated, Any

from fastapi import HTTPException
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field, ValidationError
from redis.exceptions import RedisError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from agentic_data_analyst.agent.models import RunStatus
from agentic_data_analyst.agent.report.models import Profile
from agentic_data_analyst.agent.service import AgentServices
from agentic_data_analyst.api import operations
from agentic_data_analyst.api.deps import build_query_pipeline
from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.errors import AppError, DependencyUnavailableError
from agentic_data_analyst.core.rate_limiter import enforce_rate_limit
from agentic_data_analyst.core.request_context import bind_request_id, get_request_id
from agentic_data_analyst.core.security import Principal
from agentic_data_analyst.core.telemetry import SERVICE_VERSION
from agentic_data_analyst.db.errors import translate_db_error
from agentic_data_analyst.resources import Resources
from agentic_data_analyst.schemas.catalogue import CatalogueResponse
from agentic_data_analyst.schemas.query import QueryRequest, QueryResponse
from agentic_data_analyst.schemas.runs import (
    AnalysisRequest,
    AnswersRequest,
    DecisionRequest,
    OversightResponse,
    RunResponse,
)
from agentic_data_analyst.services.budget import SpendBudget

logger = logging.getLogger(__name__)

# Rows a question returns unless the caller asks for more (up to
# MAX_RESULT_ROWS): the answer goes into a model's context.
DEFAULT_ROWS = 100
WAITING = {RunStatus.NEEDS_INPUT, RunStatus.AWAITING_APPROVAL}

INSTRUCTIONS = """\
Answers business questions from a PostgreSQL database, read-only, within
what this API key may see.

- describe_scope: the tables and columns you may ask about. Start here.
- ask_data: one question in plain language, answered at once with the SQL
  that ran and its rows. Never write SQL yourself: describe what you want.
- start_analysis: a broader objective, investigated in several steps by a
  separate analysis run. It returns at once; poll get_run until the status
  is completed, failed or cancelled (runs take from seconds to minutes).
- While a run is needs_input or awaiting_approval, get_run shows what it
  asks: reply with answer_questions or decide_plan.
- get_report: a completed run's report, in Markdown. Its numbers were
  computed by code from the query results, not by a model: quote them as
  they are.
"""

Principalizer = Callable[[Context], Principal]
RunId = Annotated[uuid.UUID, Field(description="The run's id, from start_analysis.")]


class RunView(BaseModel):
    run: RunResponse
    oversight: OversightResponse | None = Field(
        default=None,
        description=(
            "While the run waits (needs_input or awaiting_approval): its "
            "questions or the plan it asks you to approve. Null otherwise."
        ),
    )


def _in_thread(work: Callable[[str], object], run_id: str) -> None:
    """AGENT_EXECUTION=inline: carry the run on, as a route's background task does."""
    threading.Thread(
        target=work, args=(run_id,), name=f"inline-{run_id[:8]}", daemon=True
    ).start()


def _problems(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'input'}: {e['msg']}"
        for e in exc.errors()
    )


class Tools:
    """What every tool needs: the settings, resources and who is calling."""

    def __init__(
        self,
        cfg: Settings,
        resources: Callable[[], Resources],
        principal: Principalizer,
    ) -> None:
        self.cfg = cfg
        self.resources = resources
        self.principal = principal

    @property
    def agent(self) -> AgentServices:
        agent = self.resources().agent
        if agent is None:  # the run tools are only registered with runs on
            raise ToolError("not_found: Analysis runs are not enabled.")
        return agent

    @contextmanager
    def call(self, tool: str, ctx: Context, *, limited: bool) -> Iterator[str]:
        """
        Yields the calling client's id. Turns the API's errors into tool
        errors with the same code and message, and counts the call.
        """
        client_id = self.principal(ctx).client_id
        # Over HTTP the request has an id already; over stdio, each call gets one.
        fresh = get_request_id() == "-"
        outcome = "ok"
        with bind_request_id(f"mcp-{uuid.uuid4().hex}") if fresh else nullcontext():
            try:
                if limited:
                    enforce_rate_limit(
                        None, self.resources().redis, self.cfg, f"client:{client_id}"
                    )
                yield client_id
            except ToolError:
                outcome = "error"
                raise
            except Exception as exc:
                error = self._tool_error(exc)
                outcome = error.args[0].split(":", 1)[0]
                if outcome == "internal_error":
                    logger.exception("MCP tool %s failed", tool)
                raise error from exc
            finally:
                metrics.mcp_calls.add(1, {"tool": tool, "outcome": outcome})

    @staticmethod
    def _tool_error(exc: Exception) -> ToolError:
        if isinstance(exc, ValidationError):
            return ToolError(f"invalid_input: {_problems(exc)}")
        if isinstance(exc, HTTPException) and exc.status_code == 429:
            retry = (exc.headers or {}).get("Retry-After", "a few")
            return ToolError(
                f"rate_limited: Rate limit exceeded. Try again in {retry} seconds."
            )
        if isinstance(exc, DBAPIError):
            exc = translate_db_error(exc)
        elif isinstance(exc, RedisError):
            exc = DependencyUnavailableError()
        if isinstance(exc, AppError):
            return ToolError(f"{exc.code}: {exc.public_message}")
        return ToolError("internal_error: Internal server error.")

    @contextmanager
    def session(self) -> Iterator[Session]:
        db = self.resources().session_factory()
        try:
            yield db
        finally:
            db.close()

    # -- the tools ------------------------------------------------------

    def describe_scope(self, ctx: Context) -> CatalogueResponse:
        with (
            self.call("describe_scope", ctx, limited=False) as client,
            self.session() as db,
        ):
            pipeline = build_query_pipeline(self.cfg, self.resources())
            return operations.describe_scope(pipeline, db, client)

    def ask_data(
        self,
        question: Annotated[
            str, Field(description="A question about the data, in plain language.")
        ],
        ctx: Context,
        limit: Annotated[
            int,
            Field(description="Most rows to return (at most MAX_RESULT_ROWS).", ge=1),
        ] = DEFAULT_ROWS,
        explain: Annotated[
            bool,
            Field(description="Also explain the result in words: one more model call."),
        ] = False,
    ) -> QueryResponse:
        with self.call("ask_data", ctx, limited=True) as client, self.session() as db:
            resources = self.resources()
            request = QueryRequest(question=question, limit=limit, explain=explain)
            return operations.ask(
                build_query_pipeline(self.cfg, resources),
                resources.audit,
                self.cfg,
                db,
                client_id=client,
                request=request,
                endpoint="mcp",
            )

    def start_analysis(
        self,
        objective: Annotated[
            str,
            Field(description="What to find out, in plain language."),
        ],
        ctx: Context,
        as_of: Annotated[
            date | None,
            Field(
                description=(
                    "The date periods like 'the last six months' end at. "
                    "Default: today (UTC)."
                )
            ),
        ] = None,
        plan_approval: Annotated[
            bool,
            Field(
                description="Wait for approval (decide_plan) before running the plan."
            ),
        ] = False,
    ) -> RunResponse:
        with self.call("start_analysis", ctx, limited=True) as client:
            request = AnalysisRequest(
                objective=objective, as_of=as_of, plan_approval=plan_approval
            )
            budget = SpendBudget(self.resources().redis, self.cfg)
            run, _ = operations.start_analysis(
                self.agent,
                self.cfg,
                budget,
                client_id=client,
                request=request,
                schedule=_in_thread,
            )
            return run

    def get_run(self, run_id: RunId, ctx: Context) -> RunView:
        with self.call("get_run", ctx, limited=False) as client:
            run = operations.run_status(self.agent, client, str(run_id))
            waiting = run.status in WAITING
            return RunView(
                run=run,
                oversight=operations.oversight(self.agent, client, str(run_id))
                if waiting
                else None,
            )

    def answer_questions(
        self,
        run_id: RunId,
        answers: Annotated[
            list[str],
            Field(
                description=(
                    "One per question, in the order asked: one of its options, "
                    "or your own words."
                )
            ),
        ],
        ctx: Context,
    ) -> RunResponse:
        with self.call("answer_questions", ctx, limited=True) as client:
            return operations.answer(
                self.agent,
                self.cfg,
                client_id=client,
                run_id=str(run_id),
                request=AnswersRequest(answers=answers),
                schedule=_in_thread,
            )

    def decide_plan(
        self,
        run_id: RunId,
        approval_id: Annotated[
            uuid.UUID, Field(description="The approval's id, from get_run.")
        ],
        approve: Annotated[
            bool,
            Field(description="true runs the plan as shown; false cancels the run."),
        ],
        ctx: Context,
        comment: Annotated[
            str | None, Field(description="Kept with the decision.")
        ] = None,
    ) -> RunResponse:
        with self.call("decide_plan", ctx, limited=True) as client:
            decision = "approve" if approve else "reject"
            return operations.decide(
                self.agent,
                self.cfg,
                client_id=client,
                run_id=str(run_id),
                approval_id=str(approval_id),
                request=DecisionRequest(decision=decision, comment=comment),
                schedule=_in_thread,
            )

    def get_report(
        self,
        run_id: RunId,
        ctx: Context,
        profile: Annotated[
            Profile,
            Field(
                description=(
                    "analyst: everything, with method and queries. executive: "
                    "the summary, findings and recommendations."
                )
            ),
        ] = Profile.ANALYST,
    ) -> str:
        with self.call("get_report", ctx, limited=False) as client:
            return operations.report_text(
                self.agent,
                client,
                str(run_id),
                profile,
                operations.ReportFormat.MARKDOWN,
            )


READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITES = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)


def build_mcp_server(
    cfg: Settings,
    resources: Callable[[], Resources],
    principal: Principalizer,
) -> MCPServer:
    """
    Args:
        resources: The app's, once it has started.
        principal: Who is calling, from the request or the process.
    """
    tools = Tools(cfg, resources, principal)
    server = MCPServer(
        name=cfg.app_name,
        title="Data analyst",
        version=SERVICE_VERSION,
        instructions=INSTRUCTIONS,
    )
    register: list[tuple[Callable[..., Any], str, ToolAnnotations]] = [
        (
            tools.describe_scope,
            "The tables and columns you may ask about, with their descriptions, "
            "and example questions.",
            READ_ONLY,
        ),
        (
            tools.ask_data,
            "Answers one question about the data at once: the SQL that ran "
            "(read-only, checked), its rows and any assumptions made.",
            READ_ONLY,
        ),
    ]
    if cfg.agent_enabled:
        register += [
            (
                tools.start_analysis,
                "Starts an analysis of a broader objective: planned, run step by "
                "step, checked, and written up as a report. Returns at once; "
                "poll get_run.",
                WRITES,
            ),
            (
                tools.get_run,
                "A run's status, usage and error, and while it waits, what it "
                "asks you.",
                READ_ONLY,
            ),
            (
                tools.answer_questions,
                "Answers the questions of a run in needs_input.",
                WRITES,
            ),
            (
                tools.decide_plan,
                "Approves or rejects the plan of a run in awaiting_approval.",
                WRITES,
            ),
            (
                tools.get_report,
                "A completed run's report, in Markdown.",
                READ_ONLY,
            ),
        ]
    for fn, description, annotations in register:
        server.add_tool(fn, description=description, annotations=annotations)
    return server
