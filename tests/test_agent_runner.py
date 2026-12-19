"""
The run executor (agent backlog RUN-1, RUN-4 to RUN-6, RUN-8, PLAN-4): a
run is planned, then goes through the real query pipeline (fake LLM,
SQLite), re-plans when a step fails in a way another question may avoid,
and stops on cancellation, budget, deadline or a lost lease, including
between two LLM calls of one step (invariant I-7).
"""

import re
import threading
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from agentic_data_analyst.agent.budget import GuardedProvider, RunBudget
from agentic_data_analyst.agent.models import (
    Plan,
    PlanStep,
    RunStatus,
    RunUsage,
    StepStatus,
    single_question_plan,
)
from agentic_data_analyst.agent.report.models import Profile
from agentic_data_analyst.agent.runner import trace_links
from agentic_data_analyst.agent.store import NewRun
from agentic_data_analyst.agent.tools import ToolError, ToolErrorCode
from agentic_data_analyst.core.errors import (
    LLMUnavailableError,
    ReportNotFoundError,
    RunStoppedError,
)
from agentic_data_analyst.services.audit import AuditLog, audit_table
from agentic_data_analyst.services.llm_client import LLMUsage
from opentelemetry import propagate, trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags
from sqlalchemy import create_engine, select, update

from tests.fakes import FakeProvider, narrative_json, plan_json

GOOD_SQL = "SELECT name FROM products"
# Out of scope: the guard rejects it, and self-correction asks again.
BAD_SQL = "SELECT * FROM secret_table"
OBJECTIVE = "Which products do we sell?"


@dataclass
class HookedProvider(FakeProvider):
    """
    A FakeProvider whose SQL answers come from ``answers`` in turn, and
    that runs ``hook`` after each answer to a request named in ``hook_on``.
    """

    hook: Any = None
    hook_on: tuple[str, ...] = ("sql_query",)
    answers: list[str] = field(default_factory=list)

    def complete(self, **kwargs):
        response_format = kwargs.get("response_format")
        name = response_format.name if response_format else None
        if self.answers and name == "sql_query":
            self.sql = self.answers.pop(0)
        completion = super().complete(**kwargs)
        if self.hook is not None and name in self.hook_on:
            self.hook()
        return completion


def claimed(agent, objective=OBJECTIVE):
    run, _ = agent.store.create_run(
        NewRun("acme", objective, date(2025, 12, 31)), max_active=10
    )
    return agent.store.claim(agent.runner.owner, run_id=run.id)


def planned(agent, plan=None):
    """A claimed run with a saved plan, still in planning."""
    run = claimed(agent)
    owner = agent.runner.owner
    run = agent.store.transition(run, RunStatus.PLANNING, owner)
    return agent.store.save_plan(run, plan or single_question_plan(OBJECTIVE), owner)


def use_provider(agent, provider):
    agent.runner.deps.llm.provider = provider
    return provider


def configure(agent, **settings):
    agent.runner.deps.cfg = agent.runner.deps.cfg.model_copy(update=settings)


def steal_lease(agent, run):
    runs = agent.store.tables.runs
    with agent.store.engine.begin() as conn:
        conn.execute(
            update(runs).where(runs.c.id == run.id).values(lease_owner="thief")
        )


# ---------------------------------------------------------------------------
# Planning and execution
# ---------------------------------------------------------------------------


def test_run_completes_through_the_query_pipeline(agent, fake_llm):
    fake_llm.sql = GOOD_SQL

    run = agent.runner.execute(claimed(agent))

    assert run.status is RunStatus.COMPLETED
    assert run.lease_owner is None
    # The planner's call and the step's.
    assert run.usage == RunUsage(20, 10, ask_data_calls=1, steps_completed=1)
    assert (len(fake_llm.plan_calls), len(fake_llm.sql_calls)) == (1, 1)
    assert fake_llm.explain_calls == []  # ask_data never asks for prose
    assert (run.plan_version, run.replans) == (1, 0)
    (step,) = agent.store.list_steps("acme", run.id)
    assert step.status is StepStatus.COMPLETED
    assert step.output["sql"].startswith("SELECT")
    assert step.output["source"] == "llm"
    assert "result" not in step.output  # the rows are evidence
    (evidence,) = agent.store.list_evidence("acme", run.id)
    assert evidence.id == step.output["evidence_id"]
    assert evidence.step_id == "s1" and evidence.sql == step.output["sql"]
    stored = agent.store.get_evidence("acme", run.id, evidence.id)
    assert len(stored.rows) == evidence.row_count == step.output["row_count"]
    types = [e.type for e in agent.store.list_events("acme", run.id)]
    assert types == [
        "status",
        "status",
        "plan",
        "status",
        "step_started",
        "step_finished",
        "status",
        "validation",
        "status",  # reporting
        "report",
        "status",
    ]


