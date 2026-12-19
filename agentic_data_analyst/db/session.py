"""
Database session management.

Builds the SQLAlchemy engine and session factory (in the app's lifespan,
not at import; audit ARCH-2), and the guards that keep query execution
read-only at the database layer (audit SEC-2).

The SQL guard (`services/sql_validator.py`) is the first line of defence;
everything here is the second, and must hold even if the guard is
bypassed:

- every Postgres connection starts with ``default_transaction_read_only``
  and server-side statement/idle timeouts,
- ``services/query_executor.py`` additionally opens each query in an
  explicit ``READ ONLY`` transaction and always rolls back,
- ``assert_database_role_is_safe`` refuses to boot outside development
  when the configured role could write or escalate.
"""

import logging
from typing import Any

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from agentic_data_analyst.core.config import Settings

logger = logging.getLogger(__name__)

DEVELOPMENT_ENV = "development"
DEFAULT_CONNECT_TIMEOUT_SECONDS = 5


def is_postgres_url(database_url: str) -> bool:
    return make_url(database_url).get_backend_name() == "postgresql"


def build_engine_kwargs(
    database_url: str,
    statement_timeout_ms: int,
    idle_in_transaction_timeout_ms: int,
    search_path: str = "public",
    *,
    connect_timeout_seconds: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    pool_size: int | None = None,
    max_overflow: int | None = None,
) -> dict[str, Any]:
    """
    Engine options. On Postgres, every connection is read-only by default
    and carries server-side timeouts, so a runaway or malicious query is
    stopped by the database rather than by the application.

    Note: libpq ``options`` are not honoured through PgBouncer in
    transaction-pooling mode; set the same values on the role instead
    (see ``example/readonly_role.sql``).
    """
    kwargs: dict[str, Any] = {"pool_pre_ping": True}
    if is_postgres_url(database_url):
        if pool_size is not None:
            kwargs["pool_size"] = pool_size
        if max_overflow is not None:
            kwargs["max_overflow"] = max_overflow
        kwargs["connect_args"] = {
            # Fail fast on an unreachable host instead of hanging requests
            # and readiness probes on the OS TCP timeout (audit OPS-3).
            "connect_timeout": connect_timeout_seconds,
            "options": (
                "-c default_transaction_read_only=on "
                f"-c statement_timeout={statement_timeout_ms} "
                f"-c idle_in_transaction_session_timeout="
                f"{idle_in_transaction_timeout_ms} "
                # Unqualified names resolve in the queryable schema (SEC-7).
                # Validated as a plain identifier in Settings.
                f"-c search_path={search_path}"
            ),
        }
    return kwargs


def build_engine(cfg: Settings) -> Engine:
    """The query engine. Creating it doesn't connect; the pool connects lazily."""
    return create_engine(
        cfg.database_url,
        **build_engine_kwargs(
            cfg.database_url,
            cfg.db_statement_timeout_ms,
            cfg.db_idle_in_transaction_timeout_ms,
            cfg.queryable_schema,
            connect_timeout_seconds=cfg.db_connect_timeout_seconds,
            pool_size=cfg.db_pool_size,
            max_overflow=cfg.db_max_overflow,
        ),
    )


def build_session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(autocommit=False, autoflush=False, bind=db_engine)


ROLE_PRIVILEGE_QUERY = text(
    "SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls "
    "FROM pg_roles WHERE rolname = current_user"
)


class UnsafeDatabaseRoleError(RuntimeError):
    """The configured database role can write, escalate, or bypass RLS."""


def assert_database_role_is_safe(db_engine: Engine, env: str) -> None:
    """
    Refuse to run against a privileged database role outside development.

    A superuser (or a role that can create roles/databases or bypass RLS)
    turns any SQL-guard bypass into full database — and, via
    ``COPY ... TO PROGRAM``, host — compromise. In development this only
    warns so local setups keep working.

    Raises:
        UnsafeDatabaseRoleError: privileged role and ``env`` is not
            development, or the privileges could not be verified.
    """
    if db_engine.dialect.name != "postgresql":
        return

    enforce = env != DEVELOPMENT_ENV
    try:
        with db_engine.connect() as conn:
            row = conn.execute(ROLE_PRIVILEGE_QUERY).one()
    except Exception as exc:
        if enforce:
            raise UnsafeDatabaseRoleError(
                "Could not verify database role privileges"
            ) from exc
        logger.warning("Could not verify database role privileges: %s", exc)
        return

    granted = [
        name
        for name, value in zip(
            ("SUPERUSER", "CREATEROLE", "CREATEDB", "BYPASSRLS"), row, strict=True
        )
        if value
    ]
    if not granted:
        return

    message = (
        "Database role has privileges the query service must not hold: "
        f"{', '.join(granted)}. Connect as a read-only role "
        "(see example/readonly_role.sql)."
    )
    if enforce:
        raise UnsafeDatabaseRoleError(message)
    logger.warning("%s Allowed only because ENV=%s.", message, env)
