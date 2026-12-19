"""
Keeping runs going and accounting for them (agent backlog RELY-1, RELY-3 to
RELY-5): what is tried again after a failure and what isn't, stuck runs,
how runs end, deletion and retention, and tokens and cost per task.
"""

import logging
from datetime import date, timedelta
from decimal import Decimal

import pytest
from agentic_data_analyst.agent.models import RunStatus, TaskUsage
from agentic_data_analyst.agent.store import PURGE_BATCH, NewRun
from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.config import ModelPrice
from agentic_data_analyst.core.errors import LLMUnavailableError
from agentic_data_analyst.core.logging_config import JsonFormatter
from agentic_data_analyst.core.retry import MAX_BACKOFF_SECONDS, backoff_seconds
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import func, select, text, update

from tests.fakes import FakeProvider, plan_json
from tests.metric_helpers import (
    SPANS,
    finished_spans,
    make_settings,
    metric_points,
    metric_total,
)

GOOD_SQL = "SELECT name FROM products"
OBJECTIVE = "Which products do we sell?"
RUNS = "/api/v1/runs"


def submit(agent, client="acme"):
    run, _ = agent.store.create_run(
        NewRun(client, OBJECTIVE, date(2025, 12, 31)), max_active=1000
    )
    return run


def execute(agent, run=None):
    run = run or submit(agent)
    return agent.runner.execute(agent.store.claim(agent.runner.owner, run_id=run.id))


def configure(agent, **settings):
    agent.runner.deps.cfg = agent.runner.deps.cfg.model_copy(update=settings)


@pytest.fixture()
def naps(agent):
    """The waits between tries, not actually slept."""
    slept: list[float] = []
    agent.runner.deps.sleep = slept.append
    return slept


class Flaky(FakeProvider):
    """Unavailable for its first ``failures`` requests called ``task``."""

    def __init__(self, task, failures, *, retryable=True):
        super().__init__(sql=GOOD_SQL)
        self.task, self.failures, self.retryable = task, failures, retryable
        self.tries = 0

    def complete(self, **kwargs):
        if kwargs["response_format"].name == self.task:
            self.tries += 1
            if self.tries <= self.failures:
                raise LLMUnavailableError(retryable=self.retryable)
        return super().complete(**kwargs)


def use(agent, provider):
    agent.runner.deps.llm.provider = provider
    return provider


# ---------------------------------------------------------------------------
# Trying again (RELY-1)
# ---------------------------------------------------------------------------


def test_backoff_grows_is_capped_and_varies():
    for attempt, full in ((0, 1), (1, 2), (2, 4), (3, 8), (10, MAX_BACKOFF_SECONDS)):
        waits = {backoff_seconds(attempt, 1.0) for _ in range(50)}
        assert len(waits) > 1
        assert all(full / 2 <= wait <= full for wait in waits)


@pytest.mark.parametrize("task", ["analysis_plan", "sql_query"])
def test_a_run_outlives_a_short_model_outage(agent, naps, task):
    provider = use(agent, Flaky(task, 2))
    before = metric_total("aibi.agent.retries", code="llm_unavailable")

    run = execute(agent)

    assert run.status is RunStatus.COMPLETED
    assert provider.tries == 3
    assert len(naps) == 2 and naps[0] <= 1 <= naps[1] <= 2
    assert metric_total("aibi.agent.retries", code="llm_unavailable") - before == 2


@pytest.mark.parametrize("task", ["analysis_plan", "sql_query"])
def test_a_long_outage_fails_the_run_under_its_own_name(agent, naps, task):
    provider = use(agent, Flaky(task, 99))

    run = execute(agent)

    assert (run.status, run.error_code) == (RunStatus.FAILED, "llm_unavailable")
    assert (provider.tries, len(naps)) == (4, 3)  # AGENT_MAX_RETRIES
    assert run.replans == 0


def test_a_used_up_quota_is_not_tried_again(agent, naps):
    provider = use(agent, Flaky("analysis_plan", 99, retryable=False))

    run = execute(agent)

    assert (run.status, run.error_code) == (RunStatus.FAILED, "llm_unavailable")
    assert (provider.tries, naps) == (1, [])