def test_the_planner_sees_scope_glossary_and_tools(agent, fake_llm):
    fake_llm.sql = GOOD_SQL

    agent.runner.execute(claimed(agent))

    (call,) = fake_llm.plan_calls
    prompt = call["prompt"]
    assert f"<objective>\n{OBJECTIVE}\n</objective>" in prompt
    assert "<scope>" in prompt and "products" in prompt
    assert "ask_data" in prompt and "describe_scope" in prompt
    assert "2025-12-31" in prompt
    assert call["response_format"].name == "analysis_plan"


def test_each_query_is_audited_with_the_run_and_step(agent, fake_llm, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'audit.db'}")
    table = audit_table(None)
    table.create(engine)
    agent.runner.deps.audit = AuditLog(engine, None)
    fake_llm.sql = GOOD_SQL

    run = agent.runner.execute(claimed(agent))

    with engine.connect() as conn:
        (row,) = conn.execute(select(table)).mappings()
    assert (row["endpoint"], row["run_id"], row["step_id"]) == ("agent", run.id, "s1")
    assert row["request_id"] == f"run:{run.id}"
    assert row["client_id"] == "acme" and row["outcome"] == "ok"
    engine.dispose()


def test_a_limitation_without_steps_completes(agent, fake_llm):
    fake_llm.plans = [plan_json(limitation="There is no marketing data.")]

    run = agent.runner.execute(claimed(agent))

    assert run.status is RunStatus.COMPLETED
    assert run.plan.steps == ()
    assert run.plan.limitation == "There is no marketing data."
    assert agent.store.list_steps("acme", run.id) == []
    assert fake_llm.sql_calls == []


def test_steps_run_in_dependency_order(agent, fake_llm):
    fake_llm.sql = GOOD_SQL
    fake_llm.plans = [
        plan_json(
            {"id": "a", "question": "Which products?", "depends_on": ["b"]},
            {"id": "b", "tool": "describe_scope"},
        )
    ]

    run = agent.runner.execute(claimed(agent))

    assert run.status is RunStatus.COMPLETED
    # Renumbered s1, s2 in plan order; s2 (describe_scope) runs first.
    assert run.plan.steps[0].depends_on == ("s2",)
    steps = agent.store.list_steps("acme", run.id)
    assert [(s.step_id, s.tool) for s in steps] == [
        ("s2", "describe_scope"),
        ("s1", "ask_data"),
    ]
    assert "products" in steps[0].output["description"]


def test_an_unusable_plan_fails_the_run(agent, fake_llm):
    fake_llm.plans = ["not json", "still not json"]

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "plan_invalid")
    assert run.error_message == (
        "The planner couldn't produce a valid plan: the answer wasn't a JSON object."
    )
    # The re-prompt shows the model its answer and why it was rejected.
    assert "<previous_plan>" in fake_llm.plan_calls[1]["prompt"]
    assert run.usage.tokens == 30  # both planner calls are charged
    assert run.plan is None
    assert agent.store.list_plans("acme", run.id) == []


def test_a_plan_over_the_budget_is_rejected(agent, fake_llm):
    agent.runner.deps.budget = replace(agent.runner.deps.budget, max_ask_data_calls=0)
    agent.runner.deps.planner = replace(
        agent.runner.deps.planner, budget=agent.runner.deps.budget
    )

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "plan_invalid")
    assert "ask_data" in run.error_message
    assert len(fake_llm.plan_calls) == 2
    assert fake_llm.sql_calls == []


def test_an_unavailable_planner_fails_the_run(agent):
    class Down(FakeProvider):
        def complete(self, **kwargs):
            raise LLMUnavailableError()

    use_provider(agent, Down())

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "llm_unavailable")
    assert run.error_message.startswith("The planner couldn't produce a plan: ")
    assert run.usage.tokens == 0


# ---------------------------------------------------------------------------
# Re-planning
# ---------------------------------------------------------------------------


