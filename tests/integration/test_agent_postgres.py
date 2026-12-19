"""
Analysis-run storage on a real PostgreSQL (agent backlog RUN-2, RUN-3,
RUN-5, EVD-1): the migrations, the agent role's privileges in both
directions (invariant I-4), SKIP LOCKED claiming, insert-only plans,
evidence, metrics, findings and reports, replies that can't be rewritten,
two decisions at once, deleting whole runs, a killed worker, and the audit
log's run columns.

Skipped unless these are set (CI sets them), e.g. against compose:

    TEST_POSTGRES_OWNER_URL=postgresql+psycopg2://test_user:test_pwd@localhost:5433/ai_bi_db
    TEST_POSTGRES_AGENT_URL=postgresql+psycopg2://ai_bi_agent:agent_pwd@localhost:5433/ai_bi_db
    TEST_POSTGRES_READONLY_URL=postgresql+psycopg2://ai_bi_readonly:readonly_pwd@localhost:5433/ai_bi_db
    TEST_POSTGRES_AUDIT_URL=postgresql+psycopg2://ai_bi_audit_writer:audit_pwd@localhost:5433/ai_bi_db

The agent role and schema come from example/agent_role.sql (run with
owner_role set to the owner above); the tests run the migrations.
"""

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from agentic_data_analyst.agent import migrate
from agentic_data_analyst.agent.models import (
    Ambiguity,
    ApprovalKind,
    Question,
    RunStatus,
    StepStatus,
    single_question_plan,
)
from agentic_data_analyst.agent.report.models import Profile
from agentic_data_analyst.agent.service import assert_agent_role_is_safe
from agentic_data_analyst.agent.store import Analysis, NewRun, RunStore, agent_tables
from agentic_data_analyst.core.errors import RunNotFinishedError, RunNotWaitingError
from agentic_data_analyst.core.request_context import bind_run
from agentic_data_analyst.db.session import UnsafeDatabaseRoleError
from agentic_data_analyst.services.audit import AuditLog, audited
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from tests.integration import crash_worker
from tests.metric_helpers import make_settings
from tests.test_agent_store import make_report

OWNER_URL = os.getenv("TEST_POSTGRES_OWNER_URL")
AGENT_URL = os.getenv("TEST_POSTGRES_AGENT_URL")
READONLY_URL = os.getenv("TEST_POSTGRES_READONLY_URL")
AUDIT_URL = os.getenv("TEST_POSTGRES_AUDIT_URL")
SCHEMA = "agent"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (OWNER_URL and AGENT_URL and READONLY_URL and AUDIT_URL),
        reason="TEST_POSTGRES_{OWNER,AGENT,READONLY,AUDIT}_URL not set",
    ),
]


@pytest.fixture(scope="module")
def owner():
    engine = create_engine(OWNER_URL)  # type: ignore[arg-type]
    migrate.upgrade(engine, SCHEMA)
    yield engine
    engine.dispose()


@pytest.fixture()
def store(owner):
    with owner.begin() as conn:
        conn.execute(
            text(
                f"TRUNCATE {SCHEMA}.approvals, {SCHEMA}.clarifications, "
                f"{SCHEMA}.reports, {SCHEMA}.findings, {SCHEMA}.metrics, "
                f"{SCHEMA}.evidence, {SCHEMA}.plans, "
                f"{SCHEMA}.run_events, {SCHEMA}.steps, {SCHEMA}.runs"
            )
        )
    engine = create_engine(AGENT_URL)  # type: ignore[arg-type]
    yield RunStore(engine, SCHEMA, lease_seconds=60)
    engine.dispose()


def queue(store, client="acme"):
    run, _ = store.create_run(
        NewRun(client, "Revenue by country?", date(2025, 12, 31), "k-" + client),
        max_active=10,
    )
    return run


def test_migrations_match_the_store_tables(owner):
    def only_agent(name, type_, _parent):
        return type_ != "schema" or name == SCHEMA

    with owner.connect() as conn:
        context = MigrationContext.configure(
            conn,
            opts={
                "include_schemas": True,
                "include_name": only_agent,
                "version_table_schema": SCHEMA,
            },
        )
        diff = compare_metadata(context, agent_tables(SCHEMA).metadata)

    assert diff == []
    assert migrate.current(owner, SCHEMA) == "0006_operations"


