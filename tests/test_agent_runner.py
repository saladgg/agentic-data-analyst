"""
The run executor (agent backlog RUN-1, RUN-4 to RUN-6, RUN-8): a run
goes through the real query pipeline (fake LLM, SQLite), and stops on
cancellation, budget, deadline or a lost lease, including between two LLM
calls of one step (invariant I-7).
"""

from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

import pytest
from ai_bi_analytics.agent.budget import GuardedProvider, RunBudget
from ai_bi_analytics.agent.models import RunStatus, RunUsage, StepStatus
from ai_bi_analytics.agent.runner import public_error, trace_links
from ai_bi_analytics.agent.store import NewRun
from ai_bi_analytics.core.errors import (
    DependencyUnavailableError,
    QueryTimeoutError,
    RunStoppedError,
)
from ai_bi_analytics.services.audit import AuditLog, audit_table
from ai_bi_analytics.services.llm_client import LLMUsage
from opentelemetry import propagate, trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import create_engine, select, update
from sqlalchemy.exc import OperationalError

from tests.fakes import FakeProvider

GOOD_SQL = "SELECT name FROM products"
# Out of scope: the guard rejects it, and self-correction asks again.
BAD_SQL = "SELECT * FROM secret_table"


@dataclass
class HookedProvider(FakeProvider):
    """A FakeProvider that runs ``hook`` after each answer."""

    hook: Any = None
    answers: list[str] = field(default_factory=list)

    def complete(self, **kwargs):
        if self.answers:
            self.sql = self.answers.pop(0)
        completion = super().complete(**kwargs)
        if self.hook is not None:
            self.hook()
        return completion


def claimed(agent, objective="Which products do we sell?"):
    run, _ = agent.store.create_run(
        NewRun("acme", objective, date(2025, 12, 31)), max_active=10
    )
    return agent.store.claim(agent.runner.owner, run_id=run.id)


def use_provider(agent, provider):
    agent.runner.deps.llm.provider = provider
    return provider


def steal_lease(agent, run):
    runs = agent.store.tables.runs
    with agent.store.engine.begin() as conn:
        conn.execute(
            update(runs).where(runs.c.id == run.id).values(lease_owner="thief")
        )


def test_run_completes_through_the_query_pipeline(agent, fake_llm):
    fake_llm.sql = GOOD_SQL

    run = agent.runner.execute(claimed(agent))

    assert run.status is RunStatus.COMPLETED
    assert run.lease_owner is None
    assert run.usage == RunUsage(10, 5, ask_data_calls=1, steps_completed=1)
    assert len(fake_llm.sql_calls) == 1
    assert fake_llm.explain_calls == []  # ask_data never asks for prose
    (step,) = agent.store.list_steps("acme", run.id)
    assert step.status is StepStatus.COMPLETED
    assert step.output["sql"].startswith("SELECT")
    assert step.output["source"] == "llm"
    assert {"result", "row_count", "truncated", "assumptions"} <= set(step.output)
    assert "explanation" not in step.output
    types = [e.type for e in agent.store.list_events("acme", run.id)]
    assert types == [
        "status",
        "status",
        "plan",
        "status",
        "step_started",
        "step_finished",
        "status",
    ]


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


def test_cancel_before_a_step_makes_no_llm_call(agent, fake_llm):
    run = claimed(agent)
    agent.store.request_cancel("acme", run.id)

    run = agent.runner.execute(run)

    assert run.status is RunStatus.CANCELLED
    assert run.error_code is None and run.error_message == "The run was cancelled."
    assert fake_llm.calls == []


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
    assert len(provider.calls) == 1  # the self-correction call never happened
    (step,) = agent.store.list_steps("acme", run.id)
    assert (step.status, step.error_code) == (StepStatus.FAILED, "cancelled")
    assert run.usage.tokens == 15  # the first call's tokens are still charged


def test_token_budget_stops_the_run_between_llm_calls(agent):
    agent.runner.deps.budget = replace(agent.runner.deps.budget, max_tokens=1000)
    provider = use_provider(
        agent,
        HookedProvider(answers=[BAD_SQL, GOOD_SQL], usage=LLMUsage(2000, 0)),
    )

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "budget_exhausted")
    assert len(provider.calls) == 1


def test_deadline_stops_the_run(agent, fake_llm):
    agent.runner.deps.budget = replace(agent.runner.deps.budget, max_seconds=0)

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "deadline_exceeded")
    assert fake_llm.calls == []


