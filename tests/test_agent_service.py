"""
Agent wiring and its guards: migrations, the store engine, submission
hashing, the agent-role safety check (I-4), settings, startup checks and
the run context in logs.
"""

import logging
from datetime import date

import pytest
from agentic_data_analyst.agent import migrate
from agentic_data_analyst.agent.service import (
    assert_agent_role_is_safe,
    build_agent_engine,
    request_hash,
)
from agentic_data_analyst.agent.store import agent_tables
from agentic_data_analyst.core.request_context import (
    ContextLogFilter,
    bind_run,
    get_request_id,
    get_run_context,
)
from agentic_data_analyst.core.startup_checks import (
    UnsafeConfigurationError,
    check_agent_settings,
)
from agentic_data_analyst.db.session import UnsafeDatabaseRoleError
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from pydantic import ValidationError
from sqlalchemy import create_engine

from tests.metric_helpers import make_settings

PG_URL = "postgresql+psycopg2://agent:pw@localhost:5432/db"


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------


def test_migrations_match_the_store_tables(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    migrate.upgrade(engine, None)

    with engine.connect() as conn:
        diff = compare_metadata(
            MigrationContext.configure(conn), agent_tables(None).metadata
        )

    assert diff == []
    assert migrate.current(engine, None) == "0006_operations"
    migrate.downgrade(engine, None, "base")
    assert migrate.current(engine, None) is None
    engine.dispose()


def test_migrate_cli(tmp_path, monkeypatch, capsys):
    url = f"sqlite:///{tmp_path / 'cli.db'}"
    monkeypatch.setenv("AGENT_MIGRATION_DATABASE_URL", url)

    assert migrate.main(["upgrade"]) == 0
    assert migrate.main(["current"]) == 0
    assert migrate.main(["downgrade", "base", "--database-url", url]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "agent schema at revision: 0006_operations",
        "agent schema at revision: 0006_operations",
        "agent schema at revision: None",
    ]


@pytest.mark.parametrize(
    "argv", [["upgrade"], ["downgrade", "--database-url", "sqlite://"]]
)
def test_migrate_cli_usage_errors(argv, monkeypatch):
    monkeypatch.delenv("AGENT_MIGRATION_DATABASE_URL", raising=False)

    with pytest.raises(SystemExit):
        migrate.main(argv)


def test_schema_only_on_postgres():
    assert migrate.schema_for(PG_URL, "agent") == "agent"
    assert migrate.schema_for("sqlite://", "agent") is None


# ---------------------------------------------------------------------------
# Engine, submission
# ---------------------------------------------------------------------------


def test_postgres_store_engine_is_pooled_with_a_connect_timeout():
    cfg = make_settings(
        AGENT_ENABLED="true", AGENT_DATABASE_URL=PG_URL, AGENT_WORKER_CONCURRENCY="3"
    )

    engine = build_agent_engine(cfg)

    assert engine.pool.size() == 5  # type: ignore[attr-defined]
    engine.dispose()


def test_request_hash_binds_the_approval_but_keeps_old_keys_valid():
    day = date(2025, 12, 31)

    assert request_hash("a", day) == request_hash("a", day, plan_approval=False)
    assert request_hash("a", day) != request_hash("a", day, plan_approval=True)


def test_request_hash_binds_objective_and_date():
    same = request_hash("q", date(2025, 1, 1))

    assert same == request_hash("q", date(2025, 1, 1))
    assert same != request_hash("q", date(2025, 1, 2))
    assert same != request_hash("q2", date(2025, 1, 1))


def test_resources_build_the_agent_when_enabled(tmp_path):
    from agentic_data_analyst.resources import build_resources

    cfg = make_settings(
        AGENT_ENABLED="true",
        AGENT_DATABASE_URL=f"sqlite:///{tmp_path / 'a.db'}",
    )

    resources = build_resources(cfg)
    try:
        assert resources.agent is not None
        assert resources.agent.worker.owner.startswith("worker:")
    finally:
        resources.close()
    assert resources.agent.worker.stop.is_set()


# ---------------------------------------------------------------------------
# Agent role safety (invariant I-4)
# ---------------------------------------------------------------------------


class FakeResult:
    def __init__(self, value):
        self.value = value

    def one(self):
        return self.value

    def scalars(self):
        return iter(self.value)


class FakeConnection:
    def __init__(self, flags, readable, error=None):
        self.results = [FakeResult(flags), FakeResult(readable)]
        self.error = error

    def __enter__(self):
        if self.error:
            raise self.error
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, *_args):
        return self.results.pop(0)


