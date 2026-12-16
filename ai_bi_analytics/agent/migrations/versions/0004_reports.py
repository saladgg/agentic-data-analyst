"""Reports, insert-only (agent Phase 4).

Revision ID: 0004_reports
Revises: 0003_metrics_findings
Create Date: 2026-12-16

A report is stored as JSON and rendered on demand (decision D-6). One per
run, profile and report version, so generating one twice is harmless.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0004_reports"
down_revision: str | None = "0003_metrics_findings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

Json = sa.JSON().with_variant(JSONB(), "postgresql")


def _schema() -> str | None:
    return op.get_context().opts["version_table_schema"]


def upgrade() -> None:
    schema = _schema()
    prefix = f"{schema}." if schema else ""
    op.create_table(
        "reports",
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("profile", sa.String(16), nullable=False),
        sa.Column("report_version", sa.Integer, nullable=False),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("report", Json, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint(
            "run_id", "profile", "report_version", name="reports_pkey"
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="reports_run_id_fkey"
        ),
        schema=schema,
    )
    # Postgres: tests/integration/test_agent_postgres.py runs this branch.
    # refuse_change() comes from migration 0002.
    if op.get_bind().dialect.name == "postgresql":  # pragma: no cover
        op.execute(
            f"CREATE TRIGGER reports_insert_only BEFORE UPDATE OR DELETE "
            f"ON {schema}.reports FOR EACH ROW "
            f"EXECUTE FUNCTION {schema}.refuse_change()"
        )
        return
    for action in ("UPDATE", "DELETE"):
        op.execute(
            f"CREATE TRIGGER reports_no_{action.lower()} BEFORE {action} "
            "ON reports BEGIN SELECT RAISE(ABORT, 'reports is insert-only'); END"
        )


def downgrade() -> None:
    op.drop_table("reports", schema=_schema())
