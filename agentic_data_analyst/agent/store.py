"""
Run state (agent backlog RUN-2, RUN-3; decisions D-3, D-4, D-9).

Runs, their plans, steps, evidence, metrics, findings, reports, approvals
and event history live in the ``agent`` schema, reached through a role that can't read
business data or the audit log
(``example/agent_role.sql``). The tables are created by the Alembic
migrations in ``agent/migrations`` (``python -m agentic_data_analyst.agent.migrate``);
``agent_tables`` must match them, and a test checks that it does.

Three kinds of access:

- **Client reads** (the API) always take the client id and filter by it.
  Another client's run is "not found", never "forbidden" (invariant I-3).
- **Runner writes** need the lease. A worker claims a run by setting
  ``lease_owner`` and ``lease_expires_at``, renews it by heartbeat, and
  every state change is conditional on still holding it, so a worker
  that stalled and lost its lease can't change a run another worker
  resumed.
- **Waits** (HITL-1, HITL-2) are entered by the runner, which gives up its
  lease, and left only here, by ``answer``, ``decide``, ``request_cancel``
  or ``expire_waits``. Each is conditional on the run still waiting, so of
  two at once only one counts. A worker can't claim a waiting run.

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
from typing import Any, cast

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
    delete,
    false,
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

from agentic_data_analyst.agent.models import (
    ACTIVE,
    ASK_DATA,
    TERMINAL,
    WAITING,
    Approval,
    ApprovalKind,
    Caveat,
    Clarification,
    Decision,
    Denominator,
    Evidence,
    Finding,
    FindingKind,
    Metric,
    Plan,
    PlanStep,
    PlanVersion,
    Question,
    Run,
    RunErrorCode,
    RunEvent,
    RunStatus,
    RunUsage,
    Step,
    StepStatus,
    TaskUsage,
    Undefined,
    Unit,
    check_transition,
)
from agentic_data_analyst.agent.models import Column as EvidenceColumn
from agentic_data_analyst.agent.report.models import Profile, Report
from agentic_data_analyst.agent.spend import Task
from agentic_data_analyst.core.errors import (
    ApprovalNotFoundError,
    EvidenceNotFoundError,
    IdempotencyConflictError,
    InvalidAnswersError,
    ReportNotFoundError,
    RunNotCancellableError,
    RunNotFinishedError,
    RunNotFoundError,
    RunNotWaitingError,
    TooManyActiveRunsError,
)

Json = JSON().with_variant(JSONB(), "postgresql")
# None is stored as SQL NULL rather than a JSON null.
JsonOrNull = JSON(none_as_null=True).with_variant(
    JSONB(none_as_null=True), "postgresql"
)
# Waits ended per expire_waits call; the rest go in the next one.
EXPIRE_BATCH = 100
# Runs deleted per purge_finished call.
PURGE_BATCH = 100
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
    clarifications: Table
    approvals: Table


def agent_tables(schema: str | None) -> AgentTables:
    """The agent schema. Must match the migrations (tests check it)."""
    metadata = MetaData(schema=schema)
    prefix = f"{schema}." if schema else ""
    # Deleting a run deletes the rest of it (migration 0006); on SQLite, which
    # can't change a foreign key, the store does.
    on_delete = "CASCADE" if schema else None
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
        Column("plan_approval", Boolean, nullable=False, server_default=false()),
        Column("waiting_since", DateTime(timezone=True)),
        Column("wait_expires_at", DateTime(timezone=True)),
        Column("waited_seconds", Integer, nullable=False, server_default="0"),
        Column("task_usage", JsonOrNull),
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
            ["run_id"],
            [f"{prefix}runs.id"],
            name="steps_run_id_fkey",
            ondelete=on_delete,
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
            ["run_id"],
            [f"{prefix}runs.id"],
            name="run_events_run_id_fkey",
            ondelete=on_delete,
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
            ["run_id"],
            [f"{prefix}runs.id"],
            name="plans_run_id_fkey",
            ondelete=on_delete,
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
            ["run_id"],
            [f"{prefix}runs.id"],
            name="evidence_run_id_fkey",
            ondelete=on_delete,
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
            ["run_id"],
            [f"{prefix}runs.id"],
            name="metrics_run_id_fkey",
            ondelete=on_delete,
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
            ["run_id"],
            [f"{prefix}runs.id"],
            name="findings_run_id_fkey",
            ondelete=on_delete,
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
            ["run_id"],
            [f"{prefix}runs.id"],
            name="reports_run_id_fkey",
            ondelete=on_delete,
        ),
    )
    # What a run asked before planning (HITL-1). Changed once, by the answer:
    # a trigger refuses any later UPDATE (migration 0005).
    clarifications = Table(
        "clarifications",
        metadata,
        Column("run_id", String(36), nullable=False),
        Column("client_id", String(64), nullable=False),
        Column("questions", Json, nullable=False),
        Column("asked_at", DateTime(timezone=True), nullable=False),
        Column("expires_at", DateTime(timezone=True), nullable=False),
        Column("answers", JsonOrNull),
        Column("answered_at", DateTime(timezone=True)),
        Column("answered_by", String(64)),
        PrimaryKeyConstraint("run_id", name="clarifications_pkey"),
        ForeignKeyConstraint(
            ["run_id"],
            [f"{prefix}runs.id"],
            name="clarifications_run_id_fkey",
            ondelete=on_delete,
        ),
    )
    # Plans put to a person (HITL-2), changed once, by the decision.
    approvals = Table(
        "approvals",
        metadata,
        Column("id", String(36), nullable=False),
        Column("run_id", String(36), nullable=False),
        Column("client_id", String(64), nullable=False),
        Column("kind", String(16), nullable=False),
        Column("reason", Text, nullable=False),
        Column("plan_version", Integer, nullable=False),
        Column("plan", Json, nullable=False),
        Column("estimated_tokens", Integer, nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("expires_at", DateTime(timezone=True), nullable=False),
        Column("decision", String(16)),
        Column("decided_by", String(64)),
        Column("decided_at", DateTime(timezone=True)),
        Column("comment", Text),
        PrimaryKeyConstraint("id", name="approvals_pkey"),
        UniqueConstraint("run_id", "plan_version", name="approvals_run_plan_key"),
        ForeignKeyConstraint(
            ["run_id"],
            [f"{prefix}runs.id"],
            name="approvals_run_id_fkey",
            ondelete=on_delete,
        ),
    )
    return AgentTables(
        metadata,
        runs,
        steps,
        events,
        plans,
        evidence,
        metrics,
        findings,
        reports,
        clarifications,
        approvals,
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
    plan_approval: bool = False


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
                plan_approval=new.plan_approval,
                waited_seconds=0,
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
        A queued run that no worker holds, or one waiting for a person, is
        cancelled at once. Otherwise the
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
            if run.status in WAITING and self._end_wait(
                conn, run, RunStatus.CANCELLED, now, cancel_requested_at=now
            ):
                self._settle_approval(conn, run, Decision.WITHDRAWN, now)
                return self._load(conn, run_id, client_id)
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
    # Deleting (RELY-4). A run goes whole, once finished, or not at all.
    # ------------------------------------------------------------------

    def delete_run(self, client_id: str, run_id: str) -> None:
        """
        Deletes a finished run and everything stored for it.

        Raises:
            RunNotFoundError, RunNotFinishedError.
        """
        with self.engine.begin() as conn:
            if not self._load(conn, run_id, client_id).is_terminal:
                raise RunNotFinishedError()
            self._delete(conn, [run_id])

    def purge_finished(self, before: datetime) -> int:
        """
        Deletes up to PURGE_BATCH runs, of any client, that finished before
        ``before``, oldest first; returns how many.
        """
        runs = self.tables.runs
        with self.engine.begin() as conn:
            old = conn.execute(
                select(runs.c.id)
                .where(
                    runs.c.status.in_([s.value for s in TERMINAL]),
                    runs.c.finished_at < before,
                )
                .order_by(runs.c.finished_at, runs.c.id)
                .limit(PURGE_BATCH)
                .with_for_update(skip_locked=True)
            ).scalars()
            ids = list(old)
            if ids:
                self._delete(conn, ids)
        return len(ids)

    def _delete(self, conn: Connection, run_ids: list[str]) -> None:
        runs = self.tables.runs
        conn.execute(delete(runs).where(runs.c.id.in_(run_ids)))
        # Postgres deletes the rest with the run (ON DELETE CASCADE), as the
        # tables' owner: this role may delete nothing but runs.
        if self.engine.dialect.name == "postgresql":  # pragma: no cover
            return
        for table in self.tables.metadata.tables.values():
            if table is not runs:
                conn.execute(delete(table).where(table.c.run_id.in_(run_ids)))

    # ------------------------------------------------------------------
    # Waiting for a person (HITL-1, HITL-2). Lock order: run, then the rest.
    # ------------------------------------------------------------------

    def get_clarification(self, client_id: str, run_id: str) -> Clarification | None:
        """What the run asked; None if it asked nothing."""
        with self.engine.connect() as conn:
            self._load(conn, run_id, client_id)
            return self._clarification(conn, run_id)

    def _clarification(self, conn: Connection, run_id: str) -> Clarification | None:
        table = self.tables.clarifications
        row = (
            conn.execute(select(table).where(table.c.run_id == run_id))
            .mappings()
            .first()
        )
        return None if row is None else _clarification(row)

    def list_approvals(self, client_id: str, run_id: str) -> list[Approval]:
        """Every approval the run asked for, oldest first."""
        table = self.tables.approvals
        with self.engine.connect() as conn:
            self._load(conn, run_id, client_id)
            rows = conn.execute(
                select(table)
                .where(table.c.run_id == run_id, table.c.client_id == client_id)
                .order_by(table.c.plan_version)
            ).mappings()
            return [_approval(row) for row in rows]

    def answer(
        self, client_id: str, run_id: str, answers: Sequence[str], *, by: str
    ) -> Run:
        """
        Stores the answers and sends the run back to planning.

        Raises:
            RunNotFoundError: unknown run, or another client's.
            RunNotWaitingError: it isn't waiting for answers (any more).
            InvalidAnswersError: not one answer per question.
        """
        table = self.tables.clarifications
        now = self.clock()
        with self.engine.begin() as conn:
            run = self._load(conn, run_id, client_id)
            if run.status is not RunStatus.NEEDS_INPUT:
                raise RunNotWaitingError()
            asked = cast(Clarification, self._clarification(conn, run_id))
            if len(answers) != len(asked.questions):
                raise InvalidAnswersError()
            if not self._end_wait(conn, run, RunStatus.PLANNING, now):
                raise RunNotWaitingError()
            conn.execute(
                update(table)
                .where(table.c.run_id == run_id)
                .values(answers=list(answers), answered_at=now, answered_by=by)
            )
            self._event(
                conn, run_id, client_id, "clarification_answered", {"by": by}, now
            )
            return self._load(conn, run_id, client_id)

    def decide(
        self,
        client_id: str,
        run_id: str,
        approval_id: str,
        *,
        approve: bool,
        by: str,
        comment: str | None = None,
    ) -> tuple[Run, Approval]:
        """
        Approving sends the run on to execute the plan it was shown with;
        rejecting cancels it. Either happens once.

        Raises:
            RunNotFoundError, ApprovalNotFoundError
            RunNotWaitingError: decided already, expired or cancelled.
        """
        table = self.tables.approvals
        now = self.clock()
        decision = Decision.APPROVED if approve else Decision.REJECTED
        with self.engine.begin() as conn:
            run = self._load(conn, run_id, client_id)
            found = conn.execute(
                select(table.c.plan_version).where(
                    table.c.id == approval_id, table.c.run_id == run_id
                )
            ).scalar_one_or_none()
            if found is None:
                raise ApprovalNotFoundError()
            # An approval of an earlier plan is never the one waited for.
            waiting = (
                run.status is RunStatus.AWAITING_APPROVAL and found == run.plan_version
            )
            if approve:
                ended = waiting and self._end_wait(conn, run, RunStatus.EXECUTING, now)
            else:
                ended = waiting and self._end_wait(
                    conn,
                    run,
                    RunStatus.CANCELLED,
                    now,
                    error_code=RunErrorCode.APPROVAL_REJECTED.value,
                    error_message="The plan was rejected, so it wasn't run.",
                )
            if not ended:
                raise RunNotWaitingError()
            self._settle_approval(conn, run, decision, now, by=by, comment=comment)
            row = (
                conn.execute(select(table).where(table.c.id == approval_id))
                .mappings()
                .one()
            )
            return self._load(conn, run_id, client_id), _approval(row)

    def expire_waits(self) -> list[tuple[Run, ApprovalKind | None]]:
        """
        Cancels the runs that waited too long. Returns each with the kind of
        approval it waited for (None: for answers).
        """
        runs = self.tables.runs
        now = self.clock()
        expired: list[tuple[Run, ApprovalKind | None]] = []
        with self.engine.begin() as conn:
            rows = conn.execute(
                select(runs)
                .where(
                    runs.c.status.in_([s.value for s in WAITING]),
                    runs.c.wait_expires_at <= now,
                )
                .order_by(runs.c.wait_expires_at, runs.c.id)
                .limit(EXPIRE_BATCH)
                .with_for_update(skip_locked=True)
            ).mappings()
            for run in [_run(row) for row in rows]:
                asked = run.status is RunStatus.NEEDS_INPUT
                ended = self._end_wait(
                    conn,
                    run,
                    RunStatus.CANCELLED,
                    now,
                    error_code=RunErrorCode.INPUT_EXPIRED.value
                    if asked
                    else RunErrorCode.APPROVAL_EXPIRED.value,
                    error_message="Nobody answered the questions in time."
                    if asked
                    else "Nobody approved the plan in time.",
                )
                # Lost a race for the row; on Postgres, its lock prevents it.
                if not ended:  # pragma: no cover
                    continue
                kind = self._settle_approval(conn, run, Decision.EXPIRED, now)
                expired.append((self._load(conn, run.id, run.client_id), kind))
        return expired

    def _end_wait(
        self,
        conn: Connection,
        run: Run,
        target: RunStatus,
        now: datetime,
        **values: Any,
    ) -> bool:
        """
        Moves a waiting run on. False, and nothing changed, when it isn't
        waiting as ``run`` says any more, or its time is up (only
        cancelling is possible then).
        """
        check_transition(run.status, target)
        runs = self.tables.runs
        since = cast(datetime, run.waiting_since)
        if target in TERMINAL:
            values["finished_at"] = now
        query = update(runs).where(
            runs.c.id == run.id,
            runs.c.status == run.status.value,
            runs.c.plan_version == run.plan_version,
        )
        if target is not RunStatus.CANCELLED:
            query = query.where(runs.c.wait_expires_at > now)
        changed = conn.execute(
            query.values(
                status=target.value,
                updated_at=now,
                waiting_since=None,
                wait_expires_at=None,
                waited_seconds=run.waited_seconds + int((now - since).total_seconds()),
                **values,
            )
        ).rowcount
        if changed:
            payload: dict[str, Any] = {"from": run.status.value, "to": target.value}
            if values.get("error_code"):
                payload["error_code"] = values["error_code"]
            self._event(conn, run.id, run.client_id, "status", payload, now)
        return bool(changed)

    def _settle_approval(
        self,
        conn: Connection,
        run: Run,
        decision: Decision,
        now: datetime,
        *,
        by: str | None = None,
        comment: str | None = None,
    ) -> ApprovalKind | None:
        """Records how the open approval ended. None: the run has none."""
        table = self.tables.approvals
        is_open = and_(table.c.run_id == run.id, table.c.decision.is_(None))
        row = conn.execute(select(table.c.id, table.c.kind).where(is_open)).first()
        if row is None:
            return None
        conn.execute(
            update(table)
            .where(table.c.id == row.id, is_open)
            .values(
                decision=decision.value, decided_by=by, decided_at=now, comment=comment
            )
        )
        payload = {"approval_id": row.id, "decision": decision.value, "by": by}
        self._event(conn, run.id, run.client_id, "approval_decided", payload, now)
        return ApprovalKind(row.kind)

    # ------------------------------------------------------------------
    # Runner side: claimed runs, writes conditional on the lease
    # ------------------------------------------------------------------

    def claim(self, owner: str, *, run_id: str | None = None) -> Run | None:
        """
        Leases the oldest unfinished run nobody holds (or whose lease
        expired) and that isn't waiting for a person, or ``run_id`` only.
        Taking over an expired lease counts towards ``lease_expiries``.
        """
        runs = self.tables.runs
        now = self.clock()
        claimable = and_(
            runs.c.status.in_([s.value for s in ACTIVE - WAITING]),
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

    def count_stuck(self, older_than: timedelta) -> int:
        """
        Unfinished runs, of any client, that nobody has worked on for that
        long: not claimed, or their worker's lease ran out. Runs waiting for
        a person aren't stuck.
        """
        runs = self.tables.runs
        cutoff = self.clock() - older_than
        stuck = and_(
            runs.c.status.in_([s.value for s in ACTIVE - WAITING]),
            or_(
                and_(runs.c.lease_owner.is_(None), runs.c.updated_at < cutoff),
                runs.c.lease_expires_at < cutoff,
            ),
        )
        with self.engine.connect() as conn:
            return conn.execute(
                select(func.count()).select_from(runs).where(stuck)
            ).scalar_one()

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
        cost: Decimal | None = None,
    ) -> Run:
        """
        Makes ``plan`` the run's current plan, as the next version, and
        charges the planner's tokens to the run.
        """
        now = self.clock()
        version = run.plan_version + 1
        with self.engine.begin() as conn:
            self._update_held(
                conn,
                run,
                owner,
                plan=plan.to_json(),
                plan_version=version,
                **self._spent(conn, run, Task.PLAN, input_tokens, output_tokens, cost),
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

    def ask(
        self,
        run: Run,
        owner: str,
        questions: Sequence[Question],
        *,
        ttl: timedelta,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost: Decimal | None = None,
    ) -> Run:
        """
        Puts the planner's questions to the client and gives up the lease.

        Raises:
            StaleRunError: the lease was lost, or the run cancelled.
        """
        now = self.clock()
        with self.engine.begin() as conn:
            self._wait(
                conn,
                run,
                RunStatus.NEEDS_INPUT,
                owner,
                now,
                now + ttl,
                **self._spent(conn, run, Task.PLAN, input_tokens, output_tokens, cost),
            )
            conn.execute(
                insert(self.tables.clarifications).values(
                    run_id=run.id,
                    client_id=run.client_id,
                    questions=[q.to_json() for q in questions],
                    asked_at=now,
                    expires_at=now + ttl,
                )
            )
            payload = {
                "about": [q.about.value for q in questions],
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            }
            self._event(
                conn, run.id, run.client_id, "clarification_requested", payload, now
            )
            return self._load(conn, run.id, run.client_id)

    def request_approval(
        self,
        run: Run,
        owner: str,
        *,
        kind: ApprovalKind,
        reason: str,
        estimated_tokens: int,
        ttl: timedelta,
    ) -> Run:
        """
        Puts the run's current plan to the client and gives up the lease.

        Raises:
            StaleRunError: the lease was lost, or the run cancelled.
        """
        now = self.clock()
        approval_id = str(uuid.uuid4())
        plan = cast(Plan, run.plan)
        with self.engine.begin() as conn:
            self._wait(conn, run, RunStatus.AWAITING_APPROVAL, owner, now, now + ttl)
            conn.execute(
                insert(self.tables.approvals).values(
                    id=approval_id,
                    run_id=run.id,
                    client_id=run.client_id,
                    kind=kind.value,
                    reason=reason,
                    plan_version=run.plan_version,
                    plan=plan.to_json(),
                    estimated_tokens=estimated_tokens,
                    created_at=now,
                    expires_at=now + ttl,
                )
            )
            payload = {
                "approval_id": approval_id,
                "kind": kind.value,
                "plan_version": run.plan_version,
                "estimated_tokens": estimated_tokens,
            }
            self._event(conn, run.id, run.client_id, "approval_requested", payload, now)
            return self._load(conn, run.id, run.client_id)

    def _wait(
        self,
        conn: Connection,
        run: Run,
        target: RunStatus,
        owner: str,
        now: datetime,
        until: datetime,
        **values: Any,
    ) -> None:
        check_transition(run.status, target)
        runs = self.tables.runs
        changed = conn.execute(
            update(runs)
            .where(
                runs.c.id == run.id,
                runs.c.status == run.status.value,
                runs.c.lease_owner == owner,
                # A cancel recorded just now would otherwise wait with the
                # run; the next worker to claim it carries it out.
                runs.c.cancel_requested_at.is_(None),
            )
            .values(
                status=target.value,
                updated_at=now,
                waiting_since=now,
                wait_expires_at=until,
                lease_owner=None,
                lease_expires_at=None,
                **values,
            )
        ).rowcount
        if not changed:
            raise StaleRunError(f"run {run.id} changed under {owner}")
        payload = {"from": run.status.value, "to": target.value}
        self._event(conn, run.id, run.client_id, "status", payload, now)

    def add_usage(
        self,
        run: Run,
        owner: str,
        task: Task,
        *,
        input_tokens: int,
        output_tokens: int,
        cost: Decimal | None = None,
    ) -> Run:
        """Charges LLM spend outside a step (the narrator, a failed planner call)."""
        with self.engine.begin() as conn:
            self._update_held(
                conn,
                run,
                owner,
                **self._spent(conn, run, task, input_tokens, output_tokens, cost),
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
        cost: Decimal | None = None,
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
                **self._spent(conn, run, Task.SQL, input_tokens, output_tokens, cost),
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

    def _spent(
        self,
        conn: Connection,
        run: Run,
        task: Task,
        input_tokens: int,
        output_tokens: int,
        cost: Decimal | None,
    ) -> dict[str, Any]:
        """The run's columns with this spend added, in total and by task."""
        runs = self.tables.runs
        if not (input_tokens or output_tokens):
            return {}
        stored = conn.execute(
            select(runs.c.task_usage).where(runs.c.id == run.id).with_for_update()
        ).scalar_one()
        by_task = dict(stored or {})
        spent = TaskUsage(input_tokens, output_tokens, cost)
        if task.value in by_task:
            spent = TaskUsage.from_json(by_task[task.value]) + spent
        by_task[task.value] = spent.to_json()
        return {
            "input_tokens": runs.c.input_tokens + input_tokens,
            "output_tokens": runs.c.output_tokens + output_tokens,
            "task_usage": by_task,
        }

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
            by_task={
                task: TaskUsage.from_json(usage)
                for task, usage in (row["task_usage"] or {}).items()
            },
        ),
        lease_owner=row["lease_owner"],
        lease_expires_at=aware(row["lease_expires_at"]),
        lease_expiries=row["lease_expiries"],
        trace_context=dict(row["trace_context"] or {}),
        plan_approval=bool(row["plan_approval"]),
        waiting_since=aware(row["waiting_since"]),
        wait_expires_at=aware(row["wait_expires_at"]),
        waited_seconds=row["waited_seconds"],
    )


def _clarification(row: RowMapping) -> Clarification:
    return Clarification(
        questions=tuple(Question.from_json(q) for q in row["questions"]),
        asked_at=aware(row["asked_at"]),  # type: ignore[arg-type]
        expires_at=aware(row["expires_at"]),  # type: ignore[arg-type]
        answers=None if row["answers"] is None else tuple(row["answers"]),
        answered_at=aware(row["answered_at"]),
        answered_by=row["answered_by"],
    )


def _approval(row: RowMapping) -> Approval:
    return Approval(
        id=row["id"],
        run_id=row["run_id"],
        client_id=row["client_id"],
        kind=ApprovalKind(row["kind"]),
        reason=row["reason"],
        plan_version=row["plan_version"],
        plan=Plan.from_json(row["plan"]),
        estimated_tokens=row["estimated_tokens"],
        created_at=aware(row["created_at"]),  # type: ignore[arg-type]
        expires_at=aware(row["expires_at"]),  # type: ignore[arg-type]
        decision=Decision(row["decision"]) if row["decision"] else None,
        decided_by=row["decided_by"],
        decided_at=aware(row["decided_at"]),
        comment=row["comment"],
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
