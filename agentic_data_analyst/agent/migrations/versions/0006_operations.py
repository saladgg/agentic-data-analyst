"""Deleting whole runs, and tokens per task (agent Phase 6).

Revision ID: 0006_operations
Revises: 0005_oversight
Create Date: 2026-12-17

Until now nothing could delete a run: the insert-only tables refuse DELETE,
whatever the role's grants. They still do while their run exists. Deleting
the run itself takes everything of it along (ON DELETE CASCADE), so a run
can be removed whole, but nothing can be removed from a run. Only finished
runs can be deleted, by a trigger.

The roles that may insert runs get DELETE on ``runs`` and on nothing else:
the cascade runs as the tables' owner.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0006_operations"
down_revision: str | None = "0005_oversight"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JsonOrNull = sa.JSON(none_as_null=True).with_variant(
    JSONB(none_as_null=True), "postgresql"
)
INSERT_ONLY = ("plans", "evidence", "metrics", "findings", "reports")
SETTLED = ("clarifications", "approvals")
CHILDREN = ("steps", "run_events", *INSERT_ONLY, *SETTLED)
UNFINISHED = "OLD.status NOT IN ('completed', 'failed', 'cancelled')"


# The schema name in the statements below is a validated identifier
# (AGENT_SCHEMA), not input.


def _schema() -> str | None:
    return op.get_context().opts["version_table_schema"]


# Postgres, which alone has a schema: tests/integration/test_agent_postgres.py
# runs these.
def _foreign_keys(schema: str, action: str) -> None:  # pragma: no cover
    for table in CHILDREN:
        name = f"{table}_run_id_fkey"
        op.execute(f"ALTER TABLE {schema}.{table} DROP CONSTRAINT {name}")
        op.execute(
            f"ALTER TABLE {schema}.{table} ADD CONSTRAINT {name} "
            f"FOREIGN KEY (run_id) REFERENCES {schema}.runs (id) {action}"
        )


def _refuse_change(schema: str, exception: str) -> None:  # pragma: no cover
    op.execute(
        f"CREATE OR REPLACE FUNCTION {schema}.refuse_change() RETURNS trigger "
        f"LANGUAGE plpgsql AS $$ BEGIN {exception} "
        "RAISE EXCEPTION '%.% is insert-only', TG_TABLE_SCHEMA, TG_TABLE_NAME; "
        "END $$"
    )


def _upgrade_postgres(schema: str) -> None:  # pragma: no cover
    _foreign_keys(schema, "ON DELETE CASCADE")
    # In the cascade, the run is already gone.
    _refuse_change(
        schema,
        "IF TG_OP = 'DELETE' AND NOT EXISTS "  # noqa: S608
        f"(SELECT 1 FROM {schema}.runs WHERE id = OLD.run_id) "
        "THEN RETURN OLD; END IF;",
    )
    op.execute(
        f"CREATE FUNCTION {schema}.refuse_unfinished() RETURNS trigger "
        "LANGUAGE plpgsql AS $$ BEGIN "
        "RAISE EXCEPTION 'run % is unfinished', OLD.id; END $$"
    )
    op.execute(
        f"CREATE TRIGGER runs_delete_finished BEFORE DELETE ON {schema}.runs "
        f"FOR EACH ROW WHEN ({UNFINISHED}) "
        f"EXECUTE FUNCTION {schema}.refuse_unfinished()"
    )
    _for_run_writers(schema, "GRANT DELETE ON {} TO %I")


def _for_run_writers(schema: str, statement: str) -> None:  # pragma: no cover
    """Runs a GRANT or REVOKE for each role, but the owner, that inserts runs."""
    command = statement.format(f"{schema}.runs")
    op.execute(
        "DO $$ DECLARE writer name; BEGIN FOR writer IN "  # noqa: S608
        "SELECT DISTINCT pg_get_userbyid(acl.grantee) FROM pg_class c, "
        "aclexplode(c.relacl) acl "
        f"WHERE c.oid = to_regclass('{schema}.runs') "
        "AND acl.privilege_type = 'INSERT' AND acl.grantee <> 0 "
        "AND acl.grantee <> c.relowner "
        f"LOOP EXECUTE format('{command}', writer); END LOOP; END $$"
    )


def _sqlite_delete_triggers(when: str) -> None:
    """SQLite has no cascade here: the store deletes the rest itself."""
    for tables, message in (
        (INSERT_ONLY, "is insert-only"),
        (SETTLED, "keeps its rows"),
    ):
        for table in tables:
            op.execute(f"DROP TRIGGER {table}_no_delete")
            op.execute(
                f"CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} {when} "
                f"BEGIN SELECT RAISE(ABORT, '{table} {message}'); END"
            )


def upgrade() -> None:
    schema = _schema()
    op.add_column("runs", sa.Column("task_usage", JsonOrNull), schema=schema)
    if schema:  # pragma: no cover
        _upgrade_postgres(schema)
        return
    _sqlite_delete_triggers("WHEN EXISTS (SELECT 1 FROM runs WHERE id = OLD.run_id)")
    op.execute(
        f"CREATE TRIGGER runs_delete_finished BEFORE DELETE ON runs WHEN {UNFINISHED} "
        "BEGIN SELECT RAISE(ABORT, 'the run is unfinished'); END"
    )


def downgrade() -> None:
    schema = _schema()
    if schema:  # pragma: no cover
        _for_run_writers(schema, "REVOKE DELETE ON {} FROM %I")
        op.execute(f"DROP TRIGGER runs_delete_finished ON {schema}.runs")
        op.execute(f"DROP FUNCTION {schema}.refuse_unfinished()")
        _refuse_change(schema, "")
        _foreign_keys(schema, "")
    else:
        op.execute("DROP TRIGGER runs_delete_finished")
        _sqlite_delete_triggers("")
    op.drop_column("runs", "task_usage", schema=schema)
