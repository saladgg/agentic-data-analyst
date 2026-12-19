"""
Wiring and entry points for analysis runs, shared by the HTTP routes, the
worker and (in Phase 7) the MCP server, so none of them holds logic of
its own.
"""

import hashlib
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from opentelemetry import propagate
from sqlalchemy import Engine, bindparam, create_engine, text
from sqlalchemy.engine import make_url

from agentic_data_analyst.agent.migrate import schema_for
from agentic_data_analyst.agent.models import Approval, Run
from agentic_data_analyst.agent.outcome import record_end
from agentic_data_analyst.agent.oversight import expire_waits
from agentic_data_analyst.agent.report.build import for_profile
from agentic_data_analyst.agent.report.models import Profile, Report
from agentic_data_analyst.agent.runner import RunnerDeps, RunRunner, pipeline_builder
from agentic_data_analyst.agent.store import NewRun, RunStore
from agentic_data_analyst.agent.worker import Worker, worker_owner
from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.errors import ReportNotFoundError
from agentic_data_analyst.db.session import (
    DEVELOPMENT_ENV,
    ROLE_PRIVILEGE_QUERY,
    UnsafeDatabaseRoleError,
)

if TYPE_CHECKING:  # pragma: no cover
    from agentic_data_analyst.resources import Resources

logger = logging.getLogger(__name__)


@dataclass
class AgentServices:
    engine: Engine
    store: RunStore
    runner: RunRunner
    worker: Worker

    def close(self) -> None:
        metrics.watch_stuck_runs(None)
        self.worker.stop.set()
        self.engine.dispose()


def build_agent_engine(cfg: Settings) -> Engine:
    url = str(cfg.agent_database_url)
    # A failed statement is logged with its exception, which would otherwise
    # quote the parameters: objectives, evidence rows (RELY-5).
    kwargs: dict[str, Any] = {"pool_pre_ping": True, "hide_parameters": True}
    if make_url(url).get_backend_name() == "postgresql":
        kwargs.update(
            pool_size=cfg.agent_worker_concurrency + 2,
            max_overflow=4,
            connect_args={"connect_timeout": cfg.db_connect_timeout_seconds},
        )
    else:
        # Runs execute on worker threads (and the API's threadpool).
        kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **kwargs)


def build_agent_services(cfg: Settings, resources: "Resources") -> AgentServices:
    engine = build_agent_engine(cfg)
    store = RunStore(
        engine,
        schema_for(str(cfg.agent_database_url), cfg.agent_schema),
        lease_seconds=cfg.agent_lease_seconds,
    )
    deps = RunnerDeps(
        cfg=cfg,
        store=store,
        session_factory=resources.session_factory,
        llm=resources.llm,
        build_pipeline=pipeline_builder(
            cfg,
            schema=resources.schema,
            redis_client=resources.redis,
            context=resources.context,
            access=resources.access,
        ),
        audit=resources.audit,
    )
    stuck_after = timedelta(seconds=cfg.agent_stuck_seconds)
    metrics.watch_stuck_runs(lambda: store.count_stuck(stuck_after))
    runner = RunRunner(deps, worker_owner(cfg.agent_execution))
    worker = Worker(runner, cfg, liveness_file=cfg.agent_worker_liveness_file)
    return AgentServices(engine, store, runner, worker)


def request_hash(objective: str, as_of: date, plan_approval: bool = False) -> str:
    """What an Idempotency-Key is bound to: a repeat must match it."""
    request: dict[str, Any] = {"objective": objective, "as_of": as_of.isoformat()}
    # Left out when false, so keys used before it existed still match.
    if plan_approval:
        request["plan_approval"] = True
    return hashlib.sha256(json.dumps(request).encode()).hexdigest()


def submit_run(
    agent: AgentServices,
    cfg: Settings,
    *,
    client_id: str,
    objective: str,
    as_of: date,
    plan_approval: bool = False,
    idempotency_key: str | None = None,
) -> tuple[Run, bool]:
    """
    Queues a run. Returns it and whether it was created (False: a repeat
    of an earlier request with the same Idempotency-Key).
    """
    # A wait nobody can end any more doesn't hold one of the client's places,
    # with or without a worker running.
    expire_waits(agent.store)
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return agent.store.create_run(
        NewRun(
            client_id=client_id,
            objective=objective,
            as_of=as_of,
            idempotency_key=idempotency_key,
            request_hash=request_hash(objective, as_of, plan_approval),
            trace_context=carrier,
            plan_approval=plan_approval,
        ),
        max_active=cfg.agent_max_active_runs_per_client,
    )


