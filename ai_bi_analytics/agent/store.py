"""
Run state (agent backlog RUN-2, RUN-3; decisions D-3, D-4, D-9).

Runs, their steps and their event history live in the ``agent`` schema,
reached through a role that can't read business data or the audit log
(``example/agent_role.sql``). The tables are created by the Alembic
migrations in ``agent/migrations`` (``python -m ai_bi_analytics.agent.migrate``);
``agent_tables`` must match them, and a test checks that it does.

Two kinds of access:

- **Client reads** (the API) always take the client id and filter by it.
  Another client's run is "not found", never "forbidden" (invariant I-3).
- **Runner writes** need the lease. A worker claims a run by setting
  ``lease_owner`` and ``lease_expires_at``, renews it by heartbeat, and
  every state change is conditional on still holding it, so a worker
  that stalled and lost its lease can't change a run another worker
  resumed.

Everything here is SQLAlchemy Core and runs on SQLite (the unit tests)
as well as Postgres. On Postgres, claiming uses ``FOR UPDATE SKIP LOCKED``;
SQLite ignores that clause, and the conditional UPDATE that follows is
what makes a claim exclusive on both.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Column,
    Connection,
    Date,
    DateTime,
    Engine,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    and_,
    case,
    func,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError

from ai_bi_analytics.agent.models import (
    ACTIVE,
    ASK_DATA,
    TERMINAL,
    Plan,
    PlanStep,
    Run,
    RunEvent,
    RunStatus,
    RunUsage,
    Step,
    StepStatus,
    check_transition,
)
from ai_bi_analytics.core.errors import (
    IdempotencyConflictError,
    RunNotCancellableError,
    RunNotFoundError,
    TooManyActiveRunsError,
)

Json = JSON().with_variant(JSONB(), "postgresql")
EventId = BigInteger().with_variant(Integer, "sqlite")


@dataclass(frozen=True)
class AgentTables:
    metadata: MetaData
    runs: Table
    steps: Table
    events: Table


def agent_tables(schema: str | None) -> AgentTables:
    """The agent schema. Must match the migrations (tests check it)."""
    metadata = MetaData(schema=schema)
    prefix = f"{schema}." if schema else ""
    runs = Table(
        "runs",
        metadata,
        Column("id", String(36), primary_key=True),
        Column("client_id", String(64), nullable=False),
        Column("status", String(20), nullable=False),
        Column("objective", Text, nullable=False),
        Column("as_of", Date, nullable=False),
        Column("idempotency_key", String(128)),
        Column("request_hash", String(64)),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("updated_at", DateTime(timezone=True), nullable=False),
        Column("started_at", DateTime(timezone=True)),
        Column("finished_at", DateTime(timezone=True)),
        Column("cancel_requested_at", DateTime(timezone=True)),
        Column("error_code", String(40)),
        Column("error_message", Text),
        Column("plan", Json),
        Column("input_tokens", Integer, nullable=False),
        Column("output_tokens", Integer, nullable=False),
        Column("ask_data_calls", Integer, nullable=False),
        Column("steps_completed", Integer, nullable=False),
        Column("lease_owner", String(128)),
        Column("lease_expires_at", DateTime(timezone=True)),
        Column("lease_expiries", Integer, nullable=False),
        Column("trace_context", Json),
        UniqueConstraint(
            "client_id", "idempotency_key", name="runs_client_idempotency_key"
        ),
        Index("runs_client_created_idx", "client_id", "created_at"),
        Index("runs_status_lease_idx", "status", "lease_expires_at"),
    )
    steps = Table(
        "steps",
        metadata,
        Column("run_id", String(36), nullable=False),
        Column("step_id", String(16), nullable=False),
        Column("client_id", String(64), nullable=False),
        Column("position", Integer, nullable=False),
        Column("tool", String(32), nullable=False),
        Column("input", Json, nullable=False),
        Column("status", String(20), nullable=False),
        Column("started_at", DateTime(timezone=True), nullable=False),
        Column("finished_at", DateTime(timezone=True)),
        Column("output", Json),
        Column("error_code", String(40)),
        Column("error_message", Text),
        Column("input_tokens", Integer, nullable=False),
        Column("output_tokens", Integer, nullable=False),
        PrimaryKeyConstraint("run_id", "step_id", name="steps_pkey"),
        ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="steps_run_id_fkey"
        ),
    )
    events = Table(
        "run_events",
        metadata,
        # Global and increasing: the polling cursor (GET .../events?after=).
        Column("id", EventId, primary_key=True, autoincrement=True),
        Column("run_id", String(36), nullable=False),
        Column("client_id", String(64), nullable=False),
        Column("at", DateTime(timezone=True), nullable=False),
        Column("type", String(40), nullable=False),
        Column("payload", Json, nullable=False),
        ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="run_events_run_id_fkey"
        ),
        Index("run_events_run_id_idx", "run_id", "id"),
    )
    return AgentTables(metadata, runs, steps, events)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def aware(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; everything here is UTC."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


class StaleRunError(RuntimeError):
    """The run changed under this worker: it lost the lease, or the status moved."""


@dataclass(frozen=True)
class NewRun:
    client_id: str
    objective: str
    as_of: date
    idempotency_key: str | None = None
    request_hash: str | None = None
    trace_context: dict[str, str] | None = None


class RunStore:
    def __init__(
        self,
        engine: Engine,
        schema: str | None,
        *,
        lease_seconds: int = 60,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.engine = engine
        self.tables = agent_tables(schema)
        self.lease = timedelta(seconds=lease_seconds)
        self.clock = clock

    # ------------------------------------------------------------------
    # Client side (the API): always scoped to the client
    # ------------------------------------------------------------------

    def create_run(self, new: NewRun, *, max_active: int) -> tuple[Run, bool]:
        """
        Stores a queued run. With an idempotency key, a repeat of the same
        request returns the original run (``created`` is False).

        Raises:
            IdempotencyConflictError: the key was used for another request.
            TooManyActiveRunsError: the client has ``max_active`` unfinished runs.
        """
        try:
            with self.engine.begin() as conn:
                existing = self._by_idempotency_key(conn, new)
                if existing is not None:
                    return existing, False
                return self._insert_run(conn, new, max_active), True
        except IntegrityError:
            # A concurrent request with the same key won the insert.
            with self.engine.connect() as conn:
                existing = self._by_idempotency_key(conn, new)
            if existing is None:
                raise
            return existing, False

    def _by_idempotency_key(self, conn: Connection, new: NewRun) -> Run | None:
        if new.idempotency_key is None:
            return None
        runs = self.tables.runs
        row = (
            conn.execute(
                select(runs).where(
                    runs.c.client_id == new.client_id,
                    runs.c.idempotency_key == new.idempotency_key,
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        if row["request_hash"] != new.request_hash:
            raise IdempotencyConflictError()
        return _run(row)

    def _insert_run(self, conn: Connection, new: NewRun, max_active: int) -> Run:
        runs = self.tables.runs
        active = conn.execute(
            select(func.count())
            .select_from(runs)
            .where(
                runs.c.client_id == new.client_id,
                runs.c.status.in_([s.value for s in ACTIVE]),
            )
        ).scalar_one()
        if active >= max_active:
            raise TooManyActiveRunsError()
        now = self.clock()
        run_id = str(uuid.uuid4())
        conn.execute(
            insert(runs).values(
                id=run_id,
                client_id=new.client_id,
                status=RunStatus.QUEUED.value,
                objective=new.objective,
                as_of=new.as_of,
                idempotency_key=new.idempotency_key,
                request_hash=new.request_hash,
                created_at=now,
                updated_at=now,
                input_tokens=0,
                output_tokens=0,
                ask_data_calls=0,
                steps_completed=0,
                lease_expiries=0,
                trace_context=new.trace_context or {},
            )
        )
        self._event(conn, run_id, new.client_id, "status", {"to": "queued"}, now)
        return self._load(conn, run_id, new.client_id)

    def get_run(self, client_id: str, run_id: str) -> Run:
        """Raises RunNotFoundError for unknown and other clients' runs."""
        with self.engine.connect() as conn:
            return self._load(conn, run_id, client_id)

    def list_runs(
        self, client_id: str, *, status: RunStatus | None = None, limit: int = 20
    ) -> list[Run]:
        runs = self.tables.runs
        query = select(runs).where(runs.c.client_id == client_id)
        if status is not None:
            query = query.where(runs.c.status == status.value)
        query = query.order_by(runs.c.created_at.desc(), runs.c.id).limit(limit)
        with self.engine.connect() as conn:
            return [_run(row) for row in conn.execute(query).mappings()]

    def list_steps(self, client_id: str, run_id: str) -> list[Step]:
        steps = self.tables.steps
        with self.engine.connect() as conn:
            self._load(conn, run_id, client_id)
            rows = conn.execute(
                select(steps)
                .where(steps.c.run_id == run_id, steps.c.client_id == client_id)
                .order_by(steps.c.position)
            ).mappings()
            return [_step(row) for row in rows]

    def list_events(
        self, client_id: str, run_id: str, *, after: int = 0, limit: int = 100
    ) -> list[RunEvent]:
        events = self.tables.events
        with self.engine.connect() as conn:
            self._load(conn, run_id, client_id)
            rows = conn.execute(
                select(events)
                .where(
                    events.c.run_id == run_id,
                    events.c.client_id == client_id,
                    events.c.id > after,
                )
                .order_by(events.c.id)
                .limit(limit)
            ).mappings()
            return [_event(row) for row in rows]

    def request_cancel(self, client_id: str, run_id: str) -> Run:
        """
        A queued run that no worker holds is cancelled at once. Otherwise the
        request is recorded, and the runner stops before its next step or
        LLM call.

        Raises:
            RunNotFoundError, RunNotCancellableError (already finished).
        """
        runs = self.tables.runs
        now = self.clock()
        with self.engine.begin() as conn:
            run = self._load(conn, run_id, client_id)
            if run.is_terminal:
                raise RunNotCancellableError()
            cancelled_now = conn.execute(
                update(runs)
                .where(
                    runs.c.id == run_id,
                    runs.c.status == RunStatus.QUEUED.value,
                    runs.c.lease_owner.is_(None),
                )
                .values(
                    status=RunStatus.CANCELLED.value,
                    cancel_requested_at=now,
                    finished_at=now,
                    updated_at=now,
                )
            ).rowcount
            if cancelled_now:
                self._event(
                    conn,
                    run_id,
                    client_id,
                    "status",
                    {"from": "queued", "to": "cancelled"},
                    now,
                )
            elif run.cancel_requested_at is None:
                conn.execute(
                    update(runs)
                    .where(runs.c.id == run_id)
                    .values(cancel_requested_at=now, updated_at=now)
                )
                self._event(conn, run_id, client_id, "cancel_requested", {}, now)
            return self._load(conn, run_id, client_id)

    # ------------------------------------------------------------------
    # Runner side: claimed runs, writes conditional on the lease
    # ------------------------------------------------------------------

    def claim(self, owner: str, *, run_id: str | None = None) -> Run | None:
        """
        Leases the oldest unfinished run nobody holds (or whose lease
        expired), or ``run_id`` only. Taking over an expired lease counts
        towards ``lease_expiries``.
        """
        runs = self.tables.runs
        now = self.clock()
        claimable = and_(
            runs.c.status.in_([s.value for s in ACTIVE]),
            or_(runs.c.lease_owner.is_(None), runs.c.lease_expires_at < now),
        )
        candidate = (
            select(runs.c.id)
            .where(claimable)
            .order_by(runs.c.created_at, runs.c.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if run_id is not None:
            candidate = candidate.where(runs.c.id == run_id)
        with self.engine.begin() as conn:
            found = conn.execute(candidate).scalar_one_or_none()
            if found is None:
                return None
            claimed = conn.execute(
                update(runs)
                .where(runs.c.id == found, claimable)
                .values(
                    lease_owner=owner,
                    lease_expires_at=now + self.lease,
                    lease_expiries=runs.c.lease_expiries
                    + case((runs.c.lease_owner.is_not(None), 1), else_=0),
                    updated_at=now,
                )
            ).rowcount
            # Lost a race for the row; on Postgres, SKIP LOCKED prevents it.
            if not claimed:  # pragma: no cover
                return None
            row = conn.execute(select(runs).where(runs.c.id == found)).mappings().one()
            return _run(row)

    def heartbeat(self, run: Run, owner: str) -> bool:
        """Extends the lease. False: the lease is gone (expired and taken)."""
        runs = self.tables.runs
        now = self.clock()
        with self.engine.begin() as conn:
            return bool(
                conn.execute(
                    update(runs)
                    .where(runs.c.id == run.id, runs.c.lease_owner == owner)
                    .values(lease_expires_at=now + self.lease)
                ).rowcount
            )

    def release(self, run: Run, owner: str) -> None:
        """Gives an unfinished run back (graceful worker stop)."""
        runs = self.tables.runs
        with self.engine.begin() as conn:
            conn.execute(
                update(runs)
                .where(runs.c.id == run.id, runs.c.lease_owner == owner)
                .values(lease_owner=None, lease_expires_at=None)
            )

    def reload(self, run: Run) -> Run:
        with self.engine.connect() as conn:
            return self._load(conn, run.id, run.client_id)

    def transition(
        self,
        run: Run,
        target: RunStatus,
        owner: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> Run:
        """
        Moves the run to ``target`` and records the event, atomically.

        Raises:
            IllegalTransitionError: the table doesn't allow it (a bug).
            StaleRunError: the status changed or the lease was lost.
        """
        check_transition(run.status, target)
        runs = self.tables.runs
        now = self.clock()
        values: dict[str, Any] = {"status": target.value, "updated_at": now}
        if run.status is RunStatus.QUEUED:
            values["started_at"] = now
        if target in TERMINAL:
            values.update(
                finished_at=now,
                error_code=error_code,
                error_message=error_message,
                lease_owner=None,
                lease_expires_at=None,
            )
        payload: dict[str, Any] = {"from": run.status.value, "to": target.value}
        if error_code is not None:
            payload["error_code"] = error_code
        with self.engine.begin() as conn:
            changed = conn.execute(
                update(runs)
                .where(
                    runs.c.id == run.id,
                    runs.c.status == run.status.value,
                    runs.c.lease_owner == owner,
                )
                .values(**values)
            ).rowcount
            if not changed:
                raise StaleRunError(f"run {run.id} changed under {owner}")
            self._event(conn, run.id, run.client_id, "status", payload, now)
            return self._load(conn, run.id, run.client_id)

    def save_plan(self, run: Run, plan: Plan, owner: str) -> Run:
        now = self.clock()
        with self.engine.begin() as conn:
            self._update_held(conn, run, owner, plan=plan.to_json(), updated_at=now)
            self._event(
                conn,
                run.id,
                run.client_id,
                "plan",
                {"steps": [{"id": s.id, "tool": s.tool} for s in plan.steps]},
                now,
            )
            return self._load(conn, run.id, run.client_id)

    def start_step(self, run: Run, step: PlanStep, position: int, owner: str) -> None:
        """Records a step as running (again, if a crashed attempt left it so)."""
        steps = self.tables.steps
        now = self.clock()
        with self.engine.begin() as conn:
            self._update_held(conn, run, owner, updated_at=now)
            # A retry resets the row in place: the agent role has no DELETE.
            fresh = {
                "position": position,
                "tool": step.tool,
                "input": step.input,
                "status": StepStatus.RUNNING.value,
                "started_at": now,
                "finished_at": None,
                "output": None,
                "error_code": None,
                "error_message": None,
                "input_tokens": 0,
                "output_tokens": 0,
            }
            reset = conn.execute(
                update(steps)
                .where(steps.c.run_id == run.id, steps.c.step_id == step.id)
                .values(**fresh)
            ).rowcount
            if not reset:
                conn.execute(
                    insert(steps).values(
                        run_id=run.id, step_id=step.id, client_id=run.client_id, **fresh
                    )
                )
            self._event(
                conn,
                run.id,
                run.client_id,
                "step_started",
                {"step_id": step.id, "tool": step.tool},
                now,
            )

    def finish_step(
        self,
        run: Run,
        step: PlanStep,
        owner: str,
        *,
        status: StepStatus,
        input_tokens: int,
        output_tokens: int,
        output: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> Run:
        """Stores the step's outcome and adds its spend to the run's usage."""
        runs, steps = self.tables.runs, self.tables.steps
        now = self.clock()
        completed = status is StepStatus.COMPLETED
        with self.engine.begin() as conn:
            self._update_held(
                conn,
                run,
                owner,
                input_tokens=runs.c.input_tokens + input_tokens,
                output_tokens=runs.c.output_tokens + output_tokens,
                ask_data_calls=runs.c.ask_data_calls + int(step.tool == ASK_DATA),
                steps_completed=runs.c.steps_completed + int(completed),
                updated_at=now,
            )
            conn.execute(
                update(steps)
                .where(steps.c.run_id == run.id, steps.c.step_id == step.id)
                .values(
                    status=status.value,
                    finished_at=now,
                    output=output,
                    error_code=error_code,
                    error_message=error_message,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
            )
            payload: dict[str, Any] = {
                "step_id": step.id,
                "status": status.value,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            }
            if error_code is not None:
                payload["error_code"] = error_code
            self._event(conn, run.id, run.client_id, "step_finished", payload, now)
            return self._load(conn, run.id, run.client_id)

    def completed_step_ids(self, run: Run) -> set[str]:
        steps = self.tables.steps
        with self.engine.connect() as conn:
            return set(
                conn.execute(
                    select(steps.c.step_id).where(
                        steps.c.run_id == run.id,
                        steps.c.status == StepStatus.COMPLETED.value,
                    )
                ).scalars()
            )

    # ------------------------------------------------------------------

    def _update_held(
        self, conn: Connection, run: Run, owner: str, **values: Any
    ) -> None:
        runs = self.tables.runs
        changed = conn.execute(
            update(runs)
            .where(runs.c.id == run.id, runs.c.lease_owner == owner)
            .values(**values)
        ).rowcount
        if not changed:
            raise StaleRunError(f"run {run.id} is no longer held by {owner}")

    def _load(self, conn: Connection, run_id: str, client_id: str) -> Run:
        runs = self.tables.runs
        row = (
            conn.execute(
                select(runs).where(runs.c.id == run_id, runs.c.client_id == client_id)
            )
            .mappings()
            .first()
        )
        if row is None:
            raise RunNotFoundError()
        return _run(row)

    def _event(
        self,
        conn: Connection,
        run_id: str,
        client_id: str,
        type_: str,
        payload: dict[str, Any],
        at: datetime,
    ) -> None:
        conn.execute(
            insert(self.tables.events).values(
                run_id=run_id, client_id=client_id, at=at, type=type_, payload=payload
            )
        )


def _run(row: RowMapping) -> Run:
    return Run(
        id=row["id"],
        client_id=row["client_id"],
        status=RunStatus(row["status"]),
        objective=row["objective"],
        as_of=row["as_of"],
        created_at=aware(row["created_at"]),  # type: ignore[arg-type]
        updated_at=aware(row["updated_at"]),  # type: ignore[arg-type]
        started_at=aware(row["started_at"]),
        finished_at=aware(row["finished_at"]),
        cancel_requested_at=aware(row["cancel_requested_at"]),
        error_code=row["error_code"],
        error_message=row["error_message"],
        plan=Plan.from_json(row["plan"]) if row["plan"] else None,
        usage=RunUsage(
            input_tokens=row["input_tokens"],
            output_tokens=row["output_tokens"],
            ask_data_calls=row["ask_data_calls"],
            steps_completed=row["steps_completed"],
        ),
        lease_owner=row["lease_owner"],
        lease_expires_at=aware(row["lease_expires_at"]),
        lease_expiries=row["lease_expiries"],
        trace_context=dict(row["trace_context"] or {}),
    )


def _step(row: RowMapping) -> Step:
    return Step(
        run_id=row["run_id"],
        step_id=row["step_id"],
        position=row["position"],
        tool=row["tool"],
        input=dict(row["input"]),
        status=StepStatus(row["status"]),
        started_at=aware(row["started_at"]),  # type: ignore[arg-type]
        finished_at=aware(row["finished_at"]),
        output=row["output"],
        error_code=row["error_code"],
        error_message=row["error_message"],
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
    )


def _event(row: RowMapping) -> RunEvent:
    return RunEvent(
        id=row["id"],
        run_id=row["run_id"],
        at=aware(row["at"]),  # type: ignore[arg-type]
        type=row["type"],
        payload=dict(row["payload"]),
    )
