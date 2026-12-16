"""
Run state (agent backlog RUN-2, RUN-3; decisions D-3, D-4, D-9).

Runs, their plans, steps, evidence, metrics, findings, reports and event
history live in the ``agent`` schema, reached through a role that can't read
business data or the audit log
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
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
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
    literal,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError

from ai_bi_analytics.agent.models import (
    ACTIVE,
    ASK_DATA,
    TERMINAL,
    Caveat,
    Denominator,
    Evidence,
    Finding,
    FindingKind,
    Metric,
    Plan,
    PlanStep,
    PlanVersion,
    Run,
    RunEvent,
    RunStatus,
    RunUsage,
    Step,
    StepStatus,
    Undefined,
    Unit,
    check_transition,
)
from ai_bi_analytics.agent.models import Column as EvidenceColumn
from ai_bi_analytics.agent.report.models import Profile, Report
from ai_bi_analytics.core.errors import (
    EvidenceNotFoundError,
    IdempotencyConflictError,
    ReportNotFoundError,
    RunNotCancellableError,
    RunNotFoundError,
    TooManyActiveRunsError,
)

Json = JSON().with_variant(JSONB(), "postgresql")
# None is stored as SQL NULL rather than a JSON null.
JsonOrNull = JSON(none_as_null=True).with_variant(
    JSONB(none_as_null=True), "postgresql"
)
EventId = BigInteger().with_variant(Integer, "sqlite")


@dataclass(frozen=True)
class AgentTables:
    metadata: MetaData
    runs: Table
    steps: Table
    events: Table
    plans: Table
    evidence: Table
    metrics: Table
    findings: Table
    reports: Table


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
        Column("plan_version", Integer, nullable=False, server_default="0"),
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
    # Every plan a run had (RUN-9). Insert-only: a trigger refuses UPDATE
    # and DELETE (migration 0002).
    plans = Table(
        "plans",
        metadata,
        Column("run_id", String(36), nullable=False),
        Column("version", Integer, nullable=False),
        Column("client_id", String(64), nullable=False),
        Column("plan", Json, nullable=False),
        Column("reason", Text),
        Column("created_at", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("run_id", "version", name="plans_pkey"),
        ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="plans_run_id_fkey"
        ),
    )
    # Query results a run relied on (EVD-1), immutable like plans.
    evidence = Table(
        "evidence",
        metadata,
        Column("id", String(36), primary_key=True),
        Column("run_id", String(36), nullable=False),
        Column("client_id", String(64), nullable=False),
        Column("step_id", String(16), nullable=False),
        Column("kind", String(20), nullable=False),
        Column("question", Text, nullable=False),
        Column("sql", Text, nullable=False),
        Column("assumptions", Json, nullable=False),
        Column("columns", Json, nullable=False),
        Column("roles", Json, nullable=False),
        Column("rows", Json, nullable=False),
        Column("row_count", Integer, nullable=False),
        Column("truncated", Boolean, nullable=False),
        Column("source", String(16), nullable=False),
        Column("executed_at", DateTime(timezone=True), nullable=False),
        Column("scope_fingerprint", String(64), nullable=False),
        Column("context_fingerprint", String(64), nullable=False),
        Column("sql_model", String(128)),
        Column("size_bytes", Integer, nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="evidence_run_id_fkey"
        ),
        Index("evidence_run_id_idx", "run_id", "created_at"),
    )
    # Exact numbers computed from evidence (CALC-1), immutable like it.
    # Values are decimal strings: exact on every database.
    metrics = Table(
        "metrics",
        metadata,
        Column("run_id", String(36), nullable=False),
        Column("id", String(24), nullable=False),
        Column("client_id", String(64), nullable=False),
        Column("step_id", String(16), nullable=False),
        Column("position", Integer, nullable=False),
        Column("op", String(20), nullable=False),
        Column("name", String(20), nullable=False),
        Column("value", Text),
        Column("undefined", String(24)),
        Column("unit", String(16), nullable=False),
        Column("measure", Text, nullable=False),
        Column("segment", Text),
        Column("period", String(40)),
        Column("comparison_period", String(40)),
        Column("denominator", JsonOrNull),
        Column("evidence_ids", Json, nullable=False),
        Column("source_metric_id", String(24)),
        Column("params", Json, nullable=False),
        Column("caveats", Json, nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("run_id", "id", name="metrics_pkey"),
        ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="metrics_run_id_fkey"
        ),
    )
    # What the metrics show (VAL-1), written once, with the validation's verdict.
    findings = Table(
        "findings",
        metadata,
        Column("run_id", String(36), nullable=False),
        Column("id", String(16), nullable=False),
        Column("client_id", String(64), nullable=False),
        Column("position", Integer, nullable=False),
        Column("kind", String(16), nullable=False),
        Column("topic", String(32), nullable=False),
        Column("measure", Text, nullable=False),
        Column("segment", Text),
        Column("metric_ids", Json, nullable=False),
        Column("evidence_ids", Json, nullable=False),
        Column("validated", Boolean, nullable=False),
        Column("caveats", Json, nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint("run_id", "id", name="findings_pkey"),
        ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="findings_run_id_fkey"
        ),
    )
    # The report as data (RPT-1), rendered on demand.
    reports = Table(
        "reports",
        metadata,
        Column("run_id", String(36), nullable=False),
        Column("profile", String(16), nullable=False),
        Column("report_version", Integer, nullable=False),
        Column("client_id", String(64), nullable=False),
        Column("report", Json, nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        PrimaryKeyConstraint(
            "run_id", "profile", "report_version", name="reports_pkey"
        ),
        ForeignKeyConstraint(
            ["run_id"], [f"{prefix}runs.id"], name="reports_run_id_fkey"
        ),
    )
    return AgentTables(
        metadata, runs, steps, events, plans, evidence, metrics, findings, reports
    )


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


@dataclass(frozen=True)
class Analysis:
    """What the analysing stage found; ``checks`` is the validation's record."""

    findings: tuple[Finding, ...]
    checks: list[dict[str, Any]]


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
                plan_version=0,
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

    def list_plans(self, client_id: str, run_id: str) -> list[PlanVersion]:
        """Every plan the run had, oldest first."""
        plans = self.tables.plans
        with self.engine.connect() as conn:
            self._load(conn, run_id, client_id)
            rows = conn.execute(
                select(plans)
                .where(plans.c.run_id == run_id, plans.c.client_id == client_id)
                .order_by(plans.c.version)
            ).mappings()
            return [
                PlanVersion(
                    version=row["version"],
                    plan=Plan.from_json(row["plan"]),
                    created_at=aware(row["created_at"]),  # type: ignore[arg-type]
                    reason=row["reason"],
                )
                for row in rows
            ]

    def list_evidence(self, client_id: str, run_id: str) -> list[Evidence]:
        """The run's evidence, oldest first, without rows."""
        table = self.tables.evidence
        with self.engine.connect() as conn:
            self._load(conn, run_id, client_id)
            columns = [c for c in table.c if c.name != "rows"]
            rows = conn.execute(
                select(*columns, literal(None, JSON).label("rows"))
                .where(table.c.run_id == run_id, table.c.client_id == client_id)
                .order_by(table.c.created_at, table.c.id)
            ).mappings()
            return [_evidence(row) for row in rows]

    def get_evidence(self, client_id: str, run_id: str, evidence_id: str) -> Evidence:
        """
        Raises:
            RunNotFoundError: unknown run, or another client's.
            EvidenceNotFoundError: no such evidence in this run.
        """
        table = self.tables.evidence
        with self.engine.connect() as conn:
            self._load(conn, run_id, client_id)
            row = (
                conn.execute(
                    select(table).where(
                        table.c.id == evidence_id,
                        table.c.run_id == run_id,
                        table.c.client_id == client_id,
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            raise EvidenceNotFoundError()
        return _evidence(row)

    def list_metrics(self, client_id: str, run_id: str) -> list[Metric]:
        """Every metric the run computed, in the order it made them."""
        with self.engine.connect() as conn:
            self._load(conn, run_id, client_id)
            return self._metrics(conn, run_id, client_id)

    def list_findings(self, client_id: str, run_id: str) -> list[Finding]:
        with self.engine.connect() as conn:
            self._load(conn, run_id, client_id)
            return self._findings(conn, run_id, client_id)

    def _findings(self, conn: Connection, run_id: str, client_id: str) -> list[Finding]:
        table = self.tables.findings
        rows = conn.execute(
            select(table)
            .where(table.c.run_id == run_id, table.c.client_id == client_id)
            .order_by(table.c.position)
        ).mappings()
        return [_finding(row) for row in rows]

    def headlines(
        self, client_id: str, run_ids: Sequence[str]
    ) -> dict[str, tuple[Finding, list[Metric]]]:
        """
        The first finding of each of these runs, with its metrics; a run
        that found nothing, or isn't the client's, is left out.
        """
        findings, metrics = self.tables.findings, self.tables.metrics
        first: dict[str, Finding] = {}
        with self.engine.connect() as conn:
            for row in conn.execute(
                select(findings)
                .where(
                    findings.c.run_id.in_(run_ids),
                    findings.c.client_id == client_id,
                    findings.c.kind != FindingKind.LIMITATION.value,
                )
                .order_by(findings.c.run_id, findings.c.position)
            ).mappings():
                first.setdefault(row["run_id"], _finding(row))
            wanted = [(f.run_id, m) for f in first.values() for m in f.metric_ids]
            found = {
                (row["run_id"], row["id"]): _metric(row)
                for row in conn.execute(
                    select(metrics).where(
                        tuple_(metrics.c.run_id, metrics.c.id).in_(wanted)
                    )
                ).mappings()
            }
        return {
            run_id: (finding, [found[run_id, m] for m in finding.metric_ids])
            for run_id, finding in first.items()
        }

    def get_report(self, client_id: str, run_id: str, profile: Profile) -> Report:
        """
        The run's newest report of this profile.

        Raises:
            RunNotFoundError: unknown run, or another client's.
            ReportNotFoundError: the run has no such report.
        """
        table = self.tables.reports
        with self.engine.connect() as conn:
            self._load(conn, run_id, client_id)
            stored = conn.execute(
                select(table.c.report)
                .where(
                    table.c.run_id == run_id,
                    table.c.client_id == client_id,
                    table.c.profile == profile.value,
                )
                .order_by(table.c.report_version.desc())
                .limit(1)
            ).scalar_one_or_none()
        if stored is None:
            raise ReportNotFoundError()
        return Report.model_validate(stored)

    def add_report(self, client_id: str, report: Report) -> tuple[Report, bool]:
        """
        Stores another profile of a finished run's report. Returns what is
        stored, and whether this call stored it (False: it was there).
        """
        meta = report.metadata
        try:
            with self.engine.begin() as conn:
                self._load(conn, meta.run_id, client_id)
                self._insert_report(conn, client_id, report, self.clock())
        except IntegrityError:
            return self.get_report(client_id, meta.run_id, meta.profile), False
        return report, True

    def _insert_report(
        self, conn: Connection, client_id: str, report: Report, now: datetime
    ) -> None:
        meta = report.metadata
        conn.execute(
            insert(self.tables.reports).values(
                run_id=meta.run_id,
                profile=meta.profile.value,
                report_version=meta.report_version,
                client_id=client_id,
                report=report.model_dump(mode="json"),
                created_at=now,
            )
        )
        info = meta.narrative
        payload = {
            "profile": meta.profile.value,
            "report_version": meta.report_version,
            "narrative": info.source,
            "fallback_reason": info.fallback_reason,
            "rejected": list(info.rejected),
            "warnings": list(info.warnings),
        }
        self._event(conn, meta.run_id, client_id, "report", payload, now)

    def _metrics(self, conn: Connection, run_id: str, client_id: str) -> list[Metric]:
        table = self.tables.metrics
        rows = conn.execute(
            select(table)
            .where(table.c.run_id == run_id, table.c.client_id == client_id)
            .order_by(table.c.created_at, table.c.step_id, table.c.position)
        ).mappings()
        return [_metric(row) for row in rows]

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
        analysis: Analysis | None = None,
        report: Report | None = None,
    ) -> Run:
        """
        Moves the run to ``target`` and records the event, atomically.
        ``analysis`` (the run's findings and how validation went) and
        ``report`` are stored in the same transaction, so a run never moves
        on without them.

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
            if analysis is not None:
                self._store_analysis(conn, run, analysis, now)
            if report is not None:
                self._insert_report(conn, run.client_id, report, now)
            self._event(conn, run.id, run.client_id, "status", payload, now)
            return self._load(conn, run.id, run.client_id)

    def _store_analysis(
        self, conn: Connection, run: Run, analysis: Analysis, now: datetime
    ) -> None:
        rows = [
            {
                "run_id": run.id,
                "id": f.id,
                "client_id": run.client_id,
                "position": position,
                "kind": f.kind.value,
                "topic": f.topic,
                "measure": f.measure,
                "segment": f.segment,
                "metric_ids": list(f.metric_ids),
                "evidence_ids": list(f.evidence_ids),
                "validated": f.validated,
                "caveats": [c.to_json() for c in f.caveats],
                "created_at": f.created_at,
            }
            for position, f in enumerate(analysis.findings)
        ]
        if rows:
            conn.execute(insert(self.tables.findings), rows)
        payload = {"findings": len(rows), "checks": analysis.checks}
        self._event(conn, run.id, run.client_id, "validation", payload, now)

    def save_plan(
        self,
        run: Run,
        plan: Plan,
        owner: str,
        *,
        reason: str | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> Run:
        """
        Makes ``plan`` the run's current plan, as the next version, and
        charges the planner's tokens to the run.
        """
        runs = self.tables.runs
        now = self.clock()
        version = run.plan_version + 1
        with self.engine.begin() as conn:
            self._update_held(
                conn,
                run,
                owner,
                plan=plan.to_json(),
                plan_version=version,
                input_tokens=runs.c.input_tokens + input_tokens,
                output_tokens=runs.c.output_tokens + output_tokens,
                updated_at=now,
            )
            conn.execute(
                insert(self.tables.plans).values(
                    run_id=run.id,
                    version=version,
                    client_id=run.client_id,
                    plan=plan.to_json(),
                    reason=reason,
                    created_at=now,
                )
            )
            payload: dict[str, Any] = {
                "version": version,
                "steps": [{"id": s.id, "tool": s.tool} for s in plan.steps],
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            }
            if plan.limitation is not None:
                payload["limitation"] = True
            self._event(conn, run.id, run.client_id, "plan", payload, now)
            return self._load(conn, run.id, run.client_id)

    def add_usage(
        self, run: Run, owner: str, *, input_tokens: int, output_tokens: int
    ) -> Run:
        """Charges LLM spend outside a step (a planner call that failed)."""
        runs = self.tables.runs
        with self.engine.begin() as conn:
            self._update_held(
                conn,
                run,
                owner,
                input_tokens=runs.c.input_tokens + input_tokens,
                output_tokens=runs.c.output_tokens + output_tokens,
                updated_at=self.clock(),
            )
            return self._load(conn, run.id, run.client_id)

    def add_evidence(
        self, run: Run, owner: str, evidence: Evidence, *, max_run_bytes: int
    ) -> bool:
        """
        Stores ``evidence``. False, and nothing stored, when it would take
        the run's evidence past ``max_run_bytes``.
        """
        table = self.tables.evidence
        with self.engine.begin() as conn:
            self._update_held(conn, run, owner, updated_at=self.clock())
            used = conn.execute(
                select(func.coalesce(func.sum(table.c.size_bytes), 0)).where(
                    table.c.run_id == run.id
                )
            ).scalar_one()
            if used + evidence.size_bytes > max_run_bytes:
                return False
            conn.execute(
                insert(table).values(
                    id=evidence.id,
                    run_id=run.id,
                    client_id=run.client_id,
                    step_id=evidence.step_id,
                    kind="query_result",
                    question=evidence.question,
                    sql=evidence.sql,
                    assumptions=list(evidence.assumptions),
                    columns=[
                        {"name": c.name, "type": c.type} for c in evidence.columns
                    ],
                    roles=dict(evidence.roles),
                    rows=list(evidence.rows),
                    row_count=evidence.row_count,
                    truncated=evidence.truncated,
                    source=evidence.source,
                    executed_at=evidence.executed_at,
                    scope_fingerprint=evidence.scope_fingerprint,
                    context_fingerprint=evidence.context_fingerprint,
                    sql_model=evidence.sql_model,
                    size_bytes=evidence.size_bytes,
                    created_at=evidence.created_at,
                )
            )
            return True

    def run_evidence(self, run: Run) -> list[Evidence]:
        """The run's evidence, oldest first (runner side: for re-planning)."""
        table = self.tables.evidence
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(table)
                .where(table.c.run_id == run.id)
                .order_by(table.c.created_at, table.c.id)
            ).mappings()
            return [_evidence(row) for row in rows]

    def add_metrics(self, run: Run, owner: str, metrics: Sequence[Metric]) -> None:
        """
        Stores one step's metrics. A step that runs again after a crash
        computes the same numbers from the same evidence, so what an
        earlier attempt stored is kept.
        """
        table = self.tables.metrics
        with self.engine.begin() as conn:
            self._update_held(conn, run, owner, updated_at=self.clock())
            stored = conn.execute(
                select(func.count())
                .select_from(table)
                .where(table.c.run_id == run.id, table.c.step_id == metrics[0].step_id)
            ).scalar_one()
            if stored:
                return
            conn.execute(
                insert(table),
                [
                    {
                        "run_id": run.id,
                        "id": m.id,
                        "client_id": run.client_id,
                        "step_id": m.step_id,
                        "position": position,
                        "op": m.op,
                        "name": m.name,
                        "value": None if m.value is None else format(m.value, "f"),
                        "undefined": m.undefined.value if m.undefined else None,
                        "unit": m.unit.value,
                        "measure": m.measure,
                        "segment": m.segment,
                        "period": m.period,
                        "comparison_period": m.comparison_period,
                        "denominator": m.denominator.to_json()
                        if m.denominator
                        else None,
                        "evidence_ids": list(m.evidence_ids),
                        "source_metric_id": m.source_metric_id,
                        "params": m.params,
                        "caveats": [c.to_json() for c in m.caveats],
                        "created_at": m.created_at,
                    }
                    for position, m in enumerate(metrics)
                ],
            )

    def run_metrics(self, run: Run) -> list[Metric]:
        """The run's metrics (runner side)."""
        with self.engine.connect() as conn:
            return self._metrics(conn, run.id, run.client_id)

    def run_findings(self, run: Run) -> list[Finding]:
        """The run's findings (runner side)."""
        with self.engine.connect() as conn:
            return self._findings(conn, run.id, run.client_id)

    def failed_steps(self, run: Run) -> list[Step]:
        """The run's failed steps, oldest first (runner side: for re-planning)."""
        return self._steps_with(run, StepStatus.FAILED)

    def completed_steps(self, run: Run) -> list[Step]:
        """The run's completed steps, oldest first (runner side)."""
        return self._steps_with(run, StepStatus.COMPLETED)

    def _steps_with(self, run: Run, status: StepStatus) -> list[Step]:
        steps = self.tables.steps
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(steps)
                .where(
                    steps.c.run_id == run.id,
                    steps.c.status == status.value,
                )
                .order_by(steps.c.started_at)
            ).mappings()
            return [_step(row) for row in rows]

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
        plan_version=row["plan_version"],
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