def test_a_failing_query_without_replans_fails_the_run(agent, fake_llm):
    configure(agent, agent_max_replans=0)
    fake_llm.sql = BAD_SQL

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "tool_failed")
    # The guard's client-safe message, as /api/v1/query would return it.
    assert run.error_message == "Step s1 failed: Unknown table 'secret_table'."
    (step,) = agent.store.list_steps("acme", run.id)
    assert (step.status, step.error_code) == (StepStatus.FAILED, "unsafe_sql")
    assert step.input_tokens == 20  # both attempts


def test_replanning_is_bounded(agent, fake_llm):
    fake_llm.sql = BAD_SQL

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "tool_failed")
    assert run.error_message == "Step s3 failed: Unknown table 'secret_table'."
    assert (run.plan_version, run.replans) == (3, 2)  # AGENT_MAX_REPLANS
    steps = agent.store.list_steps("acme", run.id)
    assert [(s.step_id, s.error_code) for s in steps] == [
        ("s1", "unsafe_sql"),
        ("s2", "unsafe_sql"),
        ("s3", "unsafe_sql"),
    ]
    statuses = [
        e.payload["to"]
        for e in agent.store.list_events("acme", run.id)
        if e.type == "status"
    ]
    assert statuses.count("replanning") == 2


def test_a_replan_recovers_from_a_failed_step(agent):
    provider = use_provider(agent, HookedProvider(answers=[BAD_SQL, BAD_SQL, GOOD_SQL]))

    run = agent.runner.execute(claimed(agent))

    assert run.status is RunStatus.COMPLETED
    assert (run.plan_version, run.replans) == (2, 1)
    first, second = agent.store.list_plans("acme", run.id)
    assert first.reason is None
    assert "unsafe_sql" in second.reason and "secret_table" in second.reason
    assert [s.id for s in second.plan.steps] == ["s2"]
    # The re-plan saw the failure, as data.
    assert "<failed_step>" in provider.plan_calls[1]["prompt"]
    steps = agent.store.list_steps("acme", run.id)
    assert [(s.step_id, s.status) for s in steps] == [
        ("s1", StepStatus.FAILED),
        ("s2", StepStatus.COMPLETED),
    ]


def test_a_replan_sees_the_evidence_so_far(agent):
    provider = use_provider(
        agent,
        HookedProvider(
            answers=[GOOD_SQL, BAD_SQL, BAD_SQL, GOOD_SQL],
            plans=[
                plan_json(
                    {"question": "Which products exist?"},
                    {"question": "Which secret things exist?"},
                ),
                plan_json(
                    {
                        "id": "n1",
                        "question": "Which simpler things?",
                        "depends_on": ["s1"],
                    }
                ),
            ],
        ),
    )

    run = agent.runner.execute(claimed(agent))

    assert run.status is RunStatus.COMPLETED
    prompt = provider.plan_calls[1]["prompt"]
    assert "<evidence>" in prompt and "Which products exist?" in prompt
    # The new step keeps its reference to the completed s1, and is s3.
    (step,) = run.plan.steps
    assert (step.id, step.depends_on) == ("s3", ("s1",))
    assert len(agent.store.list_evidence("acme", run.id)) == 2


def test_a_tool_error_replanning_cannot_fix_fails_the_run(agent, monkeypatch):
    def unavailable(args, ctx):
        raise ToolError(ToolErrorCode.LLM_UNAVAILABLE, "The model is unavailable.")

    monkeypatch.setattr(agent.runner.deps.registry.get("ask_data"), "run", unavailable)

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "llm_unavailable")
    assert run.error_message == "Step s1 failed: The model is unavailable."
    assert run.replans == 0


def _replanning(agent, fake_llm):
    """A run whose first plan's s1 failed, now replanning."""
    run = planned(agent)
    owner = agent.runner.owner
    run = agent.store.transition(run, RunStatus.EXECUTING, owner)
    step = run.plan.steps[0]
    agent.store.start_step(run, step, 0, owner)
    run = agent.store.finish_step(
        run,
        step,
        owner,
        status=StepStatus.FAILED,
        input_tokens=1,
        output_tokens=1,
        error_code="query_failed",
        error_message="The query failed.",
    )
    fake_llm.sql = GOOD_SQL
    return agent.store.transition(run, RunStatus.REPLANNING, owner)


def test_a_run_resumed_while_replanning_plans_again(agent, fake_llm):
    run = _replanning(agent, fake_llm)

    run = agent.runner.execute(run)

    assert run.status is RunStatus.COMPLETED
    assert len(fake_llm.plan_calls) == 1 and run.plan_version == 2
    assert run.plan.steps[0].id == "s2"


