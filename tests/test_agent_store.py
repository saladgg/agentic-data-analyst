"""
The run model and the run store (agent backlog RUN-1 to RUN-3): the
transition table, client scoping, idempotency, leasing and lease-guarded
writes, on SQLite. tests/integration/test_agent_postgres.py repeats the
Postgres-specific parts (SKIP LOCKED, the roles).
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from agentic_data_analyst.agent.models import (
    ACTIVE,
    TERMINAL,
    TRANSITIONS,
    Caveat,
    Denominator,
    Finding,
    FindingKind,
    IllegalTransitionError,
    Metric,
    Plan,
    PlanStep,
    RunStatus,
    RunUsage,
    StepStatus,
    Undefined,
    Unit,
    check_transition,
    single_question_plan,
)
from agentic_data_analyst.agent.report.models import (
    ModelIds,
    NarrativeInfo,
    Profile,
    Report,
    ReportMetadata,
)
from agentic_data_analyst.agent.spend import Task
from agentic_data_analyst.agent.store import Analysis, NewRun, StaleRunError, aware
from agentic_data_analyst.core.errors import (
    IdempotencyConflictError,
    ReportNotFoundError,
    RunNotCancellableError,
    RunNotFoundError,
    TooManyActiveRunsError,
)
from sqlalchemy.exc import IntegrityError

OWNER = "worker-a"


def new(client="acme", objective="Revenue by country?", key=None, digest=None):
    return NewRun(
        client_id=client,
        objective=objective,
        as_of=date(2025, 12, 31),
        idempotency_key=key,
        request_hash=digest,
        trace_context={"traceparent": "x"},
    )


def submit(store, *args, max_active=10, **kwargs):
    run, _ = store.create_run(new(*args, **kwargs), max_active=max_active)
    return run


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("current", list(RunStatus))
@pytest.mark.parametrize("target", list(RunStatus))
def test_transition_table_is_enforced(current, target):
    if target in TRANSITIONS[current]:
        check_transition(current, target)
    else:
        with pytest.raises(IllegalTransitionError):
            check_transition(current, target)


def test_terminal_states_have_no_way_out_and_every_active_one_can_fail():
    assert all(not TRANSITIONS[s] for s in TERMINAL)
    assert all(
        {RunStatus.FAILED, RunStatus.CANCELLED} <= TRANSITIONS[s] for s in ACTIVE
    )


def test_plan_round_trips_through_json():
    plan = Plan((PlanStep("s1", "ask_data", {"question": "q"}),))

    assert Plan.from_json(plan.to_json()) == plan
    assert single_question_plan("q") == plan


def test_usage_tokens():
    assert RunUsage(input_tokens=3, output_tokens=4).tokens == 7


def test_aware_treats_naive_datetimes_as_utc():
    naive = datetime(2026, 1, 1, 12)
    utc = datetime(2026, 1, 1, 12, tzinfo=UTC)

    assert aware(naive) == naive.replace(tzinfo=UTC)
    assert aware(utc) is utc
    assert aware(None) is None


# ---------------------------------------------------------------------------
# Client side
# ---------------------------------------------------------------------------


def test_created_run_is_queued_with_an_event(store, clock):
    run = submit(store)

    assert run.status is RunStatus.QUEUED
    assert (run.created_at, run.as_of) == (clock.now, date(2025, 12, 31))
    assert run.usage == RunUsage() and run.plan is None
    assert run.trace_context == {"traceparent": "x"}
    (event,) = store.list_events("acme", run.id)
    assert (event.type, event.payload) == ("status", {"to": "queued"})


def test_reads_are_scoped_to_the_client(store):
    run = submit(store, client="acme")

    for read in (
        lambda: store.get_run("other", run.id),
        lambda: store.list_steps("other", run.id),
        lambda: store.list_events("other", run.id),
        lambda: store.request_cancel("other", run.id),
    ):
        with pytest.raises(RunNotFoundError):
            read()
    assert store.list_runs("other") == []
    assert store.get_run("acme", run.id).id == run.id


def test_list_runs_newest_first_with_a_status_filter(store, clock):
    first = submit(store)
    clock.advance(1)
    second = submit(store)
    store.request_cancel("acme", first.id)

    assert [r.id for r in store.list_runs("acme")] == [second.id, first.id]
    assert [r.id for r in store.list_runs("acme", status=RunStatus.CANCELLED)] == [
        first.id
    ]
    assert len(store.list_runs("acme", limit=1)) == 1


def test_idempotency_key_returns_the_original_run(store):
    run, created = store.create_run(new(key="k1", digest="h"), max_active=10)
    again, created_again = store.create_run(new(key="k1", digest="h"), max_active=10)

    assert created and not created_again
    assert again.id == run.id
    # Keys are per client.
    _, other_created = store.create_run(
        new("other", key="k1", digest="h"), max_active=10
    )
    assert other_created


def test_idempotency_key_with_another_body_is_refused(store):
    store.create_run(new(key="k1", digest="h1"), max_active=10)

    with pytest.raises(IdempotencyConflictError):
        store.create_run(new(key="k1", digest="h2"), max_active=10)


def test_concurrent_duplicate_key_returns_the_winner(store, monkeypatch):
    winner = submit(store, key="k1", digest="h")
    lookups = iter([None])  # the first lookup misses: the race
    real = store._by_idempotency_key
    monkeypatch.setattr(
        store,
        "_by_idempotency_key",
        lambda conn, n: next(lookups, real(conn, n)),
    )

    run, created = store.create_run(new(key="k1", digest="h"), max_active=10)

    assert (run.id, created) == (winner.id, False)


def test_integrity_error_without_a_winner_propagates(store, monkeypatch):
    submit(store, key="k1", digest="h")
    monkeypatch.setattr(store, "_by_idempotency_key", lambda conn, n: None)

    with pytest.raises(IntegrityError):
        store.create_run(new(key="k1", digest="h"), max_active=10)


def test_active_runs_are_capped_per_client(store):
    submit(store, max_active=2)
    submit(store, max_active=2)

    with pytest.raises(TooManyActiveRunsError):
        submit(store, max_active=2)
    submit(store, "other", max_active=2)  # another client is unaffected


def test_finished_runs_free_a_slot(store):
    run = submit(store, max_active=1)
    store.request_cancel("acme", run.id)

    submit(store, max_active=1)


def test_cancelling_an_unclaimed_queued_run_is_immediate(store, clock):
    run = submit(store)

    cancelled = store.request_cancel("acme", run.id)

    assert cancelled.status is RunStatus.CANCELLED
    assert cancelled.finished_at == cancelled.cancel_requested_at == clock.now
    assert store.list_events("acme", run.id)[-1].payload == {
        "from": "queued",
        "to": "cancelled",
    }
    with pytest.raises(RunNotCancellableError):
        store.request_cancel("acme", run.id)


def test_cancelling_a_claimed_run_is_a_request_recorded_once(store):
    run = store.claim(OWNER, run_id=submit(store).id)

    first = store.request_cancel("acme", run.id)
    second = store.request_cancel("acme", run.id)

    assert first.status is RunStatus.QUEUED and first.cancel_requested_at
    assert second.cancel_requested_at == first.cancel_requested_at
    types = [e.type for e in store.list_events("acme", run.id)]
    assert types.count("cancel_requested") == 1


def test_events_page_with_after_and_limit(store):
    run = store.claim(OWNER, run_id=submit(store).id)
    run = store.transition(run, RunStatus.PLANNING, OWNER)
    store.transition(run, RunStatus.EXECUTING, OWNER)

    events = store.list_events("acme", run.id)
    later = store.list_events("acme", run.id, after=events[0].id, limit=1)

    assert len(events) == 3
    assert [e.id for e in later] == [events[1].id]


# ---------------------------------------------------------------------------
# Runner side
# ---------------------------------------------------------------------------


def test_claim_takes_the_oldest_and_leases_it(store, clock):
    older = submit(store)
    clock.advance(1)
    submit(store)

    run = store.claim(OWNER)

    assert run.id == older.id
    assert run.lease_owner == OWNER
    assert run.lease_expires_at == clock.now + store.lease
    assert run.lease_expiries == 0


def test_claim_skips_held_runs_and_returns_none_when_nothing_is_free(store):
    submit(store)
    store.claim(OWNER)

    assert store.claim("worker-b") is None


def test_claim_by_id(store):
    submit(store)
    wanted = submit(store)

    assert store.claim(OWNER, run_id=wanted.id).id == wanted.id
    assert store.claim(OWNER, run_id=wanted.id) is None  # already held


def test_expired_lease_is_taken_over_and_counted(store, clock):
    submit(store)
    store.claim(OWNER)
    clock.advance(61)

    run = store.claim("worker-b")

    assert run.lease_owner == "worker-b"
    assert run.lease_expiries == 1


def test_released_runs_are_claimable_without_counting_an_expiry(store):
    run = store.claim(OWNER, run_id=submit(store).id)
    store.release(run, OWNER)

    again = store.claim("worker-b")

    assert again.id == run.id and again.lease_expiries == 0


def test_heartbeat_extends_only_a_held_lease(store, clock):
    run = store.claim(OWNER, run_id=submit(store).id)
    clock.advance(30)

    assert store.heartbeat(run, OWNER)
    assert store.reload(run).lease_expires_at == clock.now + store.lease
    assert not store.heartbeat(run, "worker-b")


def test_transitions_need_the_lease_and_the_expected_status(store, clock):
    run = store.claim(OWNER, run_id=submit(store).id)

    with pytest.raises(StaleRunError):
        store.transition(run, RunStatus.PLANNING, "worker-b")
    planning = store.transition(run, RunStatus.PLANNING, OWNER)
    assert planning.started_at == clock.now
    with pytest.raises(StaleRunError):  # `run` still says queued
        store.transition(run, RunStatus.PLANNING, OWNER)
    with pytest.raises(IllegalTransitionError):
        store.transition(planning, RunStatus.COMPLETED, OWNER)


def test_terminal_transition_records_the_error_and_drops_the_lease(store):
    run = store.claim(OWNER, run_id=submit(store).id)

    failed = store.transition(
        run, RunStatus.FAILED, OWNER, error_code="internal", error_message="boom"
    )

    assert (failed.error_code, failed.error_message) == ("internal", "boom")
    assert failed.lease_owner is None and failed.finished_at is not None
    assert store.list_events("acme", run.id)[-1].payload["error_code"] == "internal"


def test_steps_and_usage(store):
    run = store.claim(OWNER, run_id=submit(store).id)
    plan = single_question_plan("q")
    run = store.save_plan(run, plan, OWNER)
    step = plan.steps[0]

    store.start_step(run, step, 0, OWNER)
    store.finish_step(
        run,
        step,
        OWNER,
        status=StepStatus.FAILED,
        input_tokens=5,
        output_tokens=1,
        error_code="query_failed",
        error_message="no",
    )
    store.start_step(run, step, 0, OWNER)  # a retry replaces the row
    run = store.finish_step(
        run,
        step,
        OWNER,
        status=StepStatus.COMPLETED,
        input_tokens=10,
        output_tokens=2,
        output={"row_count": 0},
    )

    assert run.plan == plan
    assert run.usage == RunUsage(15, 3, ask_data_calls=2, steps_completed=1)
    (row,) = store.list_steps("acme", run.id)
    assert (row.status, row.output, row.input_tokens) == (
        StepStatus.COMPLETED,
        {"row_count": 0},
        10,
    )
    assert store.completed_step_ids(run) == {"s1"}
    types = [e.type for e in store.list_events("acme", run.id)]
    assert types == [
        "status",
        "plan",
        "step_started",
        "step_finished",
        "step_started",
        "step_finished",
    ]


def test_writes_without_the_lease_are_refused(store):
    run = store.claim(OWNER, run_id=submit(store).id)
    step = single_question_plan("q").steps[0]

    with pytest.raises(StaleRunError):
        store.save_plan(run, single_question_plan("q"), "worker-b")
    with pytest.raises(StaleRunError):
        store.start_step(run, step, 0, "worker-b")


# ---------------------------------------------------------------------------
# Plans and evidence (agent backlog PLAN-4, EVD-1)
# ---------------------------------------------------------------------------


def make_evidence(run, step_id="s1", size=100, **overrides):
    from agentic_data_analyst.agent.models import Column, Evidence

    values = {
        "id": f"00000000-0000-0000-0000-{size:012d}",
        "run_id": run.id,
        "client_id": run.client_id,
        "step_id": step_id,
        "question": "Revenue per month?",
        "sql": "SELECT 1",
        "assumptions": ("a",),
        "columns": (Column("month", "text"), Column("revenue", "number")),
        "rows": ({"month": "2025-07", "revenue": "1.50"},),
        "row_count": 1,
        "truncated": False,
        "source": "llm",
        "executed_at": datetime(2025, 12, 1, tzinfo=UTC),
        "scope_fingerprint": "scope",
        "context_fingerprint": "context",
        "sql_model": "model-x",
        "size_bytes": size,
        "created_at": datetime(2025, 12, 1, tzinfo=UTC),
        "roles": {"period": "month", "measure": "revenue"},
    }
    values.update(overrides)
    return Evidence(**values)


def make_metric(run, evidence, **overrides):
    values = {
        "id": "s2m1",
        "run_id": run.id,
        "client_id": run.client_id,
        "step_id": "s2",
        "op": "total",
        "name": "total",
        "measure": "revenue",
        "unit": Unit.MEASURE,
        "evidence_ids": (evidence.id,),
        "created_at": datetime(2025, 12, 1, tzinfo=UTC),
        "value": Decimal("0.10"),
        "caveats": (Caveat("missing_periods", "No April."),),
    }
    values.update(overrides)
    return Metric(**values)


def make_finding(run, evidence, **overrides):
    values = {
        "id": "f1",
        "run_id": run.id,
        "client_id": run.client_id,
        "kind": FindingKind.OBSERVATION,
        "topic": "total",
        "measure": "revenue",
        "metric_ids": ("s2m1",),
        "evidence_ids": (evidence.id,),
        "created_at": datetime(2025, 12, 1, tzinfo=UTC),
        "validated": True,
        "caveats": (Caveat("missing_periods", "No April."),),
    }
    values.update(overrides)
    return Finding(**values)


def analyse(store, run, *findings):
    """Ends a run in planning with these findings."""
    for status in (RunStatus.EXECUTING, RunStatus.ANALYSING):
        run = store.transition(run, status, OWNER)
    checks = [{"check": "recompute", "outcome": "ok", "details": []}]
    run = store.transition(
        run, RunStatus.REPORTING, OWNER, analysis=Analysis(findings, checks)
    )
    return store.transition(run, RunStatus.COMPLETED, OWNER)


def test_metrics_and_findings_round_trip(store):
    run = planning(store)
    evidence = make_evidence(run)
    total = make_metric(run, evidence)
    change = make_metric(
        run,
        evidence,
        id="s2m2",
        name="pct_change",
        unit=Unit.PERCENT,
        value=None,
        undefined=Undefined.ZERO_DENOMINATOR,
        segment="Kenya",
        period="2025-12",
        comparison_period="2025-07",
        denominator=Denominator("revenue in 2025-07", Decimal("0.00")),
        source_metric_id="s1m1",
        params={"rank": 1},
        caveats=(),
    )

    store.add_metrics(run, OWNER, (total, change))
    store.add_metrics(run, OWNER, (total, change))  # a step retried after a crash
    finding = make_finding(run, evidence)
    run = analyse(store, run, finding)

    assert store.list_metrics("acme", run.id) == [total, change]
    assert str(store.run_metrics(run)[0].value) == "0.10"  # exact
    assert store.list_findings("acme", run.id) == [finding]
    (event,) = (e for e in store.list_events("acme", run.id) if e.type == "validation")
    assert event.payload["findings"] == 1
    for read in (store.list_metrics, store.list_findings):
        with pytest.raises(RunNotFoundError):
            read("intruder", run.id)


def test_metrics_need_the_lease(store):
    run = planning(store)
    with pytest.raises(StaleRunError):
        store.add_metrics(run, "worker-b", (make_metric(run, make_evidence(run)),))


def test_a_lost_lease_stores_no_findings(store):
    run = planning(store)
    for status in (RunStatus.EXECUTING, RunStatus.ANALYSING):
        run = store.transition(run, status, OWNER)
    finding = make_finding(run, make_evidence(run))

    with pytest.raises(StaleRunError):
        store.transition(
            run, RunStatus.REPORTING, "worker-b", analysis=Analysis((finding,), [])
        )

    assert store.list_findings("acme", run.id) == []


def make_report(run, profile=Profile.ANALYST, **overrides):
    """The smallest report there is: the store doesn't look inside."""
    values = {
        "run_id": run.id,
        "client_id": run.client_id,
        "objective": run.objective,
        "profile": profile,
        "renderer_version": 1,
        "as_of": run.as_of,
        "generated_at": datetime(2026, 1, 1, tzinfo=UTC),
        "narrative": NarrativeInfo(source="template", fallback_reason="rejected"),
        "models": ModelIds(plan="m"),
        "evidence": (),
        **overrides,
    }
    return Report(metadata=ReportMetadata(**values), sections=())


