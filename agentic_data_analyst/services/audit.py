"""
Query audit log (audit FEAT-1).

One row per ``/api/query`` and ``/api/query/next`` request that reached
the pipeline, and per query an analysis run made (``endpoint = 'agent'``,
with ``run_id`` and ``step_id``): who asked, what ran, how it ended, how
long it took and how many tokens it cost. Requests refused before that
(401, 429) are in the access log, not here.

Written through its own connection (``AUDIT_DATABASE_URL``), normally as
a role that may only INSERT into ``<AUDIT_SCHEMA>.query_log`` (see
example/audit_role.sql). The query role stays read-only and can't see the
audit schema; the audit role can't read what it wrote.

A write that fails is logged and counted (``aibi.audit.failures``) but
doesn't fail the request: the answer has already been computed and paid
for. Alert on that metric if the log must be complete.
"""

import hashlib
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Engine,
    FetchedValue,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
)
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.errors import AppError
from agentic_data_analyst.core.request_context import get_request_id, get_run_context
from agentic_data_analyst.db.errors import translate_db_error
from agentic_data_analyst.services.pipeline import RunRecord

logger = logging.getLogger(__name__)

TABLE_NAME = "query_log"


def audit_table(schema: str | None) -> Table:
    """Must match example/audit_role.sql, which creates it."""
    return Table(
        TABLE_NAME,
        MetaData(schema=schema),
        # Assigned by the database (GENERATED ALWAYS AS IDENTITY in
        # Postgres). autoincrement=False stops SQLAlchemy fetching the next
        # value itself, which would need a sequence privilege.
        Column(
            "id",
            BigInteger().with_variant(Integer, "sqlite"),
            primary_key=True,
            autoincrement=False,
            server_default=FetchedValue(),
        ),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("request_id", String(64), nullable=False),
        Column("client_id", String(64), nullable=False),
        Column("endpoint", String(16), nullable=False),
        Column("source", String(8), nullable=False),
        Column("outcome", String(40), nullable=False),
        Column("question_sha256", String(16)),
        Column("question_length", Integer),
        Column("question", Text),
        Column("sql", Text),
        Column("attempts", Integer, nullable=False),
        Column("row_count", Integer),
        Column("truncated", Boolean),
        Column("latency_ms", Integer, nullable=False),
        Column("input_tokens", Integer, nullable=False),
        Column("output_tokens", Integer, nullable=False),
        Column("sql_model", String(100), nullable=False),
        # Set when the query ran inside an analysis run (agent RUN-5).
        Column("run_id", String(36)),
        Column("step_id", String(16)),
        # INSERT ... RETURNING needs SELECT on the returned columns, which
        # the INSERT-only audit role deliberately lacks.
        implicit_returning=False,
    )


def outcome_code(exc: BaseException) -> str:
    """The stable error code the client saw."""
    if isinstance(exc, AppError):
        return exc.code
    if isinstance(exc, DBAPIError):
        return translate_db_error(exc).code
    if isinstance(exc, RedisError):
        return "dependency_unavailable"
    return getattr(exc, "code", None) or "internal_error"


class AuditLog:
    def __init__(self, engine: Engine, schema: str | None) -> None:
        self.engine = engine
        self.table = audit_table(schema)

    def write(self, entry: dict[str, Any]) -> bool:
        try:
            with self.engine.begin() as conn:
                conn.execute(self.table.insert(), entry)
        except SQLAlchemyError:
            logger.error("Audit log write failed", exc_info=True)
            metrics.audit_failures.add(1)
            return False
        return True

    def close(self) -> None:
        self.engine.dispose()


def build_audit_log(cfg: Settings) -> AuditLog | None:
    if not cfg.audit_database_url:
        return None
    url = cfg.audit_database_url
    postgres = make_url(url).get_backend_name() == "postgresql"
    engine = create_engine(
        url,
        pool_pre_ping=True,
        # Not in the log of a failed write either.
        hide_parameters=True,
        # One short INSERT per request.
        **({"pool_size": 2, "max_overflow": 4} if postgres else {}),
        connect_args={"connect_timeout": cfg.db_connect_timeout_seconds}
        if postgres
        else {},
    )
    return AuditLog(engine, cfg.audit_schema if postgres else None)


@contextmanager
def audited(
    audit: AuditLog | None,
    cfg: Settings,
    *,
    client_id: str,
    endpoint: str,
    question: str | None = None,
    record: RunRecord | None = None,
) -> Iterator[RunRecord]:
    """
    Yields the RunRecord the pipeline fills in, and writes the audit row
    when the block ends, however it ends. Pass ``record`` to keep reading
    it after a failure (the agent runner charges a failed step's tokens).
    """
    record = record if record is not None else RunRecord()
    run_id, step_id = get_run_context()
    started = time.perf_counter()
    outcome = "ok"
    try:
        yield record
    except BaseException as exc:
        outcome = outcome_code(exc)
        raise
    finally:
        if audit is not None:
            audit.write(
                {
                    "created_at": datetime.now(UTC),
                    "request_id": get_request_id(),
                    "client_id": client_id,
                    "endpoint": endpoint,
                    "source": record.source,
                    "outcome": outcome,
                    "question_sha256": hashlib.sha256(question.encode()).hexdigest()[
                        :16
                    ]
                    if question
                    else None,
                    "question_length": len(question) if question else None,
                    # Same policy as the application log (OPS-2).
                    "question": question if question and cfg.log_questions else None,
                    "sql": record.sql,
                    "attempts": record.attempts,
                    "row_count": record.row_count,
                    "truncated": record.truncated,
                    "latency_ms": round((time.perf_counter() - started) * 1000),
                    "input_tokens": record.usage.input_tokens,
                    "output_tokens": record.usage.output_tokens,
                    "sql_model": cfg.llm_sql_model,
                    "run_id": run_id,
                    "step_id": step_id,
                }
            )