def test_a_run_resumed_after_its_replan_was_saved_does_not_plan_again(agent, fake_llm):
    run = _replanning(agent, fake_llm)
    replan = Plan((PlanStep("s2", "ask_data", {"question": OBJECTIVE}),))
    run = agent.store.save_plan(run, replan, agent.runner.owner, reason="s1 failed")

    run = agent.runner.execute(run)

    assert run.status is RunStatus.COMPLETED
    assert fake_llm.plan_calls == [] and run.plan_version == 2


# ---------------------------------------------------------------------------
# Stopping
# ---------------------------------------------------------------------------


def test_cancel_before_a_step_makes_no_llm_call(agent, fake_llm):
    run = claimed(agent)
    agent.store.request_cancel("acme", run.id)

    run = agent.runner.execute(run)

    assert run.status is RunStatus.CANCELLED
    assert run.error_code is None and run.error_message == "The run was cancelled."
    assert fake_llm.calls == []


def test_cancel_between_planner_calls(agent):
    run = claimed(agent)
    provider = use_provider(
        agent,
        HookedProvider(
            plans=["not json", plan_json({"question": OBJECTIVE})],
            hook=lambda: agent.store.request_cancel("acme", run.id),
            hook_on=("analysis_plan",),
        ),
    )

    run = agent.runner.execute(run)

    assert run.status is RunStatus.CANCELLED
    assert len(provider.plan_calls) == 1
    assert run.usage.tokens == 15  # the call that was made is charged


def test_cancel_between_llm_calls_of_one_step(agent):
    run = claimed(agent)
    provider = use_provider(
        agent,
        HookedProvider(
            answers=[BAD_SQL, GOOD_SQL],
            hook=lambda: agent.store.request_cancel("acme", run.id),
        ),
    )

    run = agent.runner.execute(run)

    assert run.status is RunStatus.CANCELLED
    assert len(provider.sql_calls) == 1  # the self-correction never happened
    (step,) = agent.store.list_steps("acme", run.id)
    assert (step.status, step.error_code) == (StepStatus.FAILED, "cancelled")
    assert run.usage.tokens == 30  # the plan's and the first attempt's


def test_token_budget_stops_the_run_between_llm_calls(agent):
    agent.runner.deps.budget = replace(agent.runner.deps.budget, max_tokens=2000)
    agent.runner.deps.planner = replace(
        agent.runner.deps.planner,
        budget=agent.runner.deps.budget,
        ask_data_token_estimate=100,
    )
    provider = use_provider(
        agent,
        HookedProvider(answers=[BAD_SQL, GOOD_SQL], usage=LLMUsage(1000, 0)),
    )

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "budget_exhausted")
    # The plan (1000) and the first attempt (1000) leave too little.
    assert len(provider.sql_calls) == 1
    assert run.usage.tokens == 2000


def test_deadline_stops_the_run(agent, fake_llm):
    agent.runner.deps.budget = replace(agent.runner.deps.budget, max_seconds=0)

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "deadline_exceeded")
    assert fake_llm.calls == []


def test_step_caps_stop_the_run_before_the_step(agent, fake_llm):
    agent.runner.deps.budget = replace(agent.runner.deps.budget, max_ask_data_calls=0)

    run = agent.runner.execute(planned(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "budget_exhausted")
    assert agent.store.list_steps("acme", run.id) == []
    assert fake_llm.calls == []


def test_evidence_over_the_run_cap_stops_the_run(agent, fake_llm):
    configure(agent, agent_max_evidence_bytes=10)
    fake_llm.sql = GOOD_SQL

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "budget_exhausted")
    assert "evidence" in run.error_message
    assert agent.store.list_evidence("acme", run.id) == []


def test_a_step_out_of_time_fails(agent, fake_llm, monkeypatch):
    ask_data = agent.runner.deps.registry.get("ask_data")
    monkeypatch.setattr(type(ask_data), "timeout_seconds", 0)
    configure(agent, agent_max_replans=0)

    run = agent.runner.execute(planned(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "tool_failed")
    assert run.error_message == "Step s1 failed: The step ran out of time."
    assert fake_llm.calls == []


def test_an_unexpected_error_fails_the_run_as_internal(agent, monkeypatch):
    def broken(args, ctx):
        raise RuntimeError("bug")

    monkeypatch.setattr(agent.runner.deps.registry.get("ask_data"), "run", broken)

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "internal")
    assert run.error_message == "The run failed unexpectedly."
    (step,) = agent.store.list_steps("acme", run.id)
    assert step.error_code == "internal"


