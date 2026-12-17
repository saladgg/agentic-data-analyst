"""Clarifications, approvals and waiting runs (agent Phase 5).

Revision ID: 0005_oversight
Revises: 0004_reports
Create Date: 2026-12-17

A clarification or an approval is written when a run starts to wait, and
changed once: when it is answered or decided. After that a trigger refuses
UPDATE, whatever the role's grants, as it does for DELETE at any time: who
approved what can't be rewritten.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0005_oversight"
down_revision: str | None = "0004_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

Json = sa.JSON().with_variant(JSONB(), "postgresql")
JsonOrNull = sa.JSON(none_as_null=True).with_variant(
    JSONB(none_as_null=True), "postgresql"
)
Timestamp = sa.DateTime(timezone=True)
# Each table, and the column that is set once it is settled.
SETTLED = {"clarifications": "answered_at", "approvals": "decision"}
RUN_COLUMNS = ("plan_approval", "waiting_since", "wait_expires_at", "waited_seconds")


def _schema() -> str | None:
    return op.get_context().opts["version_table_schema"]


def upgrade() -> None:
    schema = _schema()
    prefix = f"{schema}." if schema else ""
    for column in (
        sa.Column(
            "plan_approval", sa.Boolean, nullable=False, server_default=sa.false()
        ),
        sa.Column("waiting_since", Timestamp),
        sa.Column("wait_expires_at", Timestamp),
        sa.Column("waited_seconds", sa.Integer, nullable=False, server_default="0"),
    ):
        op.add_column("runs", column, schema=schema)
    op.create_table(
        "clarifications",
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("questions", Json, nullable=False),
        sa.Column("asked_at", Timestamp, nullable=False),
        sa.Column("expires_at", Timestamp, nullable=False),
        sa.Column("answers", JsonOrNull),
        sa.Column("answered_at", Timestamp),
        sa.Column("answered_by", sa.String(64)),
        sa.PrimaryKeyConstraint("run_id", name="clarifications_pkey"),
        sa.ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="clarifications_run_id_fkey"
        ),
        schema=schema,
    )
    op.create_table(
        "approvals",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("plan_version", sa.Integer, nullable=False),
        sa.Column("plan", Json, nullable=False),
        sa.Column("estimated_tokens", sa.Integer, nullable=False),
        sa.Column("created_at", Timestamp, nullable=False),
        sa.Column("expires_at", Timestamp, nullable=False),
        sa.Column("decision", sa.String(16)),
        sa.Column("decided_by", sa.String(64)),
        sa.Column("decided_at", Timestamp),
        sa.Column("comment", sa.Text),
        sa.PrimaryKeyConstraint("id", name="approvals_pkey"),
        # One decision per plan: there is no asking again until it's a yes.
        sa.UniqueConstraint("run_id", "plan_version", name="approvals_run_plan_key"),
        sa.ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="approvals_run_id_fkey"
        ),
        schema=schema,
    )
    # Postgres: tests/integration/test_agent_postgres.py runs this branch.
    # refuse_change() comes from migration 0002.
    if op.get_bind().dialect.name == "postgresql":  # pragma: no cover
        for table, settled in SETTLED.items():
            for name, when in (
                (
                    "settled",
                    f"BEFORE UPDATE ON {schema}.{table} FOR EACH ROW "
                    f"WHEN (OLD.{settled} IS NOT NULL)",
                ),
                ("no_delete", f"BEFORE DELETE ON {schema}.{table} FOR EACH ROW"),
            ):
                op.execute(
                    f"CREATE TRIGGER {table}_{name} {when} "
                    f"EXECUTE FUNCTION {schema}.refuse_change()"
                )
        return
    for table, settled in SETTLED.items():
        op.execute(
            f"CREATE TRIGGER {table}_settled BEFORE UPDATE ON {table} "
            f"WHEN OLD.{settled} IS NOT NULL "
            f"BEGIN SELECT RAISE(ABORT, '{table}: already settled'); END"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} "
            f"BEGIN SELECT RAISE(ABORT, '{table} keeps its rows'); END"
        )


def downgrade() -> None:
    schema = _schema()
    op.drop_table("approvals", schema=schema)
    op.drop_table("clarifications", schema=schema)
    for column in RUN_COLUMNS:
        op.drop_column("runs", column, schema=schema)