def test_no_wait_goes_past_the_deadline(agent, naps, clock):
    agent.store.clock = clock
    provider = use(agent, Flaky("sql_query", 99))
    # Less than the second wait is left after the first one.
    limit = agent.runner.deps.budget.max_seconds
    agent.runner.deps.sleep = lambda s: (naps.append(s), clock.advance(limit - 0.9))

    run = execute(agent)

    assert (run.status, run.error_code) == (RunStatus.FAILED, "llm_unavailable")
    assert (provider.tries, len(naps)) == (2, 1)


def test_a_run_cancelled_while_waiting_makes_no_other_call(agent, naps):
    provider = use(agent, Flaky("sql_query", 99))
    run = submit(agent)
    agent.runner.deps.sleep = lambda _s: agent.store.request_cancel("acme", run.id)

    run = execute(agent, run)

    assert run.status is RunStatus.CANCELLED
    assert provider.tries == 1


def broken_scope(agent, errors):
    """Makes reading the schema fail with each of ``errors`` first."""
    build = agent.runner.deps.build_pipeline

    def builder(llm):
        pipeline = build(llm)
        scope = pipeline.scope

        def flaky(db, client_id):
            if errors:
                raise errors.pop(0)
            return scope(db, client_id)

        pipeline.scope = flaky
        return pipeline

    agent.runner.deps.build_pipeline = builder


def test_planning_outlives_a_short_database_outage(agent, fake_llm, naps):
    fake_llm.sql = GOOD_SQL
    broken_scope(agent, [RedisConnectionError("down"), RedisConnectionError("down")])

    assert execute(agent).status is RunStatus.COMPLETED
    assert len(naps) == 2


def test_a_long_database_outage_fails_planning(agent, naps):
    broken_scope(agent, [RedisConnectionError("secret-host:6379")] * 9)

    run = execute(agent)

    assert (run.status, run.error_code) == (RunStatus.FAILED, "dependency_unavailable")
    assert "secret-host" not in run.error_message
    assert len(naps) == 3


def test_a_bug_while_reading_the_scope_is_not_an_outage(agent, naps):
    broken_scope(agent, [RuntimeError("bug")])

    run = execute(agent)

    assert (run.status, run.error_code, naps) == (RunStatus.FAILED, "internal", [])


def test_a_run_cancelled_in_a_database_outage_stops(agent, naps):
    broken_scope(agent, [RedisConnectionError("down")] * 9)
    run = submit(agent)
    agent.runner.deps.sleep = lambda _s: agent.store.request_cancel("acme", run.id)

    assert execute(agent, run).status is RunStatus.CANCELLED


def test_a_step_is_tried_again_after_an_outage(agent, fake_llm, naps, monkeypatch):
    fake_llm.sql = GOOD_SQL
    tool = agent.runner.deps.registry.get("ask_data")
    run_tool, errors = tool.run, [RedisConnectionError("down")]

    def flaky(args, ctx):
        if errors:
            raise errors.pop()
        return run_tool(args, ctx)

    monkeypatch.setattr(tool, "run", flaky)

    run = execute(agent)

    assert run.status is RunStatus.COMPLETED
    assert len(naps) == 1
    assert len(agent.store.list_evidence("acme", run.id)) == 1


@pytest.mark.parametrize(
    "sql, code, replans",
    [
        ("SELECT * FROM secret_table", "unsafe_sql", 2),
        ("SELECT no_such_column FROM products", "query_failed", 2),
    ],
)
def test_a_bad_query_is_planned_again_not_retried(
    agent, fake_llm, naps, sql, code, replans
):
    fake_llm.sql = sql

    run = execute(agent)

    assert (run.status, run.error_code) == (RunStatus.FAILED, "tool_failed")
    assert {s.error_code for s in agent.store.failed_steps(run)} == {code}
    assert (run.replans, naps) == (replans, [])


def test_an_invalid_plan_is_not_retried(agent, fake_llm, naps):
    fake_llm.plans = ["nonsense", "nonsense"]

    run = execute(agent)

    assert (run.error_code, naps) == ("plan_invalid", [])


# ---------------------------------------------------------------------------
# Stuck runs and endings (RELY-3)
# ---------------------------------------------------------------------------