def reporting(store):
    run = planning(store)
    for status in (RunStatus.EXECUTING, RunStatus.ANALYSING, RunStatus.REPORTING):
        run = store.transition(run, status, OWNER)
    return run


def test_a_run_completes_with_its_report(store):
    run = reporting(store)
    report = make_report(run)

    with pytest.raises(StaleRunError):
        store.transition(run, RunStatus.COMPLETED, "worker-b", report=report)
    with pytest.raises(ReportNotFoundError):
        store.get_report("acme", run.id, Profile.ANALYST)

    store.transition(run, RunStatus.COMPLETED, OWNER, report=report)

    assert store.get_report("acme", run.id, Profile.ANALYST) == report
    with pytest.raises(ReportNotFoundError):
        store.get_report("acme", run.id, Profile.EXECUTIVE)
    with pytest.raises(RunNotFoundError):
        store.get_report("intruder", run.id, Profile.ANALYST)
    (event,) = (e for e in store.list_events("acme", run.id) if e.type == "report")
    assert event.payload["narrative"] == "template"
    assert event.payload["fallback_reason"] == "rejected"


def test_the_first_report_of_a_profile_stays(store):
    """Reports are insert-only: two requests at once get the same one."""
    run = reporting(store)
    first = make_report(run, Profile.EXECUTIVE)
    later = make_report(
        run, Profile.EXECUTIVE, generated_at=datetime(2026, 2, 1, tzinfo=UTC)
    )

    assert store.add_report("acme", first) == (first, True)
    assert store.add_report("acme", later) == (first, False)


