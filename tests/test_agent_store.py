"""
The run model and the run store (agent backlog RUN-1 to RUN-3): the
transition table, client scoping, idempotency, leasing and lease-guarded
writes, on SQLite. tests/integration/test_agent_postgres.py repeats the
Postgres-specific parts (SKIP LOCKED, the roles).
"""

from datetime import UTC, date, datetime

import pytest
from ai_bi_analytics.agent.models import (
    ACTIVE,
    TERMINAL,
    TRANSITIONS,
    IllegalTransitionError,
    Plan,
    PlanStep,
    RunStatus,
    RunUsage,
    StepStatus,
    check_transition,
    single_question_plan,
)
from ai_bi_analytics.agent.store import NewRun, StaleRunError, aware
from ai_bi_analytics.core.errors import (
    IdempotencyConflictError,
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
