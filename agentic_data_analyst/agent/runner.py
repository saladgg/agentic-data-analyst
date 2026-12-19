"""
Executes a claimed run (agent backlog RUN-1, RUN-4 to RUN-6, PLAN-4,
VAL-2, RPT-3, RPT-4, HITL-1, HITL-2).

    queued ─► planning ─► executing ─► analysing ─► reporting ─► completed
                             │  ▲
                             ▼  │
                         replanning        (at most AGENT_MAX_REPLANS)
    planning ─► needs_input                (then back to planning)
    planning | replanning ─► awaiting_approval      (then executing)
    any non-terminal ─► failed | cancelled

The planner turns the objective into a validated plan (agent/planner.py).
Its steps run one at a time, in dependency order, each through a tool
from the registry (agent/tools). When a step fails in a way a different
question might avoid (a query the guard rejected or the database failed,
an answer without the expected shape or without a period a computation
needs), the run goes back to the planner
with what it has learned so far: summaries of the evidence gathered and
the failure. Other failures fail the run.

An outage is neither: when the model, the database or Redis is
unavailable, the call is tried again, up to ``AGENT_MAX_RETRIES`` times with
backoff, within the run's deadline (RELY-1). Nothing else is: a rejected
query or plan, or a used-up budget or quota, would only fail again.

A run stops to wait for a person in two places. The planner may ask about
an ambiguous objective, once. And a plan goes to the client for approval
before any of its steps run if the request said so, if its estimated
tokens are over ``AGENT_APPROVAL_TOKEN_THRESHOLD``, or if it replaces a
plan that was approved. Waiting ends this runner's part: it gives the
lease up, and nothing here moves a waiting run on. The answer or the
decision does (``RunStore.answer``, ``decide``), and a worker then claims
the run in the state that left it in. A rejected run is ``cancelled``,
which is terminal. Before executing, the runner checks once more that the
plan is the one approved, word for word.

When the steps are done, code assembles findings from the computed metrics
(agent/findings.py) and checks them against the evidence
(agent/validation.py). A wrong number fails the run: it can't complete
with a critical validation failure (invariant I-9).

Then the report (agent/report): a model phrases the findings, code checks
the text and fills in the numbers. If the model is unavailable, its text
is rejected twice or the run is out of tokens or time, fixed phrases take
its place: by then the findings are validated, and a run that has them
always gets a report. Only cancelling stops it.

Every state change goes through ``RunStore.transition``, which checks the
transition table and that this runner still holds the lease. Each step's
row, the run's usage and any evidence are persisted before the next step
starts, so a run picked up by another worker continues from its last
completed step instead of repeating it.

Before every step and every LLM call (``GuardedProvider``) the runner
re-reads the run and stops it if the client cancelled it, if it is out of
tokens or time (``RunBudget``), or if another worker took it over. A step
that is already waiting on the database or the model finishes first;
``DB_STATEMENT_TIMEOUT_MS`` and ``LLM_TIMEOUT_SECONDS`` bound that wait.

The only data access is through the tools, and ``ask_data`` only calls
``QueryPipeline.run`` (decision D-2): the SQL guard, scope, row filters,
cost gate, daily budget and audit log apply exactly as they do for
``/api/v1/query``.
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import cast

import redis
from opentelemetry import propagate, trace
from opentelemetry.trace import Link
from sqlalchemy.orm import Session, sessionmaker

from agentic_data_analyst.agent.budget import GuardedProvider, RunBudget
from agentic_data_analyst.agent.findings import assemble
from agentic_data_analyst.agent.models import (
    CANCELLED_CODE,
    COMPUTE,
    WAITING,
    ApprovalKind,
    Decision,
    Evidence,
    Metric,
    Plan,
    PlanStep,
    Run,
    RunErrorCode,
    RunStatus,
    Step,
    StepStatus,
)
from agentic_data_analyst.agent.outcome import record_end
from agentic_data_analyst.agent.planner import (
    Planner,
    PlanningFailedError,
    PlanRequest,
    renumber,
    topological_order,
)
from agentic_data_analyst.agent.report.build import build_report
from agentic_data_analyst.agent.report.facts import ReportFacts
from agentic_data_analyst.agent.report.models import ModelIds, Report
from agentic_data_analyst.agent.report.narrator import (
    Narration,
    NarrationRequest,
    narrate,
)
from agentic_data_analyst.agent.spend import Task, cost_usd
from agentic_data_analyst.agent.store import Analysis, RunStore, StaleRunError
from agentic_data_analyst.agent.summary import (
    summarise,
    summarise_failure,
    summarise_metrics,
)
from agentic_data_analyst.agent.tools import (
    StepResult,
    ToolContext,
    ToolError,
    ToolErrorCode,
    ToolRegistry,
    default_registry,
    tool_error,
)
from agentic_data_analyst.agent.validation import validate_findings
from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.errors import AppError, RunStoppedError
from agentic_data_analyst.core.request_context import bind_run
from agentic_data_analyst.core.retry import backoff_seconds
from agentic_data_analyst.services.access_policy import AccessPolicy
from agentic_data_analyst.services.audit import AuditLog
from agentic_data_analyst.services.budget import SpendBudget
from agentic_data_analyst.services.cache import ResultCache
from agentic_data_analyst.services.llm_client import LLMClient, LLMUsage
from agentic_data_analyst.services.pipeline import QueryPipeline
from agentic_data_analyst.services.query_executor import CostLimits, QueryExecutor
from agentic_data_analyst.services.schema_loader import QueryScope, SchemaProvider
from agentic_data_analyst.services.semantic_context import SemanticContext
from agentic_data_analyst.services.sql_validator import SQLGuard

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)

PipelineBuilder = Callable[[LLMClient], QueryPipeline]
RETRY_BASE_SECONDS = 1.0


def run_code(code: str, otherwise: RunErrorCode) -> RunErrorCode:
    """An outage ends a run under its own name, wherever in the run it was."""
    outages = (RunErrorCode.LLM_UNAVAILABLE, RunErrorCode.DEPENDENCY_UNAVAILABLE)
    return RunErrorCode(code) if code in outages else otherwise


def pipeline_builder(
    cfg: Settings,
    *,
    schema: SchemaProvider,
    redis_client: redis.Redis,
    context: SemanticContext,
    access: AccessPolicy | None,
) -> PipelineBuilder:
    """
    The same pipeline ``/api/v1/query`` gets (api/deps.py), around a
    run's guarded LLM client. No cursors: a run never pages; a truncated
    result says so in the step's output.
    """

    def build(llm: LLMClient) -> QueryPipeline:
        return QueryPipeline(
            cfg=cfg,
            llm=llm,
            schema=schema,
            guard=SQLGuard(cfg.max_result_rows),
            executor=QueryExecutor(
                cfg.max_result_rows,
                CostLimits(cfg.max_query_cost, cfg.max_query_rows_estimate),
            ),
            cache=ResultCache(redis_client, cfg),
            context=context,
            budget=SpendBudget(redis_client, cfg),
            access=access,
        )

    return build


@dataclass
class RunnerDeps:
    cfg: Settings
    store: RunStore
    session_factory: sessionmaker[Session]
    llm: LLMClient
    build_pipeline: PipelineBuilder
    audit: AuditLog | None = None
    registry: ToolRegistry = field(default_factory=default_registry)
    budget: RunBudget = field(init=False)
    planner: Planner = field(init=False)
    sleep: Callable[[float], None] = time.sleep

    def __post_init__(self) -> None:
        self.budget = RunBudget.from_settings(self.cfg)
        self.planner = Planner(
            self.registry, self.budget, self.cfg.agent_ask_data_token_estimate
        )


class _Replan(Exception):
    """A step failed in a way a different plan may avoid."""

    def __init__(self, run: Run, step: PlanStep, error: ToolError) -> None:
        super().__init__(error.message)
        self.run = run
        self.step = step
        self.error = error


def trace_links(carrier: dict[str, str]) -> list[Link]:
    """Links the run's span to the request that submitted it."""
    span_context = trace.get_current_span(propagate.extract(carrier)).get_span_context()
    return [Link(span_context)] if span_context.is_valid else []