def test_step_caps_stop_the_run_before_the_step(agent, fake_llm):
    agent.runner.deps.budget = replace(agent.runner.deps.budget, max_ask_data_calls=0)

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "budget_exhausted")
    assert agent.store.list_steps("acme", run.id) == []
    assert fake_llm.calls == []


def test_a_failing_query_fails_the_step_and_the_run(agent, fake_llm):
    fake_llm.sql = BAD_SQL

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "tool_failed")
    # The guard's client-safe message, as /api/v1/query would return it.
    assert run.error_message == "Step s1 failed: Unknown table 'secret_table'."
    (step,) = agent.store.list_steps("acme", run.id)
    assert (step.status, step.error_code) == (StepStatus.FAILED, "unsafe_sql")
    assert step.input_tokens == 20  # both attempts


def test_an_unexpected_error_fails_the_run_as_internal(agent):
    def broken(_llm):
        raise RuntimeError("bug")

    agent.runner.deps.build_pipeline = broken

    run = agent.runner.execute(claimed(agent))

    assert (run.status, run.error_code) == (RunStatus.FAILED, "internal")
    assert run.error_message == "The run failed unexpectedly."
    (step,) = agent.store.list_steps("acme", run.id)
    assert step.error_code == "internal"


def test_too_many_lease_expiries_fail_the_run(agent, clock):
    agent.store.clock = clock
    agent.runner.deps.cfg = agent.runner.deps.cfg.model_copy(
        update={"agent_max_attempts": 1}
    )
    run = claimed(agent)
    agent.store.release(run, agent.runner.owner)
    agent.store.claim("dead-worker", run_id=run.id)
    clock.advance(61)
    run = agent.store.claim(agent.runner.owner, run_id=run.id)

    run = agent.runner.execute(run)

    assert (run.status, run.error_code) == (RunStatus.FAILED, "worker_lost")


def test_a_resumed_run_skips_completed_steps(agent, fake_llm):
    run = claimed(agent)
    owner = agent.runner.owner
    run = agent.store.transition(run, RunStatus.PLANNING, owner)
    run = agent.store.save_plan(run, agent_plan(), owner)
    run = agent.store.transition(run, RunStatus.EXECUTING, owner)
    step = run.plan.steps[0]
    agent.store.start_step(run, step, 0, owner)
    run = agent.store.finish_step(
        run, step, owner, status=StepStatus.COMPLETED, input_tokens=1, output_tokens=1
    )

    run = agent.runner.execute(run)

    assert run.status is RunStatus.COMPLETED
    assert fake_llm.calls == []


def agent_plan():
    from ai_bi_analytics.agent.models import single_question_plan

    return single_question_plan("Which products do we sell?")


def test_a_planned_run_keeps_its_plan(agent, fake_llm):
    run = claimed(agent)
    owner = agent.runner.owner
    run = agent.store.transition(run, RunStatus.PLANNING, owner)
    run = agent.store.save_plan(run, agent_plan(), owner)
    fake_llm.sql = GOOD_SQL

    run = agent.runner.execute(run)

    assert run.status is RunStatus.COMPLETED
    plans = [e for e in agent.store.list_events("acme", run.id) if e.type == "plan"]
    assert len(plans) == 1


def test_stop_leaves_the_run_unfinished_before_its_next_step(agent, fake_llm):
    import threading

    stop = threading.Event()
    stop.set()

    run = agent.runner.execute(claimed(agent), stop)

    assert run.status is RunStatus.EXECUTING
    assert fake_llm.calls == []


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

    assert len(provider.calls) == 1
    assert agent.store.reload(run).status is RunStatus.EXECUTING


def test_finishing_a_run_another_worker_holds_changes_nothing(agent):
    run = claimed(agent)
    steal_lease(agent, run)

    assert agent.runner._finish(run, RunStatus.FAILED) is run


# ---------------------------------------------------------------------------
# Pieces
# ---------------------------------------------------------------------------


def test_public_error():
    timeout = QueryTimeoutError()
    db_error = OperationalError("SELECT 1", {}, Exception("server closed"))

    assert public_error(timeout) is timeout
    assert public_error(db_error).code == "query_failed"
    assert isinstance(public_error(RedisConnectionError()), DependencyUnavailableError)
    assert public_error(RuntimeError()) is None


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
    from datetime import UTC, datetime, timedelta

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
