"""
Alembic environment for the agent schema.

Always driven by ``agentic_data_analyst.agent.migrate``, which passes an open
connection and the schema (None on SQLite) in ``config.attributes``.
There is no offline (SQL script) mode.
"""

from alembic import context
from sqlalchemy import text

connection = context.config.attributes["connection"]
schema = context.config.attributes["schema"]

if schema:  # pragma: no cover - Postgres only; tests/integration runs it
    # Normally created by example/agent_role.sql; harmless if it was.
    connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))

context.configure(
    connection=connection,
    version_table_schema=schema,
    # The version table and the run tables live in the agent schema only.
    include_schemas=False,
)
with context.begin_transaction():
    context.run_migrations()
