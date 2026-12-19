"""Runs, steps and the run event log (agent backlog RUN-2).

Revision ID: 0001_runs
Revises:
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0001_runs"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

Json = sa.JSON().with_variant(JSONB(), "postgresql")
Timestamp = sa.DateTime(timezone=True)


def _schema() -> str | None:
    return op.get_context().opts["version_table_schema"]


def upgrade() -> None:
    schema = _schema()
    prefix = f"{schema}." if schema else ""
    op.create_table(
        "runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("objective", sa.Text, nullable=False),
        sa.Column("as_of", sa.Date, nullable=False),
        sa.Column("idempotency_key", sa.String(128)),
        sa.Column("request_hash", sa.String(64)),
        sa.Column("created_at", Timestamp, nullable=False),
        sa.Column("updated_at", Timestamp, nullable=False),
        sa.Column("started_at", Timestamp),
        sa.Column("finished_at", Timestamp),
        sa.Column("cancel_requested_at", Timestamp),
        sa.Column("error_code", sa.String(40)),
        sa.Column("error_message", sa.Text),
        sa.Column("plan", Json),
        sa.Column("input_tokens", sa.Integer, nullable=False),
        sa.Column("output_tokens", sa.Integer, nullable=False),
        sa.Column("ask_data_calls", sa.Integer, nullable=False),
        sa.Column("steps_completed", sa.Integer, nullable=False),
        sa.Column("lease_owner", sa.String(128)),
        sa.Column("lease_expires_at", Timestamp),
        sa.Column("lease_expiries", sa.Integer, nullable=False),
        sa.Column("trace_context", Json),
        sa.UniqueConstraint(
            "client_id", "idempotency_key", name="runs_client_idempotency_key"
        ),
        schema=schema,
    )
    op.create_index(
        "runs_client_created_idx", "runs", ["client_id", "created_at"], schema=schema
    )
    op.create_index(
        "runs_status_lease_idx", "runs", ["status", "lease_expires_at"], schema=schema
    )
    op.create_table(
        "steps",
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("step_id", sa.String(16), nullable=False),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("tool", sa.String(32), nullable=False),
        sa.Column("input", Json, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("started_at", Timestamp, nullable=False),
        sa.Column("finished_at", Timestamp),
        sa.Column("output", Json),
        sa.Column("error_code", sa.String(40)),
        sa.Column("error_message", sa.Text),
        sa.Column("input_tokens", sa.Integer, nullable=False),
        sa.Column("output_tokens", sa.Integer, nullable=False),
        sa.PrimaryKeyConstraint("run_id", "step_id", name="steps_pkey"),
        sa.ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="steps_run_id_fkey"
        ),
        schema=schema,
    )
    op.create_table(
        "run_events",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer, "sqlite"),
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("at", Timestamp, nullable=False),
        sa.Column("type", sa.String(40), nullable=False),
        sa.Column("payload", Json, nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="run_events_run_id_fkey"
        ),
        schema=schema,
    )
    op.create_index(
        "run_events_run_id_idx", "run_events", ["run_id", "id"], schema=schema
    )


def downgrade() -> None:
    schema = _schema()
    op.drop_table("run_events", schema=schema)
    op.drop_table("steps", schema=schema)
    op.drop_table("runs", schema=schema)