class RunRunner:
    def __init__(self, deps: RunnerDeps, owner: str) -> None:
        self.deps = deps
        self.owner = owner

    @property
    def store(self) -> RunStore:
        return self.deps.store

    def execute(self, run: Run, stop: threading.Event | None = None) -> Run:
        """
        Advances a claimed run until it finishes or waits for a person, or
        until ``stop`` is set (between steps; the caller then releases the
        lease).
        """
        with (
            bind_run(run.id),
            tracer.start_as_current_span(
                "agent.run", links=trace_links(run.trace_context)
            ) as span,
        ):
            span.set_attribute("aibi.run.id", run.id)
            span.set_attribute("aibi.client_id", run.client_id)
            try:
                run = self._advance(run, stop)
            except StaleRunError:
                logger.warning("Lost the run's lease; another worker has it")
                return run
            except RunStoppedError as exc:
                run = self._stop(run, exc)
            except Exception:
                logger.exception("Run failed unexpectedly")
                run = self._finish(
                    self.store.reload(run),
                    RunStatus.FAILED,
                    RunErrorCode.INTERNAL,
                    "The run failed unexpectedly.",
                )
            span.set_attribute("aibi.run.status", run.status.value)
        if run.is_terminal:
            record_end(run)
        return run

    def _advance(self, run: Run, stop: threading.Event | None) -> Run:
        if run.lease_expiries >= self.deps.cfg.agent_max_attempts:
            raise RunStoppedError(
                RunErrorCode.WORKER_LOST,
                "The run was interrupted too many times and was stopped.",
            )
        while True:
            if run.status is RunStatus.QUEUED:
                run = self.store.transition(run, RunStatus.PLANNING, self.owner)
            if run.status is RunStatus.PLANNING:
                if run.plan is None:
                    run = self._plan(run)
                if run.status is RunStatus.PLANNING:  # it has a plan
                    run = self._start_plan(run)
            if run.status is RunStatus.REPLANNING:
                # Already re-planned if the current plan has no failed step
                # (a worker stopped between saving the plan and moving on).
                if self._unresolved_failures(run):
                    run = self._plan(run)
                run = self._start_plan(run)
            if run.status in WAITING:
                return run
            if run.status is RunStatus.ANALYSING:
                run = self._analyse(run)
                if run.status is not RunStatus.REPORTING:
                    return run
            if run.status is RunStatus.REPORTING:
                return self._report(run)
            try:
                run = self._execute(run, stop)
                if run.status is RunStatus.EXECUTING:  # asked to stop
                    return run
            except _Replan as replan:
                run = replan.run
                if run.replans >= self.deps.cfg.agent_max_replans:
                    raise RunStoppedError(
                        RunErrorCode.TOOL_FAILED,
                        f"Step {replan.step.id} failed: {replan.error.message}",
                    ) from replan
                run = self.store.transition(run, RunStatus.REPLANNING, self.owner)

    def _execute(self, run: Run, stop: threading.Event | None) -> Run:
        plan = cast(Plan, run.plan)
        self._require_approved(run)
        done = self.store.completed_step_ids(run)
        for position, step in enumerate(topological_order(plan.steps)):
            if step.id in done:
                continue
            if stop is not None and stop.is_set():
                return run
            run = self._checkpoint(run)
            run = self._run_step(run, step, position)
        return self.store.transition(run, RunStatus.ANALYSING, self.owner)

    def _checkpoint(self, run: Run, in_flight_tokens: int = 0) -> Run:
        """Stops the run if it was cancelled, taken over, or is out of budget."""
        fresh = self.store.reload(run)
        if fresh.lease_owner != self.owner:
            raise StaleRunError(f"run {run.id} is no longer held by {self.owner}")
        if fresh.cancel_requested_at is not None:
            raise RunStoppedError(CANCELLED_CODE, "The run was cancelled.")
        self.deps.budget.check(
            fresh.usage,
            started_at=cast(datetime, fresh.clock_started_at),
            now=self.store.clock(),
            in_flight_tokens=in_flight_tokens,
        )
        return fresh

    def _guarded_llm(self, run: Run) -> tuple[LLMClient, GuardedProvider]:
        """An LLM client that checks the run before every call it makes."""

        def before_llm_call() -> None:
            self._check_step(run, guarded)

        guarded = GuardedProvider(
            self.deps.llm.provider,
            before_llm_call,
            lambda attempt: self._wait_to_retry(
                run, attempt, ToolErrorCode.LLM_UNAVAILABLE
            ),
        )
        return LLMClient(guarded, self.deps.cfg), guarded

    # ------------------------------------------------------------------
    # Outages (RELY-1)
    # ------------------------------------------------------------------

    def _wait_to_retry(self, run: Run, attempt: int, code: ToolErrorCode) -> bool:
        """Waits before another try; False when there is none left or no time."""
        if attempt >= self.deps.cfg.agent_max_retries:
            return False
        delay = backoff_seconds(attempt, RETRY_BASE_SECONDS)
        deadline = self.deps.budget.deadline(cast(datetime, run.clock_started_at))
        if self.store.clock() + timedelta(seconds=delay) >= deadline:
            return False
        logger.warning("%s: trying again in %.1f s", code.value, delay)
        metrics.agent_retries.add(1, {"code": code.value})
        self.deps.sleep(delay)
        return True

    def _with_retries[T](
        self, run: Run, guarded: GuardedProvider, call: Callable[[], T]
    ) -> T:
        """``call``, again when the database or Redis was unavailable."""
        attempt = 0
        while True:
            try:
                return call()
            except (RunStoppedError, StaleRunError):
                raise
            except Exception as exc:
                error = tool_error(exc)
                if (
                    error is None
                    or error.code is not ToolErrorCode.DEPENDENCY_UNAVAILABLE
                    or not self._wait_to_retry(run, attempt, error.code)
                ):
                    raise
            attempt += 1
            self._check_step(run, guarded)

    # ------------------------------------------------------------------
    # Planning
    # ------------------------------------------------------------------

    def _unresolved_failures(self, run: Run) -> list[str]:
        """Failure summaries of the current plan's steps that never succeeded."""
        plan_ids = {s.id for s in run.plan.steps} if run.plan else set()
        done = self.store.completed_step_ids(run)
        limit = self.deps.cfg.agent_summary_max_chars
        return [
            summarise_failure(step, max_chars=limit)
            for step in self.store.failed_steps(run)
            if step.step_id in plan_ids and step.step_id not in done
        ]

    def _plan(self, run: Run) -> Run:
        """
        Plans the run (again), with what earlier steps found. The run
        returned has the plan, or is in ``needs_input``.
        """
        cfg = self.deps.cfg
        failures = self._unresolved_failures(run)
        completed = self.store.completed_steps(run)
        llm, guarded = self._guarded_llm(run)
        pipeline = self.deps.build_pipeline(llm)
        scope = self._scope(run, pipeline, guarded)
        request = PlanRequest(
            objective=run.objective,
            as_of=run.as_of,
            scope_description=scope.description,
            glossary=pipeline.context.glossary_text,
            evidence=tuple(
                summarise(e, max_chars=cfg.agent_summary_max_chars)
                for e in self.store.run_evidence(run)
            )
            + self._computed(run, completed),
            failures=tuple(failures),
            clarification=self.store.get_clarification(run.client_id, run.id),
        )
        done = {
            s.step_id: PlanStep(s.step_id, s.tool, dict(s.input)) for s in completed
        }
        with tracer.start_as_current_span("agent.plan") as span:
            span.set_attribute("aibi.plan.version", run.plan_version + 1)
            try:
                plan, spent = self.deps.planner.make_plan(
                    llm, request, usage=run.usage, available=done
                )
            except PlanningFailedError as exc:
                self._charge(run, Task.PLAN, exc.usage)
                raise RunStoppedError(RunErrorCode.PLAN_INVALID, exc.message) from exc
            except RunStoppedError:
                self._charge(run, Task.PLAN, guarded.usage)
                raise
            except AppError as exc:  # the model was unavailable or refused
                self._charge(run, Task.PLAN, guarded.usage)
                raise RunStoppedError(
                    run_code(exc.code, RunErrorCode.PLAN_INVALID),
                    f"The planner couldn't produce a plan: {exc.public_message}",
                ) from exc
            span.set_attribute("aibi.plan.steps", len(plan.steps))
        cost = self._count_spend(Task.PLAN, spent)
        if plan.questions:
            run = self.store.ask(
                run,
                self.owner,
                plan.questions,
                ttl=self._input_ttl,
                input_tokens=spent.input_tokens,
                output_tokens=spent.output_tokens,
                cost=cost,
            )
            metrics.agent_oversight.add(
                1, {"kind": "clarification", "outcome": "asked"}
            )
            return run
        taken = {*done, *(s.step_id for s in self.store.failed_steps(run))}
        return self.store.save_plan(
            run,
            renumber(plan, taken),
            self.owner,
            reason="; ".join(failures) if failures else None,
            input_tokens=spent.input_tokens,
            output_tokens=spent.output_tokens,
            cost=cost,
        )

    def _scope(
        self, run: Run, pipeline: QueryPipeline, guarded: GuardedProvider
    ) -> QueryScope:
        """The data the client may query, read from the database."""

        def read() -> QueryScope:
            with self.deps.session_factory() as db:
                return pipeline.scope(db, run.client_id)

        try:
            return self._with_retries(run, guarded, read)
        except (RunStoppedError, StaleRunError):
            raise
        except Exception as exc:
            error = tool_error(exc)
            if error is None:
                raise
            raise RunStoppedError(
                run_code(error.code, RunErrorCode.PLAN_INVALID),
                f"The data to plan with couldn't be read: {error.message}",
            ) from exc

    # ------------------------------------------------------------------
    # Approval
    # ------------------------------------------------------------------

    @property
    def _input_ttl(self) -> timedelta:
        return timedelta(seconds=self.deps.cfg.agent_input_ttl_seconds)

    def _start_plan(self, run: Run) -> Run:
        """On to executing the current plan, or to wait for its approval."""
        plan = cast(Plan, run.plan)
        estimate = self.deps.planner.estimate(plan, run.usage)
        threshold = self.deps.cfg.agent_approval_token_threshold
        kind, reasons = ApprovalKind.PLAN, []
        if run.plan_approval:
            reasons.append("You asked to approve the plan before it runs.")
        if 0 < threshold < estimate:
            kind = ApprovalKind.SPEND
            reasons.append(
                f"The analysis is estimated at {estimate} tokens, over the "
                f"{threshold} that need no approval."
            )
        if self.store.list_approvals(run.client_id, run.id):
            reasons.append("This plan replaces the one you approved: a step failed.")
        # A plan without steps only says what the data can't answer.
        if not reasons or not plan.steps:
            return self.store.transition(run, RunStatus.EXECUTING, self.owner)
        run = self.store.request_approval(
            self._checkpoint(run),
            self.owner,
            kind=kind,
            reason=" ".join(reasons),
            estimated_tokens=estimate,
            ttl=self._input_ttl,
        )
        metrics.agent_oversight.add(1, {"kind": kind.value, "outcome": "asked"})
        return run

    def _require_approved(self, run: Run) -> None:
        """
        The last check before steps run. ``_start_plan`` and the store
        already see to it, so a failure here is a bug or a changed row.
        """
        approvals = self.store.list_approvals(run.client_id, run.id)
        plan = cast(Plan, run.plan)
        if not plan.steps or not (approvals or run.plan_approval):
            return
        latest = approvals[-1] if approvals else None
        if (
            latest is None
            or latest.decision is not Decision.APPROVED
            or latest.plan_version != run.plan_version
            or latest.plan != plan
        ):
            logger.error("Refused to execute a plan that wasn't approved")
            raise RunStoppedError(
                RunErrorCode.NOT_APPROVED,
                "The plan isn't the one that was approved, so it wasn't run.",
            )

    def _computed(self, run: Run, completed: list[Step]) -> tuple[str, ...]:
        """Summaries of the metrics completed compute steps made."""
        metrics = self._metrics_by_step(run)
        return tuple(
            summarise_metrics(
                step,
                metrics[step.step_id],
                max_chars=self.deps.cfg.agent_summary_max_chars,
            )
            for step in completed
            if step.tool == COMPUTE
        )

    def _charge(self, run: Run, task: Task, usage: LLMUsage) -> None:
        if usage.input_tokens or usage.output_tokens:
            self.store.add_usage(
                run,
                self.owner,
                task,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cost=self._count_spend(task, usage),
            )

    def _count_spend(self, task: Task, usage: LLMUsage) -> Decimal | None:
        """Adds the spend to the metrics; returns its estimated cost."""
        for type_, tokens in (
            ("input", usage.input_tokens),
            ("output", usage.output_tokens),
        ):
            metrics.agent_run_tokens.add(tokens, {"task": task.value, "type": type_})
        cost = cost_usd(self.deps.cfg, task, usage)
        if cost is not None:
            metrics.agent_run_cost.add(float(cost), {"task": task.value})
        return cost

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------

    def _run_step(self, run: Run, step: PlanStep, position: int) -> Run:
        with (
            bind_run(run.id, step.id),
            tracer.start_as_current_span("agent.step") as span,
        ):
            span.set_attribute("aibi.step.id", step.id)
            span.set_attribute("aibi.step.tool", step.tool)
            self.deps.budget.check_step(run.usage, step.tool)
            tool = self.deps.registry.get(step.tool)
            self.store.start_step(run, step, position, self.owner)
            llm, guarded = self._guarded_llm(run)
            started_at = cast(datetime, run.clock_started_at)
            ctx = ToolContext(
                cfg=self.deps.cfg,
                client_id=run.client_id,
                run_id=run.id,
                step_id=step.id,
                as_of=run.as_of,
                deadline=min(
                    self.deps.budget.deadline(started_at),
                    self.store.clock() + timedelta(seconds=tool.timeout_seconds),
                ),
                clock=self.store.clock,
                sessions=self.deps.session_factory,
                pipeline=self.deps.build_pipeline(llm),
                audit=self.deps.audit,
                checkpoint=lambda: self._check_step(run, guarded),
                save_evidence=lambda evidence: self._save_evidence(run, evidence),
                load_step=lambda step_id: self._load_step(run, step_id),
                save_metrics=lambda metrics: self.store.add_metrics(
                    run, self.owner, metrics
                ),
                may_follow_up=self._may_follow_up(run),
            )
            try:
                args = tool.input_model.model_validate(step.input)
                output = self._with_retries(run, guarded, lambda: tool.run(args, ctx))
            except RunStoppedError as exc:
                self._fail_step(run, step, guarded.usage, exc.code, exc.public_message)
                raise
            except StaleRunError:
                raise
            except Exception as exc:
                error = tool_error(exc)
                if error is None:
                    self._fail_step(
                        run, step, guarded.usage, RunErrorCode.INTERNAL, "Failed."
                    )
                    raise
                failed = self._fail_step(
                    run, step, guarded.usage, error.code, error.message
                )
                if error.replannable:
                    raise _Replan(failed, step, error) from exc
                raise RunStoppedError(
                    run_code(error.code, RunErrorCode.TOOL_FAILED),
                    f"Step {step.id} failed: {error.message}",
                ) from exc
            span.set_attribute("aibi.step.outcome", "ok")
            metrics.agent_steps.add(1, {"tool": step.tool, "outcome": "ok"})
            return self.store.finish_step(
                run,
                step,
                self.owner,
                status=StepStatus.COMPLETED,
                input_tokens=guarded.usage.input_tokens,
                output_tokens=guarded.usage.output_tokens,
                cost=self._count_spend(Task.SQL, guarded.usage),
                output=output.model_dump(mode="json"),
            )

    def _check_step(self, run: Run, guarded: GuardedProvider) -> None:
        self._checkpoint(run, guarded.usage.input_tokens + guarded.usage.output_tokens)

    def _save_evidence(self, run: Run, evidence: Evidence) -> None:
        limit = self.deps.cfg.agent_max_evidence_bytes
        if not self.store.add_evidence(run, self.owner, evidence, max_run_bytes=limit):
            raise RunStoppedError(
                RunErrorCode.BUDGET_EXHAUSTED,
                f"The run's evidence reached its size limit ({limit} bytes).",
            )

    def _metrics_by_step(self, run: Run) -> dict[str, tuple[Metric, ...]]:
        by_step: dict[str, tuple[Metric, ...]] = {}
        for metric in self.store.run_metrics(run):
            by_step[metric.step_id] = (*by_step.get(metric.step_id, ()), metric)
        return by_step

    def _results(self, run: Run) -> dict[str, StepResult]:
        """What each completed step produced, by step id."""
        evidence = {e.id: e for e in self.store.run_evidence(run)}
        metrics = self._metrics_by_step(run)
        return {
            step.step_id: StepResult(
                step_id=step.step_id,
                tool=step.tool,
                # The evidence the step's output names: an attempt that
                # crashed before finishing may have left another row.
                evidence=evidence.get((step.output or {}).get("evidence_id", "")),
                period_hint=(step.input.get("expects") or {}).get("period"),
                metrics=metrics.get(step.step_id, ()),
            )
            for step in self.store.completed_steps(run)
        }

    def _load_step(self, run: Run, step_id: str) -> StepResult:
        return self._results(run)[step_id]

    def _may_follow_up(self, run: Run) -> bool:
        """Whether a step may ask for missing data: once, if there's room."""
        asked = any(
            step.error_code == ToolErrorCode.INSUFFICIENT_EVIDENCE
            for step in self.store.failed_steps(run)
        )
        return (
            not asked
            and run.replans < self.deps.cfg.agent_max_replans
            and run.usage.ask_data_calls < self.deps.budget.max_ask_data_calls
        )

    def _fail_step(
        self, run: Run, step: PlanStep, usage: LLMUsage, code: str, message: str
    ) -> Run:
        trace.get_current_span().set_attribute("aibi.step.outcome", code)
        metrics.agent_steps.add(1, {"tool": step.tool, "outcome": code})
        return self.store.finish_step(
            run,
            step,
            self.owner,
            status=StepStatus.FAILED,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost=self._count_spend(Task.SQL, usage),
            error_code=code,
            error_message=message,
        )

    # ------------------------------------------------------------------
    # Analysis
    # ------------------------------------------------------------------

    def _analyse(self, run: Run) -> Run:
        """
        Assembles and validates the findings, and moves on with them, or
        ends the run if one is wrong. Nothing is stored until then, so a
        resumed run just does it again.
        """
        run = self._checkpoint(run)
        with tracer.start_as_current_span("agent.analyse") as span:
            now = self.store.clock()
            found = self.store.run_metrics(run)
            validation = validate_findings(
                assemble(found, now=now),
                found,
                [r for r in self._results(run).values() if r.evidence is not None],
                period=cast(Plan, run.plan).period,
                as_of=run.as_of,
                now=now,
                max_evidence_age=timedelta(
                    seconds=self.deps.cfg.agent_max_evidence_age_seconds
                ),
            )
            span.set_attribute("aibi.findings", len(validation.findings))
            for check in validation.checks:
                metrics.agent_validations.add(
                    1, {"check": check.name, "outcome": check.outcome}
                )
        analysis = Analysis(
            validation.findings, [c.to_json() for c in validation.checks]
        )
        if not validation.failures:
            return self.store.transition(
                run, RunStatus.REPORTING, self.owner, analysis=analysis
            )
        failed = ", ".join(c.name for c in validation.failures)
        logger.error("Run failed validation: %s", failed)
        return self._finish(
            run,
            RunStatus.FAILED,
            RunErrorCode.VALIDATION_FAILED,
            f"The findings didn't pass validation ({failed}).",
            analysis,
        )

    # ------------------------------------------------------------------
    # Report
    # ------------------------------------------------------------------

    def _report(self, run: Run) -> Run:
        """Writes the report and completes the run with it."""
        started = time.perf_counter()
        with tracer.start_as_current_span("agent.report") as span:
            facts = ReportFacts(
                run=run,
                plan=cast(Plan, run.plan),
                steps=self.store.completed_steps(run),
                results=self._results(run),
                findings=self.store.run_findings(run),
                metrics={m.id: m for m in self.store.run_metrics(run)},
            )
            narration, usage = self._narrate(run, facts)
            report = build_report(
                facts,
                narration,
                models=self._model_ids(facts, narration),
                usage=usage,
                now=self.store.clock(),
                max_bytes=self.deps.cfg.agent_max_report_bytes,
            )
            source = report.metadata.narrative.source
            span.set_attribute("aibi.report.narrative", source)
        metrics.agent_reports.add(
            1, {"narrative": source, "reason": narration.fallback_reason or "ok"}
        )
        metrics.agent_report_duration.record(time.perf_counter() - started)
        return self._finish(run, RunStatus.COMPLETED, report=report)

    def _narrate(self, run: Run, facts: ReportFacts) -> tuple[Narration, LLMUsage]:
        """The narrator's prose, or why there is none, and what it cost."""
        llm, guarded = self._guarded_llm(run)
        request = NarrationRequest(facts)
        try:
            self._checkpoint(run)
            if not request.worth_narrating:
                return Narration(fallback_reason="no_findings"), guarded.usage
            narration = narrate(llm, request)
        except RunStoppedError as exc:
            if exc.code == CANCELLED_CODE:
                self._charge(run, Task.NARRATE, guarded.usage)
                raise
            narration = Narration(fallback_reason=exc.code)
        except AppError:
            logger.warning("The narrator was unavailable", exc_info=True)
            narration = Narration(fallback_reason="llm_unavailable")
        if narration.rejected:
            logger.warning("Narrative rejected: %s", ", ".join(narration.rejected))
        self._charge(run, Task.NARRATE, guarded.usage)
        return narration, guarded.usage

    def _model_ids(self, facts: ReportFacts, narration: Narration) -> ModelIds:
        cfg = self.deps.cfg
        return ModelIds(
            plan=cfg.llm_plan_model,
            sql=tuple(
                dict.fromkeys(e.sql_model for e in facts.evidence if e.sql_model)
            ),
            narrate=cfg.llm_narrate_model if narration.narrative else None,
        )

    # ------------------------------------------------------------------
    # Endings
    # ------------------------------------------------------------------

    def _stop(self, run: Run, exc: RunStoppedError) -> Run:
        fresh = self.store.reload(run)
        if exc.code == CANCELLED_CODE:
            return self._finish(fresh, RunStatus.CANCELLED, None, exc.public_message)
        return self._finish(fresh, RunStatus.FAILED, exc.code, exc.public_message)

    def _finish(
        self,
        run: Run,
        status: RunStatus,
        error_code: str | None = None,
        error_message: str | None = None,
        analysis: Analysis | None = None,
        report: Report | None = None,
    ) -> Run:
        try:
            return self.store.transition(
                run,
                status,
                self.owner,
                error_code=error_code,
                error_message=error_message,
                analysis=analysis,
                report=report,
            )
        except StaleRunError:
            logger.warning("Couldn't finish the run: another worker has it")
            return run
