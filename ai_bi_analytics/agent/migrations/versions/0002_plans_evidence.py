"""Plan versions, evidence, and immutability for both (agent Phase 2).

Revision ID: 0002_plans_evidence
Revises: 0001_runs
Create Date: 2026-12-15

``plans`` and ``evidence`` are insert-only. The agent role's default
privileges (example/agent_role.sql) would let it UPDATE any table in the
schema, so a trigger refuses UPDATE and DELETE on these two whatever the
role's grants (the retention purge, RELY-4, will run as the owner).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0002_plans_evidence"
down_revision: str | None = "0001_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

Json = sa.JSON().with_variant(JSONB(), "postgresql")
Timestamp = sa.DateTime(timezone=True)
IMMUTABLE = ("plans", "evidence")


def _schema() -> str | None:
    return op.get_context().opts["version_table_schema"]


def upgrade() -> None:
    schema = _schema()
    prefix = f"{schema}." if schema else ""
    op.add_column(
        "runs",
        sa.Column("plan_version", sa.Integer, nullable=False, server_default="0"),
        schema=schema,
    )
    op.create_table(
        "plans",
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("plan", Json, nullable=False),
        sa.Column("reason", sa.Text),
        sa.Column("created_at", Timestamp, nullable=False),
        sa.PrimaryKeyConstraint("run_id", "version", name="plans_pkey"),
        sa.ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="plans_run_id_fkey"
        ),
        schema=schema,
    )
    op.create_table(
        "evidence",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("step_id", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("question", sa.Text, nullable=False),
        sa.Column("sql", sa.Text, nullable=False),
        sa.Column("assumptions", Json, nullable=False),
        sa.Column("columns", Json, nullable=False),
        sa.Column("roles", Json, nullable=False),
        sa.Column("rows", Json, nullable=False),
        sa.Column("row_count", sa.Integer, nullable=False),
        sa.Column("truncated", sa.Boolean, nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("executed_at", Timestamp, nullable=False),
        sa.Column("scope_fingerprint", sa.String(64), nullable=False),
        sa.Column("context_fingerprint", sa.String(64), nullable=False),
        sa.Column("sql_model", sa.String(128)),
        sa.Column("size_bytes", sa.Integer, nullable=False),
        sa.Column("created_at", Timestamp, nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="evidence_run_id_fkey"
        ),
        schema=schema,
    )
    op.create_index(
        "evidence_run_id_idx", "evidence", ["run_id", "created_at"], schema=schema
    )
    # Phase 1 runs had one, unversioned plan: it becomes version 1. The
    # schema name is a validated identifier (AGENT_SCHEMA), not input.
    runs, plans = f"{prefix}runs", f"{prefix}plans"
    op.execute(f"UPDATE {runs} SET plan_version = 1 WHERE plan IS NOT NULL")  # noqa: S608
    op.execute(
        f"INSERT INTO {plans} (run_id, version, client_id, plan, created_at) "  # noqa: S608
        f"SELECT id, 1, client_id, plan, created_at FROM {runs} WHERE plan IS NOT NULL"
    )
    _create_immutability(schema)


def _create_immutability(schema: str | None) -> None:
    # Postgres: tests/integration/test_agent_postgres.py runs this branch.
    if op.get_bind().dialect.name == "postgresql":  # pragma: no cover
        op.execute(
            f"CREATE FUNCTION {schema}.refuse_change() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ BEGIN "
            "RAISE EXCEPTION '%.% is insert-only', TG_TABLE_SCHEMA, TG_TABLE_NAME; "
            "END $$"
        )
        for table in IMMUTABLE:
            op.execute(
                f"CREATE TRIGGER {table}_insert_only BEFORE UPDATE OR DELETE "
                f"ON {schema}.{table} FOR EACH ROW "
                f"EXECUTE FUNCTION {schema}.refuse_change()"
            )
        return
    for table in IMMUTABLE:
        for action in ("UPDATE", "DELETE"):
            op.execute(
                f"CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} "
                f"ON {table} BEGIN SELECT RAISE(ABORT, '{table} is insert-only'); END"
            )


def downgrade() -> None:
    schema = _schema()
    if op.get_bind().dialect.name == "postgresql":  # pragma: no cover
        for table in IMMUTABLE:
            op.execute(f"DROP TRIGGER {table}_insert_only ON {schema}.{table}")
        op.execute(f"DROP FUNCTION {schema}.refuse_change()")
    else:
        for table in IMMUTABLE:
            for action in ("update", "delete"):
                op.execute(f"DROP TRIGGER {table}_no_{action}")
    op.drop_table("evidence", schema=schema)
    op.drop_table("plans", schema=schema)
    op.drop_column("runs", "plan_version", schema=schema)