def test_stuck_runs_are_the_ones_nobody_works_on(agent, clock):
    agent.store.clock = clock
    minute = timedelta(minutes=1)
    queued, held, dead, waiting, done = (submit(agent) for _ in range(5))
    agent.store.claim("dead", run_id=dead.id)
    runs = agent.store.tables.runs
    with agent.store.engine.begin() as conn:
        for run, status in ((waiting, "needs_input"), (done, "completed")):
            conn.execute(update(runs).where(runs.c.id == run.id).values(status=status))
    assert agent.store.count_stuck(minute) == 0
    clock.advance(121)  # the lease is 60 s
    agent.store.claim("alive", run_id=held.id)

    assert agent.store.count_stuck(minute) == 2  # queued and dead
    assert agent.store.count_stuck(5 * minute) == 0
    assert queued.status is RunStatus.QUEUED


def test_the_gauge_reads_the_store(agent, clock, caplog):
    agent.store.clock = clock
    submit(agent)
    clock.advance(301)  # AGENT_STUCK_SECONDS

    assert metric_points()["aibi.agent.runs.stuck"] == [({}, 1)]

    def broken():
        raise ConnectionError("down")

    metrics.watch_stuck_runs(broken)
    assert "aibi.agent.runs.stuck" not in metric_points()
    assert "Counting stuck runs failed" in caplog.text

    agent.close()
    assert "aibi.agent.runs.stuck" not in metric_points()


def test_every_ending_is_logged_and_counted_with_its_code(
    agent_client, agent, agent_settings, caplog
):
    caplog.set_level(logging.INFO)
    agent_settings.agent_execution = "worker"
    before = metric_total("aibi.agent.runs", status="failed", code="plan_invalid")
    cancelled = metric_total("aibi.agent.runs", status="cancelled", code="none")
    agent.runner.deps.llm.provider.plans = ["nonsense", "nonsense"]
    failed = execute(agent)
    queued = agent_client.post(RUNS, json={"objective": OBJECTIVE}).json()["id"]
    agent_client.post(f"{RUNS}/{queued}/cancel")

    assert (
        metric_total("aibi.agent.runs", status="failed", code="plan_invalid")
        == before + 1
    )
    assert (
        metric_total("aibi.agent.runs", status="cancelled", code="none")
        == cancelled + 1
    )
    assert f"Run {failed.id} ended: failed (code plan_invalid" in caplog.text
    assert f"Run {queued} ended: cancelled (code none" in caplog.text


def test_cancelling_a_running_run_leaves_its_end_to_the_worker(agent_client, agent):
    run = submit(agent, "test-client")
    agent.store.claim("w", run_id=run.id)
    before = metric_total("aibi.agent.runs")

    response = agent_client.post(f"{RUNS}/{run.id}/cancel")

    assert response.status_code == 202
    assert metric_total("aibi.agent.runs") == before


# ---------------------------------------------------------------------------
# Deleting (RELY-4)
# ---------------------------------------------------------------------------


def rows_left(agent, run_id):
    tables = agent.store.tables.metadata.tables.values()
    with agent.store.engine.connect() as conn:
        return {
            t.name: conn.execute(
                select(func.count())
                .select_from(t)
                .where((t.c.id if t.name == "runs" else t.c.run_id) == run_id)
            ).scalar_one()
            for t in tables
        }


def test_a_client_deletes_its_own_finished_run_whole(agent_client, agent, fake_llm):
    fake_llm.sql = GOOD_SQL
    run = execute(agent, submit(agent, "test-client"))
    other = execute(agent, submit(agent, "globex"))
    kept = rows_left(agent, other.id)
    assert rows_left(agent, run.id)["evidence"] == 1

    assert agent_client.delete(f"{RUNS}/{other.id}").status_code == 404
    response = agent_client.delete(f"{RUNS}/{run.id}")

    assert (response.status_code, response.content) == (204, b"")
    assert set(rows_left(agent, run.id).values()) == {0}
    assert rows_left(agent, other.id) == kept
    assert agent_client.get(f"{RUNS}/{run.id}").status_code == 404
    assert agent_client.delete(f"{RUNS}/{run.id}").status_code == 404