def planning(store):
    run = store.claim(OWNER, run_id=submit(store).id)
    return store.transition(run, RunStatus.PLANNING, OWNER)


def test_plans_are_versioned_with_reasons_and_their_cost(store):
    run = planning(store)

    run = store.save_plan(run, single_question_plan("q"), OWNER, input_tokens=7)
    second = Plan((PlanStep("s2", "ask_data", {"question": "q2"}, ("s1",)),))
    run = store.save_plan(
        run, second, OWNER, reason="s1 failed", input_tokens=3, output_tokens=2
    )

    assert run.plan_version == 2 and run.replans == 1 and run.plan == second
    assert (run.usage.input_tokens, run.usage.output_tokens) == (10, 2)
    first, latest = store.list_plans("acme", run.id)
    assert (first.version, first.reason) == (1, None)
    assert (latest.version, latest.reason, latest.plan) == (2, "s1 failed", second)
    payloads = [
        e.payload for e in store.list_events("acme", run.id) if e.type == "plan"
    ]
    assert payloads[1] == {
        "version": 2,
        "steps": [{"id": "s2", "tool": "ask_data"}],
        "input_tokens": 3,
        "output_tokens": 2,
    }
    limited = store.save_plan(run, Plan((), limitation="none"), OWNER)
    assert limited.plan.limitation == "none"
    assert store.list_events("acme", run.id)[-1].payload["limitation"] is True