def test_too_many_lease_expiries_fail_the_run(agent, clock):
    agent.store.clock = clock
    configure(agent, agent_max_attempts=1)
    run = claimed(agent)
    agent.store.release(run, agent.runner.owner)
    agent.store.claim("dead-worker", run_id=run.id)
    clock.advance(61)
    run = agent.store.claim(agent.runner.owner, run_id=run.id)

    run = agent.runner.execute(run)

    assert (run.status, run.error_code) == (RunStatus.FAILED, "worker_lost")


def test_a_resumed_run_skips_completed_steps(agent, fake_llm):
    run = planned(agent)
    owner = agent.runner.owner
    run = agent.store.transition(run, RunStatus.EXECUTING, owner)
    step = run.plan.steps[0]
    agent.store.start_step(run, step, 0, owner)
    run = agent.store.finish_step(
        run, step, owner, status=StepStatus.COMPLETED, input_tokens=1, output_tokens=1
    )

    run = agent.runner.execute(run)

    assert run.status is RunStatus.COMPLETED
    assert fake_llm.calls == []


def test_a_planned_run_keeps_its_plan(agent, fake_llm):
    fake_llm.sql = GOOD_SQL

    run = agent.runner.execute(planned(agent))

    assert run.status is RunStatus.COMPLETED
    assert fake_llm.plan_calls == []
    plans = [e for e in agent.store.list_events("acme", run.id) if e.type == "plan"]
    assert len(plans) == 1


def test_stop_leaves_the_run_unfinished_before_its_next_step(agent, fake_llm):
    stop = threading.Event()
    stop.set()

    run = agent.runner.execute(claimed(agent), stop)

    assert run.status is RunStatus.EXECUTING
    assert len(fake_llm.plan_calls) == 1 and fake_llm.sql_calls == []


def test_a_lost_lease_stops_the_runner_without_touching_the_run(agent, fake_llm):
    run = claimed(agent)
    steal_lease(agent, run)

    result = agent.runner.execute(run)

    assert result.status is RunStatus.QUEUED
    assert agent.store.reload(run).lease_owner == "thief"
    assert fake_llm.calls == []


def test_a_lease_lost_mid_step_stops_before_the_next_llm_call(agent):
    run = claimed(agent)
    provider = use_provider(
        agent,
        HookedProvider(
            answers=[BAD_SQL, GOOD_SQL], hook=lambda: steal_lease(agent, run)
        ),
    )

    agent.runner.execute(run)

    assert len(provider.sql_calls) == 1
    assert agent.store.reload(run).status is RunStatus.EXECUTING


def test_finishing_a_run_another_worker_holds_changes_nothing(agent):
    run = claimed(agent)
    steal_lease(agent, run)

    assert agent.runner._finish(run, RunStatus.FAILED) is run


# ---------------------------------------------------------------------------
# Pieces
# ---------------------------------------------------------------------------


def test_trace_links_to_the_submitting_request():
    parent = SpanContext(
        trace_id=0xABC, span_id=0xDEF, is_remote=False, trace_flags=TraceFlags(1)
    )
    carrier: dict[str, str] = {}
    propagate.inject(
        carrier, context=trace.set_span_in_context(NonRecordingSpan(parent))
    )

    (link,) = trace_links(carrier)

    assert link.context.trace_id == 0xABC
    assert trace_links({}) == []


def test_budget_checks():
    budget = RunBudget(
        max_steps=2, max_ask_data_calls=1, max_tokens=100, max_seconds=10
    )
    start = datetime(2026, 1, 1, tzinfo=UTC)
    budget.check(RunUsage(50, 0), started_at=start, now=start, in_flight_tokens=49)
    with pytest.raises(RunStoppedError, match="token budget"):
        budget.check(RunUsage(50, 0), started_at=start, now=start, in_flight_tokens=50)
    with pytest.raises(RunStoppedError, match="longer than 10 seconds"):
        budget.check(RunUsage(), started_at=start, now=start + timedelta(seconds=10))

    budget.check_step(RunUsage(steps_completed=1), "compute")
    with pytest.raises(RunStoppedError, match="step limit"):
        budget.check_step(RunUsage(steps_completed=2), "compute")
    budget.check_step(RunUsage(ask_data_calls=1), "compute")
    with pytest.raises(RunStoppedError, match="data question limit") as caught:
        budget.check_step(RunUsage(ask_data_calls=1), "ask_data")
    assert caught.value.code == "budget_exhausted"