def test_an_unfinished_run_cannot_be_deleted(agent_client, agent):
    run = submit(agent, "test-client")

    response = agent_client.delete(f"{RUNS}/{run.id}")

    assert (response.status_code, response.json()["code"]) == (409, "run_not_finished")
    runs = agent.store.tables.runs
    with (
        pytest.raises(Exception, match="unfinished"),
        agent.store.engine.begin() as conn,
    ):
        conn.execute(runs.delete().where(runs.c.id == run.id))


def test_old_finished_runs_are_purged(agent, clock, fake_llm):
    agent.store.clock = clock
    fake_llm.sql = GOOD_SQL
    old, unfinished = execute(agent), submit(agent)
    clock.advance(10 * 86_400)
    recent = execute(agent)

    assert agent.store.purge_finished(clock() - timedelta(days=5)) == 1
    assert agent.store.purge_finished(clock() - timedelta(days=5)) == 0

    assert set(rows_left(agent, old.id).values()) == {0}
    left = {r.id for r in agent.store.list_runs("acme")}
    assert left == {unfinished.id, recent.id}


@pytest.fixture()
def purges(agent, monkeypatch):
    """The worker with 30 days of retention; results of its purges to come."""
    agent.worker.cfg = agent.worker.cfg.model_copy(
        update={"agent_run_retention_days": 30}
    )
    results: list = []
    calls: list = []

    def purge(before):
        calls.append(before)
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(agent.store, "purge_finished", purge)
    return results, calls


def test_the_worker_purges_in_batches_then_hourly(agent, clock, purges):
    agent.store.clock = clock
    results, calls = purges
    results += [PURGE_BATCH, 3]
    before = metric_total("aibi.agent.runs.deleted", reason="retention")

    for _poll in range(4):
        agent.worker._purge()

    assert calls == [clock() - timedelta(days=30)] * 2
    deleted = metric_total("aibi.agent.runs.deleted", reason="retention") - before
    assert deleted == PURGE_BATCH + 3


def test_a_failed_purge_waits_for_the_next_hour(agent, purges, caplog):
    results, calls = purges
    results += [ConnectionError("down"), 0]

    agent.worker._purge()
    agent.worker._purge()
    assert len(calls) == 1 and "Deleting old runs failed" in caplog.text
    agent.worker._next_purge = 0
    agent.worker._purge()
    assert len(calls) == 2


def test_runs_are_kept_by_default(agent, monkeypatch):
    monkeypatch.setattr(agent.store, "purge_finished", pytest.fail)

    agent.worker._purge()


# ---------------------------------------------------------------------------
# Tokens and cost per task (RELY-5)
# ---------------------------------------------------------------------------

PRICES = {"gpt-4o-mini": ModelPrice(input=1000, output=2000)}


def test_prices_come_from_json_and_must_make_sense(monkeypatch):
    monkeypatch.setenv("LLM_PRICES", '{"m": {"input": 0.15, "output": "0.6"}}')
    assert make_settings().llm_prices == {
        "m": ModelPrice(input=Decimal("0.15"), output=Decimal("0.6"))
    }
    for bad in ('{"m": {"input": -1, "output": 1}}', '{"m": {"input": 1}}'):
        monkeypatch.setenv("LLM_PRICES", bad)
        with pytest.raises(ValidationError):
            make_settings()


def test_a_run_says_what_each_task_cost(agent_client, agent, fake_llm):
    configure(agent, llm_prices=PRICES)
    fake_llm.sql = GOOD_SQL
    fake_llm.plans = ["nonsense"]  # so the planner is asked twice
    cost = metric_total("aibi.agent.run.cost", task="plan")
    tokens = metric_total("aibi.agent.run.tokens", task="plan", type="input")

    run = execute(agent, submit(agent, "test-client"))

    assert run.status is RunStatus.COMPLETED
    # 10 tokens in and 5 out per call: 0.01 + 0.01 USD.
    assert run.usage.by_task["plan"] == TaskUsage(20, 10, Decimal("0.04"))
    sql = run.usage.by_task["sql"]
    assert (
        run.usage.by_task["plan"].input_tokens + sql.input_tokens
        == run.usage.input_tokens
    )
    body = agent_client.get(f"{RUNS}/{run.id}").json()["usage"]
    assert body["by_task"]["plan"] == {
        "input_tokens": 20,
        "output_tokens": 10,
        "estimated_cost_usd": "0.040000",
    }
    assert Decimal(body["estimated_cost_usd"]) == Decimal("0.04") + sql.cost_usd
    assert metric_total("aibi.agent.run.cost", task="plan") - cost == pytest.approx(
        0.04
    )
    assert (
        metric_total("aibi.agent.run.tokens", task="plan", type="input") - tokens == 20
    )