def test_agent_role_holds_run_state_only(owner):
    agent = create_engine(AGENT_URL)  # type: ignore[arg-type]
    production = make_settings(ENV="production", QUERYABLE_TABLES="agent_probe")
    with owner.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS public.agent_probe (id int)"))
    try:
        assert_agent_role_is_safe(agent, production)
        for table in ("public.agent_probe", "audit.query_log"):
            with agent.connect() as conn, pytest.raises(ProgrammingError):
                conn.execute(text(f"SELECT 1 FROM {table}"))
        with agent.connect() as conn, pytest.raises(ProgrammingError):
            conn.execute(text(f"CREATE TABLE {SCHEMA}.sneaky (id int)"))
        # The owner is a superuser: exactly what the check refuses.
        with pytest.raises(UnsafeDatabaseRoleError, match="SUPERUSER"):
            assert_agent_role_is_safe(owner, production)
    finally:
        agent.dispose()


def test_query_role_cannot_see_run_state():
    readonly = create_engine(READONLY_URL)  # type: ignore[arg-type]
    try:
        with readonly.connect() as conn, pytest.raises(ProgrammingError):
            conn.execute(text(f"SELECT 1 FROM {SCHEMA}.runs"))
    finally:
        readonly.dispose()


def test_a_run_lifecycle_as_the_agent_role(store):
    run = store.claim("w1", run_id=queue(store).id)
    run = store.transition(run, RunStatus.PLANNING, "w1")
    plan = single_question_plan("Revenue by country?")
    run = store.save_plan(run, plan, "w1")
    run = store.transition(run, RunStatus.EXECUTING, "w1")
    store.start_step(run, plan.steps[0], 0, "w1")
    run = store.finish_step(
        run,
        plan.steps[0],
        "w1",
        status=StepStatus.COMPLETED,
        input_tokens=10,
        output_tokens=5,
        output={"result": [{"country": "Kenya", "revenue": "1.50"}]},
    )
    run = store.transition(run, RunStatus.ANALYSING, "w1")
    run = store.transition(run, RunStatus.REPORTING, "w1")
    run = store.transition(run, RunStatus.COMPLETED, "w1")

    assert run.plan == plan and run.usage.tokens == 15
    assert run.started_at is not None and run.started_at.tzinfo is not None
    (step,) = store.list_steps("acme", run.id)
    assert step.output == {"result": [{"country": "Kenya", "revenue": "1.50"}]}
    assert len(store.list_events("acme", run.id)) == 9
    assert store.list_runs("other") == []