def test_usage_outside_a_step_is_charged(store):
    run = planning(store)

    run = store.add_usage(run, OWNER, Task.PLAN, input_tokens=4, output_tokens=1)

    assert store.reload(run).usage.tokens == 5


def test_evidence_is_stored_and_listed_without_rows(store):
    run = planning(store)
    evidence = make_evidence(run)

    assert store.add_evidence(run, OWNER, evidence, max_run_bytes=1000)

    (listed,) = store.list_evidence("acme", run.id)
    assert listed.rows == () and listed.roles == evidence.roles
    assert store.get_evidence("acme", run.id, evidence.id) == evidence
    assert store.run_evidence(run) == [evidence]


def test_evidence_past_the_run_cap_is_refused(store):
    run = planning(store)

    assert store.add_evidence(
        run, OWNER, make_evidence(run, size=600), max_run_bytes=1000
    )
    assert not store.add_evidence(
        run, OWNER, make_evidence(run, size=500), max_run_bytes=1000
    )
    assert len(store.list_evidence("acme", run.id)) == 1


def test_evidence_needs_the_lease(store):
    run = planning(store)

    with pytest.raises(StaleRunError):
        store.add_evidence(run, "worker-b", make_evidence(run), max_run_bytes=1000)


def test_evidence_and_plans_are_scoped_to_the_client(store):
    from agentic_data_analyst.core.errors import EvidenceNotFoundError

    run = planning(store)
    evidence = make_evidence(run)
    store.add_evidence(run, OWNER, evidence, max_run_bytes=1000)

    for read in (
        lambda: store.list_plans("intruder", run.id),
        lambda: store.list_evidence("intruder", run.id),
        lambda: store.get_evidence("intruder", run.id, evidence.id),
    ):
        with pytest.raises(RunNotFoundError):
            read()
    with pytest.raises(EvidenceNotFoundError):
        store.get_evidence("acme", run.id, "00000000-0000-0000-0000-000000000000")
    other = store.claim(OWNER, run_id=submit(store).id)
    with pytest.raises(EvidenceNotFoundError):  # another run of the same client
        store.get_evidence("acme", other.id, evidence.id)