def test_one_model_without_a_price_leaves_the_cost_unknown(agent, fake_llm):
    configure(agent, llm_prices=PRICES, llm_plan_model="unpriced")
    fake_llm.sql = GOOD_SQL

    usage = execute(agent).usage

    assert usage.by_task["plan"].cost_usd is None
    assert usage.by_task["sql"].cost_usd == Decimal("0.02")
    assert usage.cost_usd is None


def test_adding_an_unpriced_amount_makes_the_sum_unknown():
    known = TaskUsage(1, 1, Decimal(1))
    assert (known + known).cost_usd == 2
    assert (known + TaskUsage(1, 1, None)).cost_usd is None


# ---------------------------------------------------------------------------
# Nothing people typed or the data says ends up in logs or spans (RELY-5)
# ---------------------------------------------------------------------------

SECRETS = ("QQobjective", "QQquestion", "QQrow", "QQanswer", "QQcomment")


def everything_logged(caplog):
    """As the JSON log has it: message, extras and traceback."""
    return "\n".join(JsonFormatter().format(r) for r in caplog.records)


def everything_traced():
    return "\n".join(span.to_json() for span in finished_spans())


@pytest.fixture()
def secret_row(resources):
    with resources.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO products (name, category, revenue) "
                "VALUES ('QQrow', 'Home', 1)"
            )
        )
    yield
    with resources.engine.begin() as conn:
        conn.execute(text("DELETE FROM products"))


def test_logs_and_spans_hold_no_text_or_rows(
    agent_client, agent, fake_llm, secret_row, caplog
):
    caplog.set_level(logging.DEBUG)
    SPANS.clear()
    question = {"about": "metric", "text": "QQquestion?", "options": ["A", "B"]}
    step = {"question": "QQquestion about products"}
    fake_llm.sql = GOOD_SQL
    fake_llm.plans = [plan_json(questions=[question]), plan_json(step)]
    body = {"objective": "QQobjective for products", "plan_approval": True}
    run_id = agent_client.post(RUNS, json=body).json()["id"]
    agent_client.post(f"{RUNS}/{run_id}/input", json={"answers": ["QQanswer"]})
    oversight = agent_client.get(f"{RUNS}/{run_id}/oversight").json()
    agent_client.post(
        f"{RUNS}/{run_id}/approvals/{oversight['approvals'][0]['id']}",
        json={"decision": "approve", "comment": "QQcomment"},
    )
    run = agent.store.get_run("test-client", run_id)
    assert run.status is RunStatus.COMPLETED
    evidence = agent.store.list_evidence("test-client", run_id)[0]
    rows = agent.store.get_evidence("test-client", run_id, evidence.id).rows
    assert {"name": "QQrow"} in rows

    # And when things go wrong: a bad plan, a broken tool, a broken store.
    fake_llm.plans = ["QQquestion", "QQquestion"]
    agent_client.post(RUNS, json={"objective": "QQobjective again"})
    fake_llm.sql = "SELECT nope FROM products"
    agent_client.post(RUNS, json={"objective": "QQobjective fails"})
    with agent.store.engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TRIGGER broken BEFORE INSERT ON runs "
                "BEGIN SELECT RAISE(ABORT, 'disk on fire'); END"
            )
        )
    with TestClient(agent_client.app, raise_server_exceptions=False) as broken:
        response = broken.post(RUNS, json={"objective": "QQobjective is lost"})
    assert response.status_code >= 400

    logged, traced = everything_logged(caplog), everything_traced()
    assert "Query executed" in logged and "agent.step" in traced
    assert "disk on fire" in logged  # the failed INSERT was logged
    for secret in SECRETS:
        assert secret not in logged, secret
        assert secret not in traced, secret
