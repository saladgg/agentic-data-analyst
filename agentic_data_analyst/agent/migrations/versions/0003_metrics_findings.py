"""Metrics and findings, insert-only (agent Phase 3).

Revision ID: 0003_metrics_findings
Revises: 0002_plans_evidence
Create Date: 2026-12-16

Both get the trigger migration 0002 gave plans and evidence: a number, or
what was concluded from it, never changes after it is written.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0003_metrics_findings"
down_revision: str | None = "0002_plans_evidence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

Json = sa.JSON().with_variant(JSONB(), "postgresql")
Timestamp = sa.DateTime(timezone=True)
IMMUTABLE = ("metrics", "findings")


def _schema() -> str | None:
    return op.get_context().opts["version_table_schema"]


def upgrade() -> None:
    schema = _schema()
    prefix = f"{schema}." if schema else ""
    op.create_table(
        "metrics",
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("id", sa.String(24), nullable=False),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("step_id", sa.String(16), nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("op", sa.String(20), nullable=False),
        sa.Column("name", sa.String(20), nullable=False),
        sa.Column("value", sa.Text),
        sa.Column("undefined", sa.String(24)),
        sa.Column("unit", sa.String(16), nullable=False),
        sa.Column("measure", sa.Text, nullable=False),
        sa.Column("segment", sa.Text),
        sa.Column("period", sa.String(40)),
        sa.Column("comparison_period", sa.String(40)),
        sa.Column("denominator", Json),
        sa.Column("evidence_ids", Json, nullable=False),
        sa.Column("source_metric_id", sa.String(24)),
        sa.Column("params", Json, nullable=False),
        sa.Column("caveats", Json, nullable=False),
        sa.Column("created_at", Timestamp, nullable=False),
        sa.PrimaryKeyConstraint("run_id", "id", name="metrics_pkey"),
        sa.ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="metrics_run_id_fkey"
        ),
        schema=schema,
    )
    op.create_table(
        "findings",
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("id", sa.String(16), nullable=False),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("topic", sa.String(32), nullable=False),
        sa.Column("measure", sa.Text, nullable=False),
        sa.Column("segment", sa.Text),
        sa.Column("metric_ids", Json, nullable=False),
        sa.Column("evidence_ids", Json, nullable=False),
        sa.Column("validated", sa.Boolean, nullable=False),
        sa.Column("caveats", Json, nullable=False),
        sa.Column("created_at", Timestamp, nullable=False),
        sa.PrimaryKeyConstraint("run_id", "id", name="findings_pkey"),
        sa.ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="findings_run_id_fkey"
        ),
        schema=schema,
    )
    # Postgres: tests/integration/test_agent_postgres.py runs this branch.
    # refuse_change() comes from migration 0002.
    if op.get_bind().dialect.name == "postgresql":  # pragma: no cover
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
    # Dropping a table drops its triggers.
    schema = _schema()
    op.drop_table("findings", schema=schema)
    op.drop_table("metrics", schema=schema)
