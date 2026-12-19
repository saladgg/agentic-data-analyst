"""
Agent schema migrations (decision D-3).

Run as the database **owner**, not the agent role (which can't create
tables)::

    python -m agentic_data_analyst.agent.migrate upgrade
    python -m agentic_data_analyst.agent.migrate current
    python -m agentic_data_analyst.agent.migrate downgrade base

The connection comes from ``--database-url`` or ``AGENT_MIGRATION_DATABASE_URL``,
the schema from ``--schema`` or ``AGENT_SCHEMA`` (default ``agent``; ignored
on SQLite, which has no schemas). Run ``example/agent_role.sql`` first: it
creates the schema and the default privileges that give the agent role
access to the tables created here.
"""

import argparse
import os
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, Engine, create_engine
from sqlalchemy.engine import make_url

SCRIPT_LOCATION = Path(__file__).resolve().parent / "migrations"
DEFAULT_SCHEMA = "agent"


def schema_for(url: str, schema: str) -> str | None:
    """SQLite has no schemas: the tables go in the main database."""
    return schema if make_url(url).get_backend_name() == "postgresql" else None


def alembic_config(connection: Connection, schema: str | None) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    cfg.attributes["connection"] = connection
    cfg.attributes["schema"] = schema
    return cfg


def upgrade(engine: Engine, schema: str | None, revision: str = "head") -> None:
    with engine.begin() as conn:
        command.upgrade(alembic_config(conn, schema), revision)


def downgrade(engine: Engine, schema: str | None, revision: str) -> None:
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn, schema), revision)


def current(engine: Engine, schema: str | None) -> str | None:
    with engine.connect() as conn:
        context = MigrationContext.configure(
            conn, opts={"version_table_schema": schema}
        )
        return context.get_current_revision()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m agentic_data_analyst.agent.migrate"
    )
    parser.add_argument("action", choices=["upgrade", "downgrade", "current"])
    parser.add_argument("revision", nargs="?", default=None)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("AGENT_MIGRATION_DATABASE_URL"),
        help="Owner connection (default: AGENT_MIGRATION_DATABASE_URL).",
    )
    parser.add_argument(
        "--schema", default=os.environ.get("AGENT_SCHEMA", DEFAULT_SCHEMA)
    )
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or AGENT_MIGRATION_DATABASE_URL is required")
    if args.action == "downgrade" and not args.revision:
        parser.error("downgrade needs a revision (e.g. base)")

    engine = create_engine(args.database_url)
    schema = schema_for(args.database_url, args.schema)
    try:
        if args.action == "upgrade":
            upgrade(engine, schema, args.revision or "head")
        elif args.action == "downgrade":
            downgrade(engine, schema, args.revision)
        print(f"agent schema at revision: {current(engine, schema)}")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