def test_guarded_provider_checks_before_each_call_and_sums_usage():
    inner = FakeProvider()
    checks: list[int] = []
    guarded = GuardedProvider(inner, lambda: checks.append(len(inner.calls)))

    for _ in range(2):
        guarded.complete(system="s", prompt="p", model="m", max_tokens=1)
    guarded.close()

    assert checks == [0, 1]
    assert guarded.usage == LLMUsage(20, 10)
    assert guarded.name == "fake"
    assert not inner.closed


# ---------------------------------------------------------------------------
# Computing and analysing (agent backlog CALC-1, VAL-1, VAL-2)
# ---------------------------------------------------------------------------

PER_MONTH = {"period": "month", "segment": "country", "measure": "revenue"}


def sql_rows(*rows):
    """A query with fixed rows (the store's test data isn't visible to runs)."""
    return " UNION ALL ".join(
        f"SELECT '{month}' AS month, '{country}' AS country, {revenue} AS revenue "
        "FROM (SELECT COUNT(*) AS n FROM products) AS one"
        for month, country, revenue in rows
    )


FULL = sql_rows(
    ("2025-07", "Kenya", 10),
    ("2025-12", "Kenya", 20),
    ("2025-07", "Uganda", 10),
    ("2025-12", "Uganda", 1),
)
SHORT = sql_rows(("2025-07", "Kenya", 10), ("2025-07", "Uganda", 10))
CHANGE = {
    "op": "period_change",
    "input": "s1",
    "from_period": "2025-07",
    "to_period": "2025-12",
}


def change_plan(question="Revenue per country per month?", ids="abc"):
    ask, change, rank = ids
    return plan_json(
        {"id": ask, "question": question, "expects": PER_MONTH},
        {"id": change, "tool": "compute", "compute": {**CHANGE, "input": ask}},
        {
            "id": rank,
            "tool": "compute",
            "compute": {
                "op": "rank",
                "input": change,
                "by": "pct_change",
                "order": "asc",
                "top": 1,
            },
        },
        period={"from": "2025-07-01", "to": "2025-12-31"},
    )


def validation_event(agent, run):
    (event,) = [
        e for e in agent.store.list_events("acme", run.id) if e.type == "validation"
    ]
    return event.payload


def test_a_run_finds_the_largest_decline(agent, fake_llm):
    fake_llm.sql = FULL
    fake_llm.plans = [change_plan()]

    run = agent.runner.execute(claimed(agent))

    assert run.status is RunStatus.COMPLETED, run.error_message
    (finding,) = agent.store.list_findings("acme", run.id)
    metrics = {m.id: m for m in agent.store.list_metrics("acme", run.id)}
    headline = metrics[finding.metric_ids[0]]
    assert (finding.topic, finding.segment, finding.validated) == (
        "largest_decrease",
        "Uganda",
        True,
    )
    assert (headline.name, headline.value) == ("pct_change", -90)
    (evidence,) = agent.store.list_evidence("acme", run.id)
    assert finding.evidence_ids == (evidence.id,)
    payload = validation_event(agent, run)
    assert payload["findings"] == 1
    assert {c["check"]: c["outcome"] for c in payload["checks"]} == {
        "evidence": "ok",
        "recompute": "ok",
        "denominator": "ok",
        "coverage": "caveat",  # August to November
        "comparison_period": "ok",
        "freshness": "ok",
        "contradiction": "ok",
    }
    step = agent.store.list_steps("acme", run.id)[1]
    assert step.output["op"] == "period_change"
    assert len(step.output["metric_ids"]) == 8
    assert len(fake_llm.sql_calls) == 1 and step.input_tokens == 0


def test_a_missing_period_gets_one_follow_up_question(agent):
    provider = use_provider(
        agent,
        HookedProvider(
            answers=[SHORT, FULL],
            plans=[change_plan(), change_plan("Revenue, December included?")],
        ),
    )

    run = agent.runner.execute(claimed(agent))

    assert run.status is RunStatus.COMPLETED, run.error_message
    assert run.replans == 1
    prompt = provider.plan_calls[1]["prompt"]
    assert "insufficient_evidence: s1 has no data for 2025-12" in prompt
    assert '"op":"period_change"' in prompt
    # The re-planned compute steps follow their renumbered inputs.
    assert [s.input.get("input") for s in run.plan.steps] == [None, "s3", "s4"]
    assert len(agent.store.list_findings("acme", run.id)) == 1