def test_what_a_run_found_is_insert_only_for_the_agent_role(store):
    from datetime import UTC, datetime

    from agentic_data_analyst.agent.models import (
        Caveat,
        Column,
        Denominator,
        Evidence,
        Finding,
        FindingKind,
        Metric,
        Undefined,
        Unit,
    )

    run = store.claim("w1", run_id=queue(store).id)
    run = store.transition(run, RunStatus.PLANNING, "w1")
    run = store.save_plan(run, single_question_plan("Revenue?"), "w1")
    now = datetime.now(UTC)
    evidence = Evidence(
        id="00000000-0000-0000-0000-000000000001",
        run_id=run.id,
        client_id=run.client_id,
        step_id="s1",
        question="Revenue?",
        sql="SELECT 1",
        assumptions=(),
        columns=(Column("revenue", "number"),),
        rows=({"revenue": "1.50"},),
        row_count=1,
        truncated=False,
        source="llm",
        executed_at=now,
        scope_fingerprint="s",
        context_fingerprint="c",
        sql_model="m",
        size_bytes=20,
        created_at=now,
        roles={"measure": "revenue"},
    )
    assert store.add_evidence(run, "w1", evidence, max_run_bytes=1000)
    assert store.get_evidence("acme", run.id, evidence.id) == evidence

    metric = Metric(
        id="s2m1",
        run_id=run.id,
        client_id=run.client_id,
        step_id="s2",
        op="period_change",
        name="pct_change",
        measure="revenue",
        unit=Unit.PERCENT,
        evidence_ids=(evidence.id,),
        created_at=now,
        value=Decimal("-83.3333"),
        segment="Uganda",
        period="2025-12",
        comparison_period="2025-07",
        denominator=Denominator("revenue in 2025-07", Decimal("5190.00")),
        params={"input": "s1"},
        caveats=(Caveat("tie", "Two are tied."),),
    )
    undefined = replace(
        metric,
        id="s2m2",
        value=None,
        undefined=Undefined.MISSING_VALUE,
        denominator=None,
    )
    store.add_metrics(run, "w1", (metric, undefined))
    store.add_metrics(run, "w1", (metric, undefined))  # a retried step
    assert store.list_metrics("acme", run.id) == [metric, undefined]
    with store.engine.connect() as conn:  # SQL NULL, not a JSON null
        nulls = conn.execute(
            text(f"SELECT count(*) FROM {SCHEMA}.metrics WHERE denominator IS NULL")
        ).scalar_one()
    assert nulls == 1
    finding = Finding(
        id="f1",
        run_id=run.id,
        client_id=run.client_id,
        kind=FindingKind.ANOMALY,
        topic="largest_decrease",
        measure="revenue",
        metric_ids=("s2m1",),
        evidence_ids=(evidence.id,),
        created_at=now,
        segment="Uganda",
        validated=True,
    )
    run = store.transition(run, RunStatus.EXECUTING, "w1")
    run = store.transition(run, RunStatus.ANALYSING, "w1")
    run = store.transition(
        run, RunStatus.REPORTING, "w1", analysis=Analysis((finding,), [])
    )
    report = make_report(run)
    store.transition(run, RunStatus.COMPLETED, "w1", report=report)
    assert store.get_report("acme", run.id, Profile.ANALYST) == report
    assert store.add_report("acme", report) == (report, False)
    assert store.list_findings("acme", run.id) == [finding]

    # UPDATE hits the trigger; DELETE isn't even granted (agent_role.sql).
    for table in ("plans", "evidence", "metrics", "findings", "reports"):
        for statement in (
            f"UPDATE {SCHEMA}.{table} SET client_id = 'intruder'",
            f"DELETE FROM {SCHEMA}.{table}",
        ):
            with (
                pytest.raises(DBAPIError, match="insert-only|permission denied"),
                store.engine.begin() as conn,
            ):
                conn.execute(text(statement))


def waiting_for_approval(store):
    run = store.claim("w1", run_id=queue(store).id)
    run = store.transition(run, RunStatus.PLANNING, "w1")
    run = store.save_plan(run, single_question_plan("Revenue?"), "w1")
    run = store.request_approval(
        run,
        "w1",
        kind=ApprovalKind.PLAN,
        reason="Asked for.",
        estimated_tokens=3000,
        ttl=timedelta(hours=1),
    )
    (approval,) = store.list_approvals("acme", run.id)
    return run, approval


def test_questions_and_answers_as_the_agent_role(store):
    run = store.claim("w1", run_id=queue(store).id)
    run = store.transition(run, RunStatus.PLANNING, "w1")
    question = Question(Ambiguity.METRIC, "By what?", ("Sales", "Orders"))
    run = store.ask(run, "w1", [question], ttl=timedelta(hours=1))
    assert store.claim("w2") is None
    assert store.get_clarification("acme", run.id).answers is None

    run = store.answer("acme", run.id, ["Sales"], by="acme")

    assert run.status is RunStatus.PLANNING
    assert store.get_clarification("acme", run.id).answers == ("Sales",)
    assert store.claim("w2").id == run.id


def test_a_settled_reply_cannot_be_rewritten(store):
    run, approval = waiting_for_approval(store)
    store.decide("acme", run.id, approval.id, approve=False, by="acme")

    for statement in (
        f"UPDATE {SCHEMA}.approvals SET decision = 'approved'",
        f"DELETE FROM {SCHEMA}.approvals",
    ):
        with (
            pytest.raises(DBAPIError, match="insert-only|permission denied"),
            store.engine.begin() as conn,
        ):
            conn.execute(text(statement))


def test_of_two_decisions_at_once_one_counts(store):
    for _ in range(5):
        run, approval = waiting_for_approval(store)
        start = Barrier(2)

        def decide(approve, run=run, approval=approval, start=start):
            start.wait()
            try:
                store.decide("acme", run.id, approval.id, approve=approve, by="acme")
            except RunNotWaitingError:
                return None
            return approve

        with ThreadPoolExecutor(2) as pool:
            won = [d for d in pool.map(decide, (True, False)) if d is not None]

        assert len(won) == 1
        (approval,) = store.list_approvals("acme", run.id)
        assert approval.decision == ("approved" if won[0] else "rejected")
        status = RunStatus.EXECUTING if won[0] else RunStatus.CANCELLED
        assert store.reload(run).status is status
        with store.engine.begin() as conn:  # the next one reuses the key
            conn.execute(text(f"UPDATE {SCHEMA}.runs SET idempotency_key = NULL"))


