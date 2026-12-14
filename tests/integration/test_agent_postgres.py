"""
Analysis-run storage on a real PostgreSQL (agent backlog RUN-2, RUN-3,
RUN-5): the migrations, the agent role's privileges in both directions
(invariant I-4), SKIP LOCKED claiming, and the audit log's run columns.

Skipped unless these are set (CI sets them), e.g. against compose:

    TEST_POSTGRES_OWNER_URL=postgresql+psycopg2://test_user:test_pwd@localhost:5433/ai_bi_db
    TEST_POSTGRES_AGENT_URL=postgresql+psycopg2://ai_bi_agent:agent_pwd@localhost:5433/ai_bi_db
    TEST_POSTGRES_READONLY_URL=postgresql+psycopg2://ai_bi_readonly:readonly_pwd@localhost:5433/ai_bi_db
    TEST_POSTGRES_AUDIT_URL=postgresql+psycopg2://ai_bi_audit_writer:audit_pwd@localhost:5433/ai_bi_db

The agent role and schema come from example/agent_role.sql (run with
owner_role set to the owner above); the tests run the migrations.
"""

import os
from datetime import date

import pytest
from ai_bi_analytics.agent import migrate
from ai_bi_analytics.agent.models import RunStatus, StepStatus, single_question_plan
from ai_bi_analytics.agent.service import assert_agent_role_is_safe
from ai_bi_analytics.agent.store import NewRun, RunStore, agent_tables
from ai_bi_analytics.core.request_context import bind_run
from ai_bi_analytics.db.session import UnsafeDatabaseRoleError
from ai_bi_analytics.services.audit import AuditLog, audited
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from tests.metric_helpers import make_settings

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
            text(f"TRUNCATE {SCHEMA}.run_events, {SCHEMA}.steps, {SCHEMA}.runs")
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
    assert migrate.current(owner, SCHEMA) == "0001_runs"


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
    run = store.transition(run, RunStatus.COMPLETED, "w1")

    assert run.plan == plan and run.usage.tokens == 15
    assert run.started_at is not None and run.started_at.tzinfo is not None
    (step,) = store.list_steps("acme", run.id)
    assert step.output == {"result": [{"country": "Kenya", "revenue": "1.50"}]}
    assert len(store.list_events("acme", run.id)) == 7
    assert store.list_runs("other") == []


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