def test_data_that_stays_missing_is_a_limitation_not_a_loop(agent):
    use_provider(
        agent,
        HookedProvider(answers=[SHORT, SHORT], plans=[change_plan(), change_plan()]),
    )

    run = agent.runner.execute(claimed(agent))

    assert run.status is RunStatus.COMPLETED, run.error_message
    assert run.replans == 1
    findings = agent.store.list_findings("acme", run.id)
    assert {f.kind.value for f in findings} == {"limitation"}


def test_a_replan_sees_the_metrics_so_far(agent):
    provider = use_provider(
        agent,
        HookedProvider(
            answers=[FULL, BAD_SQL, BAD_SQL],
            plans=[
                plan_json(
                    {"question": "Revenue?", "expects": PER_MONTH},
                    {"tool": "compute", "compute": CHANGE},
                    {"question": "Secrets?", "depends_on": ["s2"]},
                ),
                # Ranks what the first plan computed.
                plan_json(
                    {
                        "id": "n1",
                        "tool": "compute",
                        "compute": {
                            "op": "rank",
                            "input": "s2",
                            "by": "pct_change",
                            "order": "desc",
                            "top": 1,
                        },
                    }
                ),
            ],
        ),
    )

    run = agent.runner.execute(claimed(agent))

    assert run.status is RunStatus.COMPLETED, run.error_message
    prompt = provider.plan_calls[1]["prompt"]
    assert "step s2 (compute)" in prompt and "metrics: 8" in prompt
    assert "value (Kenya, 2025-07): 10" in prompt
    (finding,) = agent.store.list_findings("acme", run.id)
    assert (finding.topic, finding.segment) == ("largest_increase", "Kenya")


def test_a_wrong_number_fails_the_run(agent, fake_llm, monkeypatch):
    """I-9: a run can't complete with a critical validation failure."""
    from agentic_data_analyst.agent.tools import compute

    monkeypatch.setattr(compute, "percent", lambda part, whole: part)
    fake_llm.sql = FULL
    fake_llm.plans = [change_plan()]

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "validation_failed")
    assert run.error_message == "The findings didn't pass validation (recompute)."
    # What was found is kept, marked as not valid.
    (finding,) = agent.store.list_findings("acme", run.id)
    assert not finding.validated
    assert validation_event(agent, run)["checks"][1]["outcome"] == "failed"


def test_a_run_resumed_while_analysing_finishes(agent, fake_llm):
    run = planned(agent, Plan((), limitation="Nothing to ask."))
    for status in (RunStatus.EXECUTING, RunStatus.ANALYSING):
        run = agent.store.transition(run, status, agent.runner.owner)

    run = agent.runner.execute(run)

    assert run.status is RunStatus.COMPLETED
    assert fake_llm.calls == []
    assert validation_event(agent, run)["findings"] == 0


def test_a_run_cancelled_before_analysis_is_cancelled(agent):
    run = planned(agent, Plan((), limitation="Nothing to ask."))
    for status in (RunStatus.EXECUTING, RunStatus.ANALYSING):
        run = agent.store.transition(run, status, agent.runner.owner)
    agent.store.request_cancel("acme", run.id)

    assert agent.runner.execute(run).status is RunStatus.CANCELLED


def test_follow_ups_need_room(agent):
    run = planned(agent)
    assert agent.runner._may_follow_up(run)

    configure(agent, agent_max_replans=0)
    assert not agent.runner._may_follow_up(run)

    configure(agent, agent_max_replans=2)
    agent.runner.deps.budget = replace(agent.runner.deps.budget, max_ask_data_calls=0)
    assert not agent.runner._may_follow_up(run)


# ---------------------------------------------------------------------------
# The report (RPT-3, RPT-4)
# ---------------------------------------------------------------------------


# Uganda's change is the finding: s2's third and fourth metrics or so; the
# tests read its id from the prompt, as the narrator does.
def narrative(prompt):
    metric = re.search(r"\{\{m:\w+\}\}", prompt)[0]
    caveats = re.findall(r"^  (c\d+): ", prompt, re.M)
    return narrative_json(
        summary=[f"The largest change is {metric} ({{{{e:E1}}}})."],
        interpretation=["It stands out."],
        caveats=caveats,
    )