def test_failed_steps_are_listed_for_replanning(store):
    run = planning(store)
    run = store.save_plan(run, single_question_plan("q"), OWNER)
    run = store.transition(run, RunStatus.EXECUTING, OWNER)
    step = run.plan.steps[0]
    store.start_step(run, step, 0, OWNER)
    store.finish_step(
        run,
        step,
        OWNER,
        status=StepStatus.FAILED,
        input_tokens=0,
        output_tokens=0,
        error_code="query_failed",
        error_message="no",
    )

    (failed,) = store.failed_steps(run)

    assert (failed.step_id, failed.error_code) == ("s1", "query_failed")


@pytest.mark.parametrize("table", ["plans", "evidence", "metrics", "findings"])
def test_what_a_run_found_is_insert_only(store, table):
    from sqlalchemy import delete, update

    run = planning(store)
    run = store.save_plan(run, single_question_plan("q"), OWNER)
    evidence = make_evidence(run)
    store.add_evidence(run, OWNER, evidence, max_run_bytes=1000)
    store.add_metrics(run, OWNER, (make_metric(run, evidence),))
    analyse(store, run, make_finding(run, evidence))
    target = getattr(store.tables, table)

    for statement in (
        update(target).values(client_id="intruder"),
        delete(target),
    ):
        with (
            pytest.raises(Exception, match="insert-only"),
            store.engine.begin() as conn,
        ):
            conn.execute(statement)