def test_expired_waits_are_cancelled(store):
    run, _ = waiting_for_approval(store)
    late = store.clock() + timedelta(hours=2)
    store.clock = lambda: late

    ((expired, kind),) = store.expire_waits()

    assert (expired.id, kind) == (run.id, ApprovalKind.PLAN)
    assert expired.error_code == "approval_expired"
    assert store.expire_waits() == []


# ---------------------------------------------------------------------------
# Deleting (RELY-4), claiming and crashing (RELY-2)
# ---------------------------------------------------------------------------

CHILDREN = (
    "steps run_events plans evidence metrics findings reports clarifications approvals"
).split()


def counts(owner, run_id):
    with owner.connect() as conn:
        return {
            table: conn.execute(
                text(f"SELECT count(*) FROM {SCHEMA}.{table} WHERE run_id = :id"),
                {"id": run_id},
            ).scalar_one()
            for table in CHILDREN
        }


def test_the_agent_role_deletes_finished_runs_whole(store, owner):
    waiting, _ = waiting_for_approval(store)
    with pytest.raises(RunNotFinishedError):
        store.delete_run("acme", waiting.id)
    with (
        pytest.raises(DBAPIError, match="is unfinished"),
        store.engine.begin() as conn,
    ):
        conn.execute(text(f"DELETE FROM {SCHEMA}.runs"))
    run = store.request_cancel("acme", waiting.id)
    before = counts(owner, run.id)
    assert before["plans"] == before["approvals"] == 1 and before["run_events"]

    # Nothing can be taken out of a run, by the role or by the owner.
    for table in CHILDREN:
        with pytest.raises(ProgrammingError), store.engine.begin() as conn:
            conn.execute(text(f"DELETE FROM {SCHEMA}.{table}"))
    for table in ("plans", "approvals"):
        with pytest.raises(DBAPIError, match="insert-only"), owner.begin() as conn:
            conn.execute(text(f"DELETE FROM {SCHEMA}.{table}"))
    assert counts(owner, run.id) == before

    store.delete_run("acme", run.id)

    assert set(counts(owner, run.id).values()) == {0}


def test_old_runs_are_purged_as_the_agent_role(store, owner):
    old, recent = queue(store, "acme"), queue(store, "globex")
    for run in (old, recent):
        store.request_cancel(run.client_id, run.id)
    with owner.begin() as conn:
        conn.execute(
            text(
                f"UPDATE {SCHEMA}.runs SET finished_at = now() - interval '9 days' "
                "WHERE id = :id"
            ),
            {"id": old.id},
        )

    assert store.purge_finished(store.clock() - timedelta(days=8)) == 1

    assert store.list_runs("acme") == []
    assert [r.id for r in store.list_runs("globex")] == [recent.id]


def test_one_of_two_workers_claims_a_run(store):
    for attempt in range(20):
        run = queue(store, f"client-{attempt}")
        start = Barrier(2)

        def claim(owner_id, run=run, start=start):
            start.wait()
            return store.claim(owner_id, run_id=run.id)

        with ThreadPoolExecutor(2) as pool:
            claims = list(pool.map(claim, ("worker-a", "worker-b")))

        (won,) = [c for c in claims if c is not None]
        held = store.get_run(run.client_id, run.id)
        assert held.lease_owner == won.lease_owner and held.lease_expiries == 0