def _caveats(items: list[dict[str, str]]) -> tuple[Caveat, ...]:
    return tuple(Caveat(c["code"], c["message"]) for c in items)


def _metric(row: RowMapping) -> Metric:
    denominator = row["denominator"]
    return Metric(
        id=row["id"],
        run_id=row["run_id"],
        client_id=row["client_id"],
        step_id=row["step_id"],
        op=row["op"],
        name=row["name"],
        measure=row["measure"],
        unit=Unit(row["unit"]),
        evidence_ids=tuple(row["evidence_ids"]),
        created_at=aware(row["created_at"]),  # type: ignore[arg-type]
        value=None if row["value"] is None else Decimal(row["value"]),
        undefined=Undefined(row["undefined"]) if row["undefined"] else None,
        segment=row["segment"],
        period=row["period"],
        comparison_period=row["comparison_period"],
        denominator=Denominator(denominator["label"], Decimal(denominator["value"]))
        if denominator
        else None,
        source_metric_id=row["source_metric_id"],
        params=dict(row["params"]),
        caveats=_caveats(row["caveats"]),
    )


def _finding(row: RowMapping) -> Finding:
    return Finding(
        id=row["id"],
        run_id=row["run_id"],
        client_id=row["client_id"],
        kind=FindingKind(row["kind"]),
        topic=row["topic"],
        measure=row["measure"],
        metric_ids=tuple(row["metric_ids"]),
        evidence_ids=tuple(row["evidence_ids"]),
        created_at=aware(row["created_at"]),  # type: ignore[arg-type]
        segment=row["segment"],
        validated=bool(row["validated"]),
        caveats=_caveats(row["caveats"]),
    )


def _evidence(row: RowMapping) -> Evidence:
    return Evidence(
        id=row["id"],
        run_id=row["run_id"],
        client_id=row["client_id"],
        step_id=row["step_id"],
        question=row["question"],
        sql=row["sql"],
        assumptions=tuple(row["assumptions"]),
        columns=tuple(EvidenceColumn(c["name"], c["type"]) for c in row["columns"]),
        rows=tuple(row["rows"] or ()),
        row_count=row["row_count"],
        truncated=bool(row["truncated"]),
        source=row["source"],
        executed_at=aware(row["executed_at"]),  # type: ignore[arg-type]
        scope_fingerprint=row["scope_fingerprint"],
        context_fingerprint=row["context_fingerprint"],
        sql_model=row["sql_model"],
        size_bytes=row["size_bytes"],
        created_at=aware(row["created_at"]),  # type: ignore[arg-type]
        roles=dict(row["roles"]),
    )