def answer_run(
    agent: AgentServices, *, client_id: str, run_id: str, answers: Sequence[str]
) -> Run:
    """
    Answers a run's questions; a worker then plans it with the answers.
    The client id is all an API key says about who is answering.

    Raises:
        RunNotFoundError, RunNotWaitingError, InvalidAnswersError
    """
    expire_waits(agent.store)
    run = agent.store.answer(client_id, run_id, answers, by=client_id)
    metrics.agent_oversight.add(1, {"kind": "clarification", "outcome": "answered"})
    return run


def decide_approval(
    agent: AgentServices,
    *,
    client_id: str,
    run_id: str,
    approval_id: str,
    approve: bool,
    comment: str | None = None,
) -> tuple[Run, Approval]:
    """
    Approves or rejects the plan a run is waiting with.

    Raises:
        RunNotFoundError, ApprovalNotFoundError, RunNotWaitingError
    """
    expire_waits(agent.store)
    run, approval = agent.store.decide(
        client_id, run_id, approval_id, approve=approve, by=client_id, comment=comment
    )
    metrics.agent_oversight.add(
        1,
        {
            "kind": approval.kind.value,
            "outcome": "approved" if approve else "rejected",
        },
    )
    if run.is_terminal:
        record_end(run)
    return run, approval


def cancel_run(agent: AgentServices, *, client_id: str, run_id: str) -> Run:
    """
    Raises:
        RunNotFoundError, RunNotCancellableError
    """
    run = agent.store.request_cancel(client_id, run_id)
    # Otherwise a worker has it, and ends it.
    if run.is_terminal:
        record_end(run)
    return run


def delete_run(agent: AgentServices, *, client_id: str, run_id: str) -> None:
    """
    Deletes a finished run with its evidence and report. The audit log
    keeps its rows: they say what was queried, not what came back.

    Raises:
        RunNotFoundError, RunNotFinishedError
    """
    agent.store.delete_run(client_id, run_id)
    logger.info("Run %s deleted by its client", run_id)
    metrics.agent_runs_deleted.add(1, {"reason": "request"})


def generate_report(
    agent: AgentServices, client_id: str, run_id: str, profile: Profile
) -> tuple[Report, bool]:
    """
    Another profile of a completed run's report, made from the stored one:
    no query, no model. Returns it and whether it is new.

    Raises:
        RunNotFoundError, ReportNotFoundError (the run hasn't completed).
    """
    store = agent.store
    try:
        return store.get_report(client_id, run_id, profile), False
    except ReportNotFoundError:
        full = store.get_report(client_id, run_id, Profile.ANALYST)
    return store.add_report(client_id, for_profile(full, profile, store.clock()))


READABLE_TABLES_QUERY = text(
    "SELECT n.nspname || '.' || c.relname FROM pg_class c "
    "JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname IN :schemas AND c.relkind IN ('r', 'v', 'm', 'p', 'f') "
    "AND has_table_privilege(c.oid, 'SELECT') ORDER BY 1"
).bindparams(bindparam("schemas", expanding=True))


def assert_agent_role_is_safe(engine: Engine, cfg: Settings) -> None:
    """
    The agent role holds run state only (invariant I-4): it must not be
    privileged, nor able to read business tables or the audit log, so a
    bug in the agent layer can't become a second path to the data.
    Refuses to start outside development; warns in it.

    Raises:
        UnsafeDatabaseRoleError
    """
    if engine.dialect.name != "postgresql":
        return
    enforce = cfg.env != DEVELOPMENT_ENV
    try:
        with engine.connect() as conn:
            flags = conn.execute(ROLE_PRIVILEGE_QUERY).one()
            readable = list(
                conn.execute(
                    READABLE_TABLES_QUERY,
                    {"schemas": [cfg.queryable_schema, cfg.audit_schema]},
                ).scalars()
            )
    except Exception as exc:
        if enforce:
            raise UnsafeDatabaseRoleError(
                "Could not verify the agent role's privileges"
            ) from exc
        logger.warning("Could not verify the agent role's privileges: %s", exc)
        return

    problems = [
        name
        for name, value in zip(
            ("SUPERUSER", "CREATEROLE", "CREATEDB", "BYPASSRLS"), flags, strict=True
        )
        if value
    ]
    if readable:
        problems.append(f"SELECT on {', '.join(readable)}")
    if not problems:
        return
    message = (
        "The agent database role must hold run state only, but has: "
        f"{'; '.join(problems)}. See example/agent_role.sql."
    )
    if enforce:
        raise UnsafeDatabaseRoleError(message)
    logger.warning("%s Allowed only because ENV=%s.", message, cfg.env)