def test_a_killed_worker_loses_no_completed_step(store, owner):
    """
    A real worker process, killed with SIGKILL in the middle of its second
    step: another one takes the run over once the lease has run out.
    """
    with owner.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS public.crash_probe"))
        conn.execute(text("CREATE TABLE public.crash_probe (region text, n int)"))
        conn.execute(text("INSERT INTO public.crash_probe VALUES ('north', 1)"))
    run = queue(store)
    worker = subprocess.Popen(
        [sys.executable, "-m", "tests.integration.crash_worker"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        lines = iter(worker.stdout.readline, "")  # type: ignore[union-attr]
        assert any(line.strip() == crash_worker.HANGING for line in lines)
    finally:
        worker.kill()
        worker.wait()
        worker.stdout.close()  # type: ignore[union-attr]

    first, second = store.list_steps("acme", run.id)
    assert (first.status, second.status) == (StepStatus.COMPLETED, StepStatus.RUNNING)
    (evidence,) = store.list_evidence("acme", run.id)

    provider = crash_worker.Provider()
    agent, resources = crash_worker.build(provider)
    try:
        assert agent.store.claim("too-early", run_id=run.id) is None
        deadline = time.monotonic() + 10
        while not agent.worker.run_once():
            assert time.monotonic() < deadline, "the lease never ran out"
            time.sleep(0.1)
    finally:
        resources.close()

    finished = store.get_run("acme", run.id)
    assert (finished.status, finished.lease_expiries) == (RunStatus.COMPLETED, 1)
    assert provider.asked == [crash_worker.SECOND]
    again, resumed = store.list_steps("acme", run.id)
    assert again == first
    assert resumed.status is StepStatus.COMPLETED
    kept = store.list_evidence("acme", run.id)
    assert [e.step_id for e in kept] == ["s1", "s2"] and kept[0] == evidence
    with owner.connect() as conn:
        audited_steps = conn.execute(
            text("SELECT step_id FROM audit.query_log WHERE run_id = :id ORDER BY 1"),
            {"id": run.id},
        ).scalars()
        # The query the first worker was waiting for never reached the log.
        assert list(audited_steps) == ["s1", "s2"]


def test_migrations_round_trip(owner):
    schema = "agent_migration_check"
    with owner.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    try:
        migrate.upgrade(owner, schema, "0001_runs")
        with owner.begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO {schema}.runs (id, client_id, status, objective, "
                    "as_of, plan, input_tokens, output_tokens, ask_data_calls, "
                    "steps_completed, lease_expiries, trace_context, created_at, "
                    "updated_at) VALUES ('r1', 'acme', 'executing', 'o', "
                    "'2025-12-31', '{\"steps\": []}', 0, 0, 0, 0, 0, '{}', "
                    "now(), now())"
                )
            )
            # A role set up before migration 0006, with no DELETE yet.
            conn.execute(text(f"GRANT INSERT ON {schema}.runs TO ai_bi_agent"))
        migrate.upgrade(owner, schema)
        may_delete = text("SELECT has_table_privilege('ai_bi_agent', :table, 'DELETE')")
        with owner.connect() as conn:
            assert conn.execute(may_delete, {"table": f"{schema}.runs"}).scalar_one()
            assert not conn.execute(
                may_delete, {"table": f"{schema}.plans"}
            ).scalar_one()
        with owner.connect() as conn:
            version = conn.execute(
                text(f"SELECT plan_version FROM {schema}.runs")
            ).scalar_one()
            plans = conn.execute(
                text(f"SELECT run_id, version FROM {schema}.plans")
            ).all()
        assert version == 1 and plans == [("r1", 1)]  # Phase 1's plan backfilled

        migrate.downgrade(owner, schema, "0001_runs")
        assert migrate.current(owner, schema) == "0001_runs"
        with owner.connect() as conn:
            assert not conn.execute(
                may_delete, {"table": f"{schema}.runs"}
            ).scalar_one()
        migrate.downgrade(owner, schema, "base")
    finally:
        with owner.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))


def test_claim_skips_rows_another_transaction_has_locked(store, owner):
    first, second = queue(store, "a"), queue(store, "b")

    with owner.begin() as conn:
        conn.execute(
            text(f"SELECT 1 FROM {SCHEMA}.runs WHERE id = :id FOR UPDATE"),
            {"id": first.id},
        )
        claimed = store.claim("w1")  # first is locked: SKIP LOCKED moves on

    assert claimed.id == second.id
    assert store.claim("w2").id == first.id


def test_audit_rows_carry_the_run(owner):
    audit = AuditLog(create_engine(AUDIT_URL), "audit")  # type: ignore[arg-type]
    cfg = make_settings()
    try:
        with bind_run("run-integration", "s1"):
            with audited(audit, cfg, client_id="acme", endpoint="agent") as record:
                record.sql = "SELECT 1"
    finally:
        audit.close()

    with owner.connect() as conn:
        row = conn.execute(
            text(
                "SELECT endpoint, step_id, request_id FROM audit.query_log "
                "WHERE run_id = 'run-integration' ORDER BY id DESC LIMIT 1"
            )
        ).one()
    assert tuple(row) == ("agent", "s1", "run:run-integration")