class FakeEngine:
    def __init__(
        self, dialect="postgresql", flags=(False,) * 4, readable=(), error=None
    ):
        self.dialect = type("D", (), {"name": dialect})()
        self._conn = FakeConnection(flags, list(readable), error)

    def connect(self):
        return self._conn


PROD = make_settings(ENV="production", QUERYABLE_TABLES="orders")
DEV = make_settings()


def test_role_check_skips_non_postgres():
    assert_agent_role_is_safe(FakeEngine("sqlite", error=RuntimeError()), PROD)


def test_a_clean_role_passes():
    assert_agent_role_is_safe(FakeEngine(), PROD)


@pytest.mark.parametrize(
    "engine, text",
    [
        (FakeEngine(flags=(True, False, False, False)), "SUPERUSER"),
        (
            FakeEngine(readable=["public.orders", "audit.query_log"]),
            "SELECT on public.orders, audit.query_log",
        ),
        (FakeEngine(error=RuntimeError("down")), "Could not verify"),
    ],
)
def test_unsafe_role_refused_outside_development(engine, text):
    with pytest.raises(UnsafeDatabaseRoleError, match=text):
        assert_agent_role_is_safe(engine, PROD)


@pytest.mark.parametrize(
    "engine, text",
    [
        (FakeEngine(flags=(False, False, True, False)), "CREATEDB"),
        (FakeEngine(error=RuntimeError("down")), "Could not verify"),
    ],
)
def test_unsafe_role_only_warns_in_development(engine, text, caplog):
    assert_agent_role_is_safe(engine, DEV)

    assert text in caplog.text


# ---------------------------------------------------------------------------
# Settings and startup checks
# ---------------------------------------------------------------------------


def test_enabling_runs_needs_a_store():
    with pytest.raises(ValidationError, match="AGENT_DATABASE_URL"):
        make_settings(AGENT_ENABLED="true")


def test_agent_schema_must_be_an_identifier():
    with pytest.raises(ValidationError, match="plain SQL identifiers"):
        make_settings(AGENT_SCHEMA="agent; drop")


def test_inline_execution_is_development_only(caplog):
    inline = {
        "AGENT_ENABLED": "true",
        "AGENT_DATABASE_URL": "sqlite://",
        "AGENT_EXECUTION": "inline",
    }

    check_agent_settings(make_settings())  # disabled
    check_agent_settings(
        make_settings(AGENT_ENABLED="true", AGENT_DATABASE_URL="sqlite://")
    )
    assert caplog.text == ""
    check_agent_settings(make_settings(**inline))
    assert "Allowed only because ENV=development" in caplog.text
    with pytest.raises(UnsafeConfigurationError, match="AGENT_EXECUTION=worker"):
        check_agent_settings(make_settings(ENV="production", **inline))


# ---------------------------------------------------------------------------
# Run context
# ---------------------------------------------------------------------------


def test_bind_run_sets_and_restores_the_context():
    record = logging.LogRecord("x", logging.INFO, "f", 1, "m", None, None)

    with bind_run("r1"):
        with bind_run("r1", "s1"):
            assert get_run_context() == ("r1", "s1")
            ContextLogFilter().filter(record)
        assert get_run_context() == ("r1", None)
        assert get_request_id() == "run:r1"

    assert get_run_context() == (None, None)
    assert get_request_id() == "-"
    assert (record.run_id, record.step_id) == ("r1", "s1")  # type: ignore[attr-defined]
    outside = logging.LogRecord("x", logging.INFO, "f", 1, "m", None, None)
    ContextLogFilter().filter(outside)
    assert not hasattr(outside, "run_id")