@dataclass
class NarratingProvider(FakeProvider):
    """Rejects nothing: answers from the prompt, after ``bad`` answers."""

    bad: int = 0

    def complete(self, **kwargs):
        if "report_narrative" in str(kwargs["response_format"]):
            rejected = len(self.narrate_calls) < self.bad
            answer = "not json" if rejected else narrative(kwargs["prompt"])
            self.narratives = [answer]
        return super().complete(**kwargs)


def analysed(agent, provider):
    """A claimed run whose plan gives the narrator a finding to write about."""
    provider.plans = [change_plan()]
    provider.sql = FULL
    use_provider(agent, provider)
    return claimed(agent)


def report_of(agent, run):
    return agent.store.get_report("acme", run.id, Profile.ANALYST)


def test_the_narrators_prose_is_stored_and_charged(agent):
    run = analysed(agent, NarratingProvider(bad=1))

    run = agent.runner.execute(run)

    assert run.status is RunStatus.COMPLETED
    meta = report_of(agent, run).metadata
    assert (meta.narrative.source, meta.narrative.attempts) == ("model", 2)
    assert meta.narrative.rejected == ("invalid_answer",)
    assert meta.models.narrate == agent.runner.deps.cfg.llm_narrate_model
    # Plan, SQL and both narrator calls, at 10 + 5 tokens each.
    assert (meta.narrative.input_tokens, meta.narrative.output_tokens) == (20, 10)
    assert (run.usage.input_tokens, run.usage.output_tokens) == (40, 20)


def test_a_run_without_findings_asks_no_narrator(agent, fake_llm):
    fake_llm.sql = GOOD_SQL

    run = agent.runner.execute(claimed(agent))

    assert fake_llm.narrate_calls == []
    assert report_of(agent, run).metadata.narrative.fallback_reason == "no_findings"


def test_an_unavailable_narrator_costs_the_prose_not_the_run(agent):
    class Down(FakeProvider):
        def complete(self, **kwargs):
            if "report_narrative" in str(kwargs["response_format"]):
                raise LLMUnavailableError()
            return super().complete(**kwargs)

    run = agent.runner.execute(analysed(agent, Down()))

    assert run.status is RunStatus.COMPLETED
    narrative = report_of(agent, run).metadata.narrative
    assert (narrative.source, narrative.fallback_reason) == (
        "template",
        "llm_unavailable",
    )


def test_a_budget_spent_on_the_prose_still_gets_a_report(agent):
    """The numbers are paid for: only the prose is left out."""
    provider = NarratingProvider(bad=2)
    run = analysed(agent, provider)
    # The planner's call, the step's, and one of the narrator's two.
    agent.runner.deps.budget = replace(agent.runner.deps.budget, max_tokens=45)

    run = agent.runner.execute(run)

    assert run.status is RunStatus.COMPLETED
    assert len(provider.narrate_calls) == 1
    assert run.usage.tokens == 45
    reason = report_of(agent, run).metadata.narrative.fallback_reason
    assert reason == "budget_exhausted"


def test_cancelling_while_the_report_is_written(agent):
    provider = HookedProvider(hook_on=("report_narrative",))
    run = analysed(agent, provider)
    provider.narratives = ["not json", "not json"]
    provider.hook = lambda: agent.store.request_cancel("acme", run.id)

    done = agent.runner.execute(run)

    assert done.status is RunStatus.CANCELLED
    assert len(provider.narrate_calls) == 1  # not asked again
    assert done.usage.input_tokens == 30  # what was spent is charged
    with pytest.raises(ReportNotFoundError):
        report_of(agent, run)


def test_a_run_resumes_in_reporting(agent):
    """A worker that died while writing: the next one only writes."""
    provider = FakeProvider()
    run = analysed(agent, provider)
    complete = agent.runner._report
    agent.runner._report = lambda run: run  # dies here
    stopped = agent.runner.execute(run)
    assert stopped.status is RunStatus.REPORTING
    agent.runner._report = complete

    done = agent.runner.execute(stopped)

    assert done.status is RunStatus.COMPLETED
    assert (len(provider.plan_calls), len(provider.sql_calls)) == (1, 1)
    assert len(agent.store.list_findings("acme", run.id)) == 1
    assert report_of(agent, run).metadata.run_id == run.id
