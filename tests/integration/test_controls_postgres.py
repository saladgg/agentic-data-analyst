"""
Controls on a real PostgreSQL: the INSERT-only audit role (audit FEAT-1),
per-client row filters (FEAT-7),
paginated SQL (FEAT-4) and the EXPLAIN cost gate (FEAT-5).

Skipped unless these are set (CI sets all three), e.g. against compose:

    TEST_POSTGRES_OWNER_URL=postgresql+psycopg2://test_user:test_pwd@localhost:5433/ai_bi_db
    TEST_POSTGRES_READONLY_URL=postgresql+psycopg2://ai_bi_readonly:readonly_pwd@localhost:5433/ai_bi_db
    TEST_POSTGRES_AUDIT_URL=postgresql+psycopg2://ai_bi_audit_writer:audit_pwd@localhost:5433/ai_bi_db

The audit role and table come from example/audit_role.sql.
"""

import os
from datetime import UTC, datetime

import pytest
from agentic_data_analyst.core.errors import QueryTooExpensiveError
from agentic_data_analyst.db.session import build_engine_kwargs
from agentic_data_analyst.services.audit import AuditLog
from agentic_data_analyst.services.query_executor import CostLimits, execute_query
from agentic_data_analyst.services.schema_loader import QueryScope
from agentic_data_analyst.services.sql_validator import SQLGuard
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

OWNER_URL = os.getenv("TEST_POSTGRES_OWNER_URL")
READONLY_URL = os.getenv("TEST_POSTGRES_READONLY_URL")
AUDIT_URL = os.getenv("TEST_POSTGRES_AUDIT_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (OWNER_URL and READONLY_URL and AUDIT_URL),
        reason="TEST_POSTGRES_OWNER_URL / _READONLY_URL / _AUDIT_URL not set",
    ),
]

TABLE = "controls_probe"


def entry(**overrides):
    return {
        "created_at": datetime.now(UTC),
        "request_id": "req-1",
        "client_id": "itest",
        "endpoint": "query",
        "source": "llm",
        "outcome": "ok",
        "question_sha256": "abc",
        "question_length": 3,
        "question": None,
        "sql": "SELECT 1",
        "attempts": 1,
        "row_count": 1,
        "truncated": False,
        "latency_ms": 5,
        "input_tokens": 10,
        "output_tokens": 2,
        "sql_model": "m",
        **overrides,
    }


@pytest.fixture(scope="module")
def owner_engine():
    engine = create_engine(OWNER_URL)  # type: ignore[arg-type]
    with engine.begin() as conn:
        conn.execute(text(f"DROP TABLE IF EXISTS {TABLE}"))
        conn.execute(text(f"CREATE TABLE {TABLE} (id int, name text)"))
        conn.execute(
            text(
                f"INSERT INTO {TABLE} SELECT g, 'n' || g FROM generate_series(1, 50) g"
            )
        )
        conn.execute(text(f"ANALYZE {TABLE}"))
    yield engine
    with engine.begin() as conn:
        conn.execute(text(f"DROP TABLE IF EXISTS {TABLE}"))
    engine.dispose()


@pytest.fixture()
def readonly_session(owner_engine):
    engine = create_engine(
        READONLY_URL,  # type: ignore[arg-type]
        **build_engine_kwargs(READONLY_URL, 2000, 5000),  # type: ignore[arg-type]
    )
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.fixture()
def audit_engine():
    engine = create_engine(AUDIT_URL)  # type: ignore[arg-type]
    yield engine
    engine.dispose()


# ---------------------------------------------------------------------------
# Audit role
# ---------------------------------------------------------------------------


def test_audit_role_can_insert(audit_engine, owner_engine):
    marker = f"req-{datetime.now(UTC).timestamp()}"

    assert AuditLog(audit_engine, "audit").write(entry(request_id=marker))

    with owner_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT client_id, input_tokens FROM audit.query_log"
                " WHERE request_id = :r"
            ),
            {"r": marker},
        ).one()
    assert tuple(row) == ("itest", 10)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM audit.query_log",
        "UPDATE audit.query_log SET outcome = 'x'",
        "DELETE FROM audit.query_log",
        "TRUNCATE audit.query_log",
        f"SELECT * FROM public.{TABLE}",
    ],
)
def test_audit_role_can_do_nothing_else(audit_engine, owner_engine, sql):
    with pytest.raises(DBAPIError, match="permission denied"):
        with audit_engine.begin() as conn:
            conn.execute(text(sql))


def test_query_role_cannot_see_the_audit_log(readonly_session):
    with pytest.raises(DBAPIError, match="permission denied"):
        readonly_session.execute(text("SELECT * FROM audit.query_log"))


# ---------------------------------------------------------------------------
# Pagination and cost gate
# ---------------------------------------------------------------------------

SCOPE = QueryScope(schema="public", columns={TABLE: [("id", "INT"), ("name", "TEXT")]})


def test_pages_partition_an_ordered_result(readonly_session):
    guard = SQLGuard(1000)
    base = (
        f"WITH t AS (SELECT id FROM {TABLE} WHERE id <= 25)"
        " SELECT id FROM t ORDER BY id"
    )

    pages = [
        execute_query(
            readonly_session,
            guard.page(base, SCOPE, limit=10, offset=offset),
            max_rows=10,
        )
        for offset in (0, 10, 20)
    ]

    ids = [r["id"] for page in pages for r in page.rows]
    assert ids == list(range(1, 26))
    assert [p.truncated for p in pages] == [True, True, False]


def test_cost_gate_uses_real_plans(readonly_session):
    sql = f"SELECT a.id FROM {TABLE} a CROSS JOIN {TABLE} b"  # 2,500 rows

    with pytest.raises(QueryTooExpensiveError, match="estimated rows"):
        execute_query(readonly_session, sql, cost_limits=CostLimits(max_rows=100))
    with pytest.raises(QueryTooExpensiveError, match="estimated cost"):
        execute_query(readonly_session, sql, cost_limits=CostLimits(max_cost=1))

    rows = execute_query(
        readonly_session, sql, max_rows=5, cost_limits=CostLimits(10**9, 10**9)
    )
    assert len(rows.rows) == 5


def test_row_filters_hold_on_postgres(readonly_session):
    """Per-client row filters (audit FEAT-7), including a CTE that shadows
    the table's name and a self-join."""
    from agentic_data_analyst.services.sql_validator import apply_row_filters

    filters = {TABLE: "id <= 3"}
    queries = [
        f"SELECT id FROM {TABLE} ORDER BY id",
        f"WITH {TABLE} AS (SELECT * FROM {TABLE}) SELECT id FROM {TABLE} ORDER BY id",
        f"SELECT a.id FROM {TABLE} a JOIN {TABLE} b ON b.id = a.id ORDER BY a.id",
    ]

    for sql in queries:
        rows = execute_query(readonly_session, apply_row_filters(sql, filters)).rows
        assert [r["id"] for r in rows] == [1, 2, 3], sql
