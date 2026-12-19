# Agentic Data Analyst — Backlog

Execution checklist for
[`02_agentic_data_analyst.md`](02_agentic_data_analyst.md). The IDs match
that file. Gaps (G-*), decisions (D-*) and invariants (I-*) are defined
there. Ship order is phase order. Each phase is **one PR and one
release**, behind `AGENT_ENABLED` (D-10). Effort: S ≤ ½ day, M ≤ 2 days,
L > 2 days.

> **Status (2026-12-18):** All phases done. Phases 0 to 7 released
> (v1.5.0 to v1.10.0); Phase 8 (the rename, README and 2.0.0) on
> `feat/agentic-data-analyst`.
> **Three things need a funded OpenAI account** (design doc §9): BASE-1's
> live-model numbers; any live evaluation of the planner and the narrator,
> including the first human narrative review and whether a real model asks
> when it should (HITL-1); and real values for EVAL-4's thresholds.
> Supersedes the root-level `agentic_data_analyst_todos.md` draft (mapped
> in §2 of the design doc; deleted in Phase 8).
>
> **Every phase PR, in addition to its items:**
> - keeps `make check` green, including **100% line and branch
>   coverage**;
> - adds or extends eval cases for what it ships (no "evals later");
> - adds integration tests under `tests/integration/` for anything that is
>   Postgres-only;
> - updates `docs/architecture.md` and `.env.example` for new settings and
>   flows;
> - ticks its boxes here and updates this status stamp.

---

## Phase 0 — Baseline, decisions, data 🟢 (S–M) → docs-only PR + seed PR

- [ ] **BASE-1 — Record the baseline.** (S) — *§9 of the design doc*
  - [x] On `379643a` (v1.4.0): `make check`, `make eval-replay` and the
    Postgres integration tests all pass. Test count, coverage, eval
    accuracy and wall times are recorded. `make eval` (live) is blocked:
    `429 insufficient_quota`.
  - [ ] **Open:** record p50 latency and tokens per question for the 14
    golden cases from one live run. This is the single-question baseline
    that EVAL-4 compares against. It needs a funded key, and the timing
    wrapper method is described in §9.
  - [x] Add a "Baseline" section to the design doc with the numbers (§9).
    It also records a finding from the failed live run: G-15, retried
    quota errors, which feeds RELY-1.
- [x] **BASE-2 — Land the decisions.** (S)
  - [x] Moved D-1 to D-12 into `docs/architecture.md` as `Decision:`
    sections in the PERF-2 format. The design doc's §5 is now an index
    that points there, so the decision text has a single source.
  - [x] "Agent layer (planned)" section in the architecture doc, with the
    run flow and the state diagram.
- [x] **BASE-3 — Extend the eval shop so it can tell a trend story.** (M) (G-7)
  - [x] `evals/dataset.py`: the 16 hand-written orders are kept, and a
    deterministic generator adds the rest: **128 orders** over **Jan–Dec
    2025**, with every country present every month. The planted story:
    Uganda declines every month from Jul to Dec (5 190 to 865, −83.3 %),
    Tanzania declines less, Kenya grows, and Home grows the most (+900 %).
    Tanzania has no completed order in April (the planted gap). Six
    cancelled or pending decoys would reverse the findings if a query
    forgot the status filter.
  - [x] All 14 existing golden cases still pass on SQLite and Postgres
    with the **unchanged** `replay.toml`, so no recorded answer needed
    editing. Hassan Ali and the Cookbook still never appear, and the top
    customer and product have no ties.
  - [x] Known answers: `evals/facts.toml` (portable reference queries:
    revenue per country per month, the largest H2 decline, the top H2
    growth category) and `evals/facts.py` (`load_facts`, `compute`).
    `tests/test_evals.py` checks the story through the facts *and*
    against an independent Python computation from the dataset
    constants, plus the decoys. `tests/integration/test_eval_postgres.py`
    runs the facts on Postgres 18. Documented in `evals/README.md`.

**Exit:** the baseline numbers are recorded, the decisions are in
`architecture.md`, and the seed supports the milestone question with a
known answer.

---

## Phase 1 — Run foundation 🟠 (L) → `feat(agent): durable analysis runs`

Goal: `POST /api/v1/runs` with an objective is answered asynchronously by
a durable, cancellable, budgeted, audited run. The "plan" in this phase is
fixed, `[ask_data(objective)]`, so the whole lifecycle is proven before
any LLM planning exists.

- [x] **RUN-1 — Domain models and state machine.** (M)
  - [x] `agent/models.py`: `Run`, `RunStatus`, `Step`, `StepStatus`,
    `RunUsage`, `RunErrorCode`, `Plan`/`PlanStep`, `RunEvent`. The request
    body is `schemas/runs.py` `AnalysisRequest` (objective, `as_of`).
    *Deviation:* `profile` and `plan_approval` arrive with the phases that
    use them (Phase 5), and so do the `awaiting_*` states. This phase has
    the six it can reach: queued, planning, executing, completed, failed,
    cancelled.
  - [x] The transition table is a static mapping (`TRANSITIONS`).
    `check_transition` raises `IllegalTransitionError`. A table-driven
    test covers all 36 pairs.
  - [x] Objective validation shares `clean_user_text` with `QueryRequest`
    (same messages), bounded by `AGENT_MAX_OBJECTIVE_LENGTH`.
- [x] **RUN-2 — State store: schema, role, migrations.** (L) (G-1, D-3)
  - [x] Alembic in `ai_bi_analytics/agent/migrations/` (next to the code
    it migrates, not top-level), configured for the `agent` schema, or
    none on SQLite. `0001_runs`: `runs`, `steps`, `run_events`, each
    with `client_id NOT NULL`. The other tables come in their phases.
    `python -m ai_bi_analytics.agent.migrate upgrade|downgrade|current`.
  - [x] `example/agent_role.sql` (idempotent, psql variables):
    `ai_bi_agent` gets SELECT, INSERT and UPDATE on `agent.*` only, with
    **no DELETE**. It has explicit `REVOKE`s on `public` and `audit`, and
    the read-only role is revoked from `agent`. Because there is no
    DELETE, a retried step resets its row in place: the Postgres
    integration test caught the first version deleting it.
  - [x] `example/initdb/30_agent_role.sh`, a `migrate` one-shot compose
    service (as the owner; the API and worker wait for it), and
    `make migrate`.
  - [x] `AGENT_DATABASE_URL` (required when `AGENT_ENABLED`). The agent
    engine and services are built in `resources.py` only when enabled,
    and `Resources.close` stops and disposes them.
  - [x] `agent/store.py` `RunStore`, SQLAlchemy Core, runs on SQLite and
    Postgres. Every read takes `client_id`, and there is no unscoped
    getter (I-3). Runner-side writes take the lease owner instead.
  - [x] Role check `assert_agent_role_is_safe` (in `agent/service.py`,
    mirroring `assert_database_role_is_safe`), run at API startup and in
    the worker. Outside development it refuses to boot when the role can
    SELECT a business table or `audit.query_log`, or has a dangerous
    attribute (I-4). `check_agent_settings` refuses inline execution
    outside development.
  - [x] Integration tests on Postgres 18: role privileges both ways (the
    agent role can't read `public` or `audit`, or create tables; the
    query role can't read `agent`; the owner is flagged), and migrations
    match the store's tables (`compare_metadata`). Downgrade is
    unit-tested on SQLite.
- [x] **RUN-3 — Worker and leasing.** (L) (D-4, G-11)
  - [x] Leasing lives in `RunStore` (`claim`, `heartbeat`, `release`)
    rather than a separate `leasing.py`. `claim` picks the oldest run that
    is queued or active with an expired lease, with
    `FOR UPDATE SKIP LOCKED`, then a conditional UPDATE. An expired lease
    counts in `lease_expiries`, and the run fails `worker_lost` after
    `AGENT_MAX_ATTEMPTS`. SKIP LOCKED has an integration test (a row locked
    by another transaction is skipped).
  - [x] `agent/worker.py`: up to `AGENT_WORKER_CONCURRENCY` runs at once,
    a heartbeat thread per run (every lease/3), and graceful SIGTERM: the
    run stops before its next step and is released, with the lease
    dropped. Liveness file (`AGENT_WORKER_LIVENESS_FILE`) for the compose
    healthcheck. `python -m ai_bi_analytics.agent.worker`,
    `make run_worker`.
  - [x] `AGENT_EXECUTION=inline|worker`. Inline runs the runner in a
    FastAPI background task, for dev and tests.
  - [x] Compose `worker` service from the same image. With
    `AGENT_ENABLED=false` (the compose default too) it exits 0 and
    `restart: on-failure` leaves it down. Verified on the live stack.
  - [x] Resume: steps already `completed` are skipped, and a stored plan
    is reused. Unit-tested. The worker-kill end-to-end check is RELY-3.
- [x] **RUN-4 — Run budget and limits.** (M) (G-6, D-8, I-5)
  - [x] `agent/budget.py` `RunBudget` (`AGENT_MAX_STEPS`,
    `AGENT_MAX_ASK_DATA_CALLS`, `AGENT_MAX_RUN_TOKENS`,
    `AGENT_MAX_RUN_SECONDS`), from `Settings` only. Usage is persisted on
    the run row with each step. The step cap is checked before each step.
    Tokens and the deadline are checked before each step **and before each
    LLM call**, via `GuardedProvider`, which wraps the provider for that
    step. *Deviation:* this raises `RunStoppedError` and the run fails with
    `budget_exhausted` or `deadline_exceeded`, so it is not confused with
    the daily `BudgetExceededError`.
  - [x] `GuardedProvider` sums every call's usage, NL→SQL and
    self-correction included, and charges it to the step even when the
    step fails.
  - [x] The daily `SpendBudget` still applies, untouched.
  - [x] At submission: the active-runs cap
    (`AGENT_MAX_ACTIVE_RUNS_PER_CLIENT`, 429 `too_many_active_runs`) and
    the daily-budget pre-check (429 `budget_exceeded`).
  - [x] Wall-clock deadline from `started_at`. Passing the remaining time
    to tools comes with the tool protocol (TOOL-1).
- [x] **RUN-5 — Run context, audit correlation, telemetry.** (M) (G-2, G-10)
  - [x] `bind_run(run_id, step_id)` in `core/request_context.py` (next to
    the request id it sets, rather than a new `agent/context.py`). It sets
    the request id to `run:<id>`, and log records gain `run_id` and
    `step_id`.
  - [x] `audit.query_log` gains `run_id varchar(36)` and
    `step_id varchar(16)`, plus a partial index. The script stays
    idempotent and the column-name test is updated. Run calls are
    `endpoint = 'agent'`. Verified on the live stack.
  - [x] Spans: `agent.run` (linked to the submitting request's trace via
    the stored `traceparent`), then `agent.step` per step. The pipeline's
    `query.*` spans nest under it.
  - [x] Metrics: `aibi.agent.runs{status}`, `aibi.agent.run.duration`,
    `aibi.agent.steps{tool,outcome}`, `aibi.agent.run.tokens`.
- [x] **RUN-6 — Errors and cancellation.** (M) (I-7)
  - [x] `RunNotFoundError` (404), `RunNotCancellableError` (409),
    `TooManyActiveRunsError` (429), `IdempotencyConflictError` (422),
    and `RunStoppedError`. Stored codes: `budget_exhausted`,
    `deadline_exceeded`, `tool_failed`, `worker_lost` and `internal`
    (`plan_invalid` arrives with the planner). Messages are client-safe:
    `tool_failed` carries the tool's public message (e.g. "Unknown table
    'x'"). Unexpected errors are logged and stored as "The run failed
    unexpectedly."
  - [x] Cancelling a queued, unclaimed run is immediate. Otherwise
    `cancel_requested_at` is set, and the runner checks it before every
    step and every LLM call. Test: cancel inside the first LLM call of a
    step that would self-correct. The second call is never made (I-7).
- [x] **RUN-7 — Run API.** (M)
  - [x] `api/routes/runs.py`, mounted only when `AGENT_ENABLED`:
    `POST /runs` (202 + `Location`), `GET /runs/{id}`,
    `GET /runs/{id}/steps`, `GET /runs/{id}/events?after=&limit=` (the
    cursor is the event id, `next_after` in the body),
    `POST /runs/{id}/cancel`, `GET /runs?status=&limit=`.
  - [x] `Idempotency-Key`: unique per `(client_id, key)`, with a hash of
    the body. A replay returns the original run as 200 with
    `Idempotent-Replayed: true`, and a different body gets 422. A
    concurrent duplicate falls back to the winner.
  - [x] Same auth, error shape, security headers and OpenAPI error docs.
    *Deviation:* only the writes (`POST /runs`, cancel) count against the
    rate limit, so polling doesn't use up a client's query allowance.
  - [x] Cross-client tests for every route: 404 `run_not_found`, and the
    id is not echoed (I-3).
- [x] **RUN-8 — The walking-skeleton `ask_data`.** (S)
  - [x] `RunRunner._ask_data`: `pipeline.run(objective, explain=False)` in
    an audited session, with the response (minus prose and cursor) stored
    on the step. Replaced by TOOL-3 in Phase 2.
  - [x] End-to-end tests, inline mode, FakeProvider: submit → poll →
    `completed`, with steps and events, plus an audit row carrying the
    run id, the step id and `request_id = run:<id>`. Also run once against
    the live compose stack (worker mode). With the OpenAI account out of
    quota, that run failed cleanly as `tool_failed`/`llm_unavailable`.

**Exit:** with `AGENT_ENABLED=true`, a run is persisted, leased, executed,
audited (`run_id` in `query_log`), budgeted, cancellable and resumable
after a worker kill. With it off, nothing changes (the existing test
suite passes untouched).

---

## Phase 2 — Tools, evidence, planner 🟠 (L) → `feat(agent): planned multi-step investigations`

- [x] **TOOL-1 — Tool contract and registry.** (M)
  - [x] The `Tool` protocol (§6.4), in `agent/tools/base.py`. The
    registry rejects any tool whose `side_effects != "none"`, and
    duplicate names. The planner's tool catalogue (names, descriptions,
    input JSON schemas with references inlined) is generated from the
    registry.
  - [x] A contract test suite parametrised over every registered tool:
    typed input and output models, inputs closed (`extra=forbid`, no SQL
    field), a bounded timeout. Errors stay in the closed set
    (`ToolErrorCode`, `tool_error`), and the timeout is honoured
    (`ToolContext.check_time`, tested through the runner). "No
    module-level clients" is the I-1 scan: tools get everything from
    `ToolContext`.
- [x] **TOOL-2 — `describe_scope`.** (S)
  - [x] Returns the client's narrowed `QueryScope.description` plus the
    `SemanticContext` glossary, through a new public
    `QueryPipeline.scope(db, client_id)` (the private `_scope` is gone).
  - [x] Test: a client with a narrowed policy never sees hidden tables,
    columns or sampled values (the `test_access_policy.py` scope).
- [x] **TOOL-3 — `ask_data`.** (M) (D-2, G-3, G-5)
  - [x] Input: `question`, `expects` (column roles). It calls
    `pipeline.run(..., explain=False, record=record)` in an audited
    session. Its tokens reach the run budget through `GuardedProvider`,
    which every LLM call of the step goes through.
  - [x] It never accepts SQL. A test asserts that no tool's input model
    has a SQL field. I-1 is checked by an import and AST scan of
    `agent/tools/`, `planner.py` and `summary.py`: no SQLAlchemy (except
    the session type and driver errors in `base.py`), no executor or
    guard, no `.execute(` or `text(`.
  - [x] Maps pipeline errors to tool errors (§6.4). `query_too_expensive`,
    `unsafe_sql`, `query_failed` and `contract_mismatch` are reported to
    the planner for a re-plan, not retried blindly.
- [x] **TOOL-4 — Result contract check.** (M)
  - [x] Deterministically maps result columns to the expected roles
    (`agent/tools/contract.py`): a `period` column holds dates, months,
    days, quarters or (for a "year" hint) year numbers; `measure` is
    numeric; `segment` is text. No duplicate `(period, segment)` pairs; a
    measure on its own must be one value. A name matching the hint
    decides between candidates. An empty result fits (nothing matched is
    an answer); a truncated one never does.
  - [x] On a mismatch: one retry where the question is rephrased with
    the mismatch appended, then `contract_mismatch`.
  - [x] Unit tests over hand-built result shapes: wrong types, missing
    role, ambiguous columns, duplicate keys, truncated result.
- [x] **EVD-1 — Evidence store.** (M) (§6.5, G-14)
  - [x] `agent.evidence` (migration `0002_plans_evidence`) holds
    immutable rows. *Deviation:* immutability is a trigger that refuses
    UPDATE and DELETE (Postgres and SQLite), on top of the role having no
    DELETE: the role's default privileges include UPDATE on the whole
    schema. RELY-4's purge will need to drop or bypass the trigger. The
    per-run byte cap (`AGENT_MAX_EVIDENCE_BYTES`) is enforced at write;
    passing it fails the run `budget_exhausted`.
  - [x] Each row records the SQL that ran (post-row-filter canonical),
    assumptions, `truncated`, `source`, `executed_at`, scope and context
    fingerprints, `sql_model`, the columns with their types, and the
    roles the contract assigned.
- [x] **EVD-2 — Cache provenance.** (S) (G-4)
  - [x] `CachedAnswer` gains `executed_at` (and `sql_model`). Entries
    without it are treated as misses, the same way the existing shape
    guard does.
  - [x] `QueryResponse` gains optional `source` (`llm`, `cache` or
    `page`) and `executed_at`, which are additive and harmless to
    existing clients. Evidence copies them.
- [x] **EVD-3 — Bounded summaries for the model.** (S)
  - [x] `agent/summary.py`: columns and types, roles, row count,
    truncated flag, the first and last k rows, and per-numeric-column
    min/max/sum computed with `Decimal`. Always wrapped in
    `untrusted_block` (I-8). Capped at `AGENT_SUMMARY_MAX_CHARS`: the
    rows shrink first, then the text is cut. Failed steps get a
    `<failed_step>` summary for the re-plan.
- [x] **PLAN-1 — Planner prompt and task.** (M) (D-1, D-7)
  - [x] `LLMClient.plan()` with `LLM_PLAN_MODEL` and
    `LLM_PLAN_MAX_TOKENS`. The system rules are a static constant.
    Untrusted blocks hold the objective, `as_of`, the scope description,
    glossary, tool catalogue and (on a re-plan) evidence summaries plus
    the failures.
  - [x] The prompt rules: aggregate in SQL, one question per step, name
    the expected roles, state assumptions, and resolve `as_of`-relative
    periods to explicit dates. An objective that asks to ignore the rules
    gets no steps and a limitation.
- [x] **PLAN-2 — Plan schema.** (S) (G-8)
  - [x] `Plan` (a dataclass, like the other run models) plus a
    hand-written JSON schema that satisfies strict structured-output
    rules. A test checks the schema against those rules, so a schema edit
    can't break the live provider silently.
  - [x] A tolerant parser in the style of `parse_sql_response`: bounded
    string lengths and list sizes, unknown keys dropped.
- [x] **PLAN-3 — Deterministic plan validation.** (M)
  - [x] The checks in §6.3. Every problem is reported at once. One
    re-prompt with the validator's message, then `plan_invalid`. The
    planner's own tokens count against the run (and against the plan's
    estimate).
  - [x] Table-driven rejection tests: unknown tool, invalid input, a
    cycle, a dangling reference, duplicate or reused ids, too many steps
    or `ask_data` calls, and a token estimate over what's left.
    *Deviation:* "a type mismatch between steps" moves to Phase 3. No
    step consumes another's output until `compute` exists.
- [x] **PLAN-4 — Executor and bounded re-planning.** (M)
  - [x] Steps run in topological order (plan order where it can),
    sequentially. Each step's output and evidence are persisted before
    the next starts.
  - [x] Re-plan triggers: `contract_mismatch` after its retry,
    `query_failed`, `unsafe_sql` or `query_too_expensive` from
    `ask_data`. Up to `AGENT_MAX_REPLANS` re-plans, then `tool_failed`.
    The completed steps' evidence is kept and shown to the planner as
    summaries; re-planned steps are renumbered past every earlier id and
    may depend on completed steps. Each plan version is stored with the
    failure that caused it. A run resumed in `replanning` doesn't plan
    twice.
  - [x] "The data can't answer this": the planner may return an empty plan
    with a `limitation`. The run then completes with that limitation
    (`RunResponse.limitation`). This is a valid outcome, not a failure.
- [x] **RUN-9 — Plan and evidence endpoints.** (S)
  - [x] `GET /runs/{id}/plan` (current plan and superseded plans, with
    reasons), `GET /runs/{id}/evidence` (metadata), and
    `GET /runs/{id}/evidence/{eid}` (rows), all scoped to the client.
    `RunResponse` gains `plan_version` and `limitation`; plan steps show
    `depends_on`.
- [x] **EVAL-1 — Agent replay harness.** (M) (G-13)
  - [x] `evals/agent_cases.toml`: objective, `as_of`, the expected
    status, re-plans, limitation and evidence (roles, and rows against a
    reference query or a `facts.toml` fact). Findings come with Phase 3.
  - [x] Replay keyed by task (`evals/agent_run.py`): `plan` answers by
    case, `sql` answers by normalised sub-question (its first line, so a
    contract retry takes the next answer). The provider dispatches on the
    `ResponseFormat` name. `narrate` arrives with Phase 4.
  - [x] CI runs the agent replay cases on Postgres (must be 100%;
    `make eval-agent-replay`, also in `make test-postgres` and the push
    hook). Nightly runs them live after the golden set (`make eval-agent`,
    60% floor). Not yet run live: the OpenAI account is out of quota.
  - [x] Cases this phase: two- and three-step investigations, a
    contract-mismatch-then-rephrase case, a re-plan after `query_failed`,
    and an objective the data can't answer.

**Exit:** a broad objective produces a stored, visible, validated plan.
Each `ask_data` step leaves contract-checked evidence with full
provenance. Re-planning is bounded. The replay agent cases pass in CI.

---

## Phase 3 — Deterministic analysis and validation 🟡 (M–L) → `feat(agent): exact metrics and validated findings`

- [x] **CALC-1 — The `compute` tool and its closed operation set.** (M)
  - [x] Operations (`agent/tools/compute.py`): `total`, `share` (with an
    explicit denominator), `period_change`, `series_change`, `rank` (top
    or bottom n; ties share a rank and are kept) and `summary_stats`
    (count, min, max, mean, median). Nothing else. `agent/periods.py`
    maps months, dates, timestamps, quarters, weeks and years onto
    consecutive integers.
  - [x] Decimal arithmetic. Sums, differences and medians are exact;
    percentages round half-even to 4 decimals, means to 6. Typed
    `undefined`: `zero_denominator`, `negative_denominator` (a percentage
    of a negative number reads backwards), `missing_value`, `no_values`.
  - [x] Metrics have `unit`, `period`, `comparison_period`,
    `denominator`, `evidence_ids` and caveats, stored in `agent.metrics`
    (migration `0003_metrics_findings`, insert-only). `unit` is
    `measure`, `percent` or `count`: the currency isn't known, so it
    isn't claimed.
  - [x] The plan's type check between steps (deferred from PLAN-3):
    `compute` inputs must point at a step that returns what the operation
    needs.
  - [x] Table-driven tests per op (empty, single period, ties, negative
    values), and 40 random datasets compared with the independent
    implementation in `validation.py`.
  - *Limit:* code can't tell whether a measure may be added up. The tool's
    description tells the planner not to total averages or rates.
- [x] **CALC-2 — Refuse to compute on bad inputs.** (S) (G-3)
  - [x] Every op over `truncated` evidence gives `truncated_input`, which
    triggers a re-plan with "aggregate in SQL". So do results the op
    can't read (`invalid_input`, a new code).
  - [x] Missing periods in the range are `missing_periods` caveats, never
    interpolated. Also `partial_period`: a compared period still running
    at `as_of`.
- [x] **VAL-1 — Finding assembly.** (S)
  - [x] `agent/findings.py`, stored in `agent.findings`. The largest
    decline is an `anomaly`; metrics without a value are a `limitation`.
    `Finding` refuses to be constructed without a metric and evidence.
  - [x] `GET /runs/{id}/metrics` and `GET /runs/{id}/findings` (not in the
    original list; without them the results couldn't be read before
    Phase 4).
- [x] **VAL-2 — Validation pass.** (M)
  - [x] `agent/validation.py`, in a new `analysing` state every run passes
    through. Recomputes **every** metric of every finding, and its rank,
    with `Fraction`s through separate code.
  - [x] Coverage and comparison periods, against a new `period` in the
    plan (the dates the planner resolved the objective to). Denominators
    are named and non-zero.
  - [x] Freshness: `AGENT_MAX_EVIDENCE_AGE_SECONDS` (default 3600).
  - [x] Contradictions: a `validation_conflict` caveat on both findings.
  - [x] Outcomes are a `validation` event, written with the findings in
    the transaction that ends the run. Critical failures (evidence,
    recompute, denominator) fail it with `validation_failed`.
  - [x] The one targeted follow-up: a compared period without any data
    fails the step with `insufficient_evidence` once per run, which
    re-plans within the usual budgets. If the data stays missing, the
    run completes with a `limitation` finding.
- [x] **EVAL-2 — Analytical correctness cases.** (S)
  - [x] The milestone question, category growth and share of revenue by
    segment, plus a total over the planted April gap and a follow-up for
    a missing month. Scored on topic, metric, segment and value.
    Recorded answers only: not yet run live (the OpenAI quota, BASE-1).

**Exit:** for the milestone objective the run produces the correct
largest-decline finding, with exact values and evidence ids. Validation
catches truncated inputs, missing periods and recomputation mismatches,
each with a test.

---

## Phase 4 — Report generation 🟠 (L) → `feat(agent): evidence-backed reports` — **first milestone**

- [x] **RPT-1 — Report model.** (M) (D-6)
  - [x] `agent/report/models.py`: metadata as listed in D-6 (with the
    evidence's labels and what became of the narrative) and nine sections
    of typed blocks. Text is a list of spans, so a value is never parsed
    out of a string.
  - [x] Profiles `executive` and `analyst`, sections in the profile's
    order. *Deviation:* `executive` is a filter of the stored `analyst`
    report, not a second build, so the two can't disagree.
  - [x] `agent.reports` (migration `0004_reports`, insert-only), unique on
    `(run_id, profile, report_version)`. Stored in the transaction that
    completes the run.
- [x] **RPT-2 — Tables and charts from data.** (M)
  - [x] `tables.py`, with all formatting in `format.py`. *Deviation:* no
    currency formatting, because the currency isn't known (CALC-1). The
    report says so.
  - [x] `charts.py`: one line and one bar template, with titles, axis
    titles, a legend and a description. At most 8 series (a palette
    checked for colour blindness) and 20 bars; missing periods break the
    line.
- [x] **RPT-3 — Narrator.** (M) (D-5)
  - [x] `LLMClient.narrate()`, `LLM_NARRATE_MODEL`,
    `LLM_NARRATE_MAX_TOKENS`. *Deviation:* evidence placeholders use the
    report's labels (`{{e:E1}}`), not UUIDs. Skipped when there is no
    finding to write about.
  - [x] *Deviation:* caveats aren't copied by the model. It lists the ids
    of those that apply, and code prints them word for word.
- [x] **RPT-4 — Report validators.** (M) (I-6, I-9)
  - [x] All of the listed checks (`checks.py`, `narrator.py`). Numbers
    written as words are caught too, as are numbers glued to a
    placeholder.
  - [x] *Added:* `wrong_segment`, a right number in a sentence about the
    wrong segment. *Added to VAL-2:* metrics no finding cites are
    recomputed as well, since tables show them.
  - [x] One re-narrate, then the template-only report, marked in the
    metadata and in the text. The same fallback covers an unavailable LLM
    and a budget or deadline that runs out while writing.
  - *Limit:* the causal lint is a word list. It warns, and it misses
    paraphrases; the human review covers those.
- [x] **RPT-5 — Renderers.** (M)
  - [x] Markdown and HTML as listed. *Deviation:* the table is always
    visible next to its chart, so `<noscript>` only points to it.
  - [x] The listed rendering tests. The page was also opened in a browser
    under its CSP, without errors.
- [x] **RPT-6 — Report endpoints.** (S)
  - [x] `GET /runs/{id}/report` and `POST /runs/{id}/report`. *Limit:*
    reports are insert-only, so POST can't replace a template-only report
    with a narrated one; that needs a new run.
- [x] **UX-1 — Streamlit "Investigate" tab.** (M) (G-12)
  - [x] `frontend/investigate.py`, as listed. *Deviation:* "Show evidence"
    is a switch rather than an expander, because an expander would load
    every result up front.
  - [x] Charts via `st.vega_lite_chart`; `tests/test_frontend.py` extended.
- [x] **EVAL-3 — Report quality gates.** (M)
  - [x] Golden reports for the milestone run and a template-only one.
  - [x] Adversarial narrator replays: the four listed and a misattributed
    figure. The agent cases are now 15.
  - [x] Per run: coverage (must be 100%), warnings, report tokens. Latency
    is the whole run's, plus the `aibi.agent.report.duration` metric.
  - [x] Rubric: `evals/narrative_review.md`. *Open:* its first entry needs
    a live run.

**Exit = first milestone (§8 of the design doc):** met, with recorded
model answers. On 2026-12-16 the milestone question ran in the compose
stack (built image, separate worker, the three restricted roles) and
completed in about 6 s. Its Markdown was identical to
`evals/golden_reports/milestone_largest_decline.md`, which serves as the
record of the demo: Uganda, −83.3 %, 5,190 to 865. The same question was
also driven through the Streamlit tab in a browser, against the API and
worker run on the host. Not yet shown: the same with a live model.

---

## Phase 4b — Web app, Streamlit removed 🟠 (L) → `feat(web): replace the Streamlit demo with a web app`

Added 2026-12-16. It ships before Phase 5 so that the oversight screens
(UX-2) are built once, in the new app. Next.js with TypeScript; the
reasons are in D-13.

- [x] **WEB-1 — Scaffold and toolchain.** (S) (D-13)
  - [x] `web/`: Next.js (App Router), strict TypeScript, pnpm with a
    committed lockfile, Node pinned, ESLint and Prettier. Tailwind CSS and
    shadcn/ui for components, light and dark themes. *Deviation:* no
    shadcn/ui. The two screens need only native controls.
  - [x] `make web-install`, `web-dev`, `web-check` (lint, types, tests,
    build). A CI job runs them, and `release-gate` requires it. Dependabot
    covers npm.
- [x] **WEB-2 — Typed API access, with the key on the server.** (M)
  - [x] Types generated from the API's OpenAPI schema. CI fails when they
    are out of date.
  - [x] The browser calls only the app's own route handlers, which add
    `x-api-key`. A test asserts that the key is in no client bundle or
    response. Only the needed routes are forwarded, never an open proxy.
    *As built:* `server-only` fails a build that would bundle the config,
    and a browser test reads every response.
  - [x] State-changing handlers check the request's origin. Error bodies
    keep the API's message, code and request id.
- [x] **WEB-3 — Who may open the app.** (M)
  - [x] Whoever can open the app spends its API key's budget, so outside
    development it refuses to start without sign-in configured (OIDC, with
    Keycloak as the reference provider). Sessions are `HttpOnly` cookies.
  - [x] Document the limit: all users share one API client until per-user
    identity arrives (the RBAC work in the root `todos.md`). In
    `docs/architecture.md`, "Web app", with two more limits: the provider
    decides who may sign in, and a session can't be revoked early.
  - [x] Checked against a real Keycloak 26.4 as well as the tests' fake
    provider. Keycloak asks people to confirm signing out, because the app
    doesn't keep the ID token that would let it skip that.
- [x] **WEB-4 — Ask.** (S)
  - [x] Parity with the Ask tab: the question, SQL, rows with cursor
    pagination, a chart, the explanation, assumptions, and the truncation
    notice.
- [x] **WEB-5 — Investigate.** (L)
  - [x] Parity with UX-1: submit with `as_of`, live plan and step status,
    cancel, findings with their evidence, both report profiles, downloads.
  - [x] Each run has its own URL, so a reload or a shared link works, and
    there is a list of past runs. Streamlit has neither.
  - [x] The report is drawn from its JSON by typed components. Text from
    runs is only ever rendered as text (no `dangerouslySetInnerHTML`, I-8),
    and the hostile strings of RPT-5 are tested here too.
  - [x] Charts use the stored Vega-Lite specs with vega-embed, under a CSP
    without `unsafe-eval`, and each has its table. *Deviation:* Vega
    directly. vega-embed injects a stylesheet, which the CSP refuses.
  - [x] Added: any figure opens a panel with its exact value, how it was
    computed, and the query and rows behind it.
- [x] **WEB-6 — Tests and accessibility.** (M)
  - [x] Vitest and Testing Library for components, with a coverage gate.
  - [x] Playwright for the milestone scenario against the API with the
    replay provider, including cancel, a failed run and a narrow screen.
    Automated accessibility checks (axe, WCAG 2.2 AA) on every page.
- [x] **WEB-7 — Ship it.** (S)
  - [x] A non-root image, a `web` service in compose bound to 127.0.0.1
    with a health check, and the image scanned and published like the
    API's. *Note:* the API's image isn't published anywhere, so neither is
    this one; CI builds, smoke-tests and scans both.
- [x] **WEB-8 — Remove Streamlit.** (S) Only once WEB-4 and WEB-5 have
  parity.
  - [x] Delete `frontend/`, `tests/test_frontend.py`, `make run_frontend`
    and the `frontend` dependency group (Streamlit, pandas, Plotly,
    requests), with their ruff, mypy and `.dockerignore` entries. Check
    first that nothing else uses pandas or requests.
  - [x] Update the README, `.env.example`, the docs and the design doc's
    mentions of the Streamlit tab.
- [x] **WEB-9 — Put the answer first.** (M) WEB-4 and WEB-5 matched what
  Streamlit did; this uses what the new app can do.
  - [x] Report: the answer in large type with its chart under it, then
    findings, interpretation and recommendations, then tables; scope,
    method and evidence folded; an outline beside it. A next question
    starts the next investigation.
  - [x] Charts point at the segment the finding is about (the others are
    grey, the same colour for a segment in every chart), name lines at
    their ends when there is room, and any point or bar opens its source.
  - [x] Ask: answers stay in a list, newest first; chart and table side by
    side in the same order; a single number is shown as one; periods are a
    line; "Investigate this further".
  - [x] While a run works: each step's rows or figures as they come, marked
    as not checked yet.
  - [ ] A follow-up question that knows the previous answer. Needs the API
    to take a conversation; not planned yet.
- [x] **WEB-10 — What the pages needed from the API.** (S)
  - [x] `GET /api/v1/catalogue`: the tables and columns the client may
    query, and the example questions its access covers.
  - [x] `headline` on each run in `GET /api/v1/runs`: its first finding in
    one sentence. The list can be searched and filtered by it.

**Exit:** the milestone scenario runs in compose through the web app, the
API key never reaches the browser, and no Streamlit code or dependency is
left.

**Shown 2026-12-16:** in compose, with sign-in through Keycloak and
recorded model answers: the milestone question, its progress, the report,
and −83.3 % traced to −83.3333 % and its 18 rows. Not yet shown: the same
with a live model.

---

## Phase 5 — Human oversight 🟢 (M) → `feat(agent): clarification and approvals`

- [x] **HITL-1 — Clarification.** (M)
  - [x] The planner may return `needs_input` with at most 2 focused
    questions, each with suggested options, only for an ambiguous metric
    definition, period or segment. The run moves to `needs_input`. Once per
    run, and never after something has run: code rejects it then.
  - [x] `POST /runs/{id}/input` with answers sends the run back to
    `planning`, with the answers in an untrusted block.
  - [x] Expiry (`AGENT_INPUT_TTL`), after which the run moves to
    `cancelled` with a reason. *Note:* the setting is
    `AGENT_INPUT_TTL_SECONDS`, like the others, and covers approvals too.
- [x] **HITL-2 — Approvals.** (M)
  - [x] `agent.approvals`: run id, kind (`plan`, `spend`), the proposed
    action (plan snapshot and cost estimate), reason, expiry, decision,
    decided by, decided at and a comment.
  - [x] `plan`: when the request set `plan_approval: true`. `spend`: when
    the estimated run tokens exceed `AGENT_APPROVAL_TOKEN_THRESHOLD`
    (default 0: never, so existing deployments don't change). A plan that
    needs both is one approval, of kind `spend`, with both reasons.
  - [x] `POST /runs/{id}/approvals/{aid}` (approve or reject). Only the
    run's own client can decide; with API-key auth the approver identity
    is the client id. Document that per-user identity needs the planned
    RBAC work (root `todos.md`, django-authz).
  - [x] A rejection is terminal for that action. The runner has no code
    path that proceeds after a rejection, and a test asserts it.
  - [x] An approved plan is executed **as approved**: re-planning after
    approval needs a new approval. The runner compares the plan with the
    approved snapshot before any step.
  - [x] Added: an answer or a decision can't be rewritten once given (a
    trigger, as for evidence), and of two decisions at once one counts.
  - [x] Added: waiting time doesn't use up the run's deadline.
- [x] **UX-2 — Oversight in the UI.** (S) In the web app (Phase 4b).
  - [x] Clarification form, approve/reject buttons with the plan and cost
    shown, and an expiry countdown.
  - [x] Added: a finished run keeps what was asked, said and decided.

**Exit:** the ambiguous-objective eval case asks instead of guessing.
Approval and rejection paths are persisted, auditable and enforced.

**Shown 2026-12-17:** with recorded model answers, in the agent evals and
through the web app in a browser: an ambiguous objective asked about,
answered and reported; a plan approved and run; a plan rejected, with
nothing queried. Not yet shown: a live model deciding when to ask.

---

## Phase 6 — Operational maturity 🟡 (M) → `feat(agent): resilience, retention and run observability`

- [x] **RELY-1 — Retry policy by error category.** (S)
  - [x] `llm_unavailable` and `dependency_unavailable` retry with bounded
    exponential backoff and jitter (`AGENT_MAX_RETRIES`, on top of
    `LLM_MAX_RETRIES`, never past the run deadline). Both are new run
    error codes; such runs used to fail as `plan_invalid` or
    `tool_failed`.
  - [x] Policy and validation errors (`unsafe_sql`, `budget_exhausted`,
    `plan_invalid`) are never retried.
  - [x] `query_failed` goes to a re-plan, not a retry.
  - [x] Quota exhaustion is not a rate limit (G-15): SDK retries are off
    and `OpenAIProvider` retries by error code, so `insufficient_quota`
    fails fast. Tested with the real SDK against a local server sending
    OpenAI's 429 bodies. `/query` gets the same.
- [x] **RELY-2 — Crash and restart tests.** (M)
  - [x] Integration test: a worker process is killed (SIGKILL) while its
    second step waits for the model; another resumes the run after the
    lease expires. The first step doesn't run again, and it has one
    evidence row and one audit row.
  - [x] Duplicate-claim test: two workers race for one run, 20 times, and
    one wins each time.
- [x] **RELY-3 — Stuck and failed runs are visible.** (S)
  - [x] Runs over `AGENT_MAX_ATTEMPTS` lease expiries become `failed` with
    `worker_lost` (since Phase 1).
  - [x] `aibi.agent.runs.stuck` gauge and alert rules
    (`example/monitoring/agent_alerts.yaml`).
  - [x] No separate dead-letter queue. **Deviation:** `GET
    /runs?status=failed` shows one client's runs, so it can't be the
    operator view. That is the log line, the metric or a query, described
    in `docs/architecture.md`, "Operating analysis runs".
- [x] **RELY-4 — Retention and deletion.** (M) (G-14)
  - [x] `AGENT_RUN_RETENTION_DAYS` (default 0: keep): the worker purges
    hourly, in batches. **Deviation:** it runs as the agent role, which
    now has DELETE on `runs` and on nothing else. The cascade runs as the
    owner, and triggers refuse to delete an unfinished run or a part of
    one. A separate owner connection in the worker would have been the
    larger privilege.
  - [x] `DELETE /runs/{id}` deletes a client's own finished run (409
    `run_not_finished` otherwise). The audit log keeps its rows. The web
    app has no button for it yet.
- [x] **RELY-5 — Cost and run dashboards.** (S)
  - [x] Per-run tokens by task (plan, sql, narrate) and an estimated cost
    from `LLM_PRICES`, on the run row and as metrics.
  - [x] `example/monitoring/agent_dashboard.json`, checked once in Grafana
    with Prometheus receiving the metrics of a load test. A test keeps
    its metric names in step with the code. The failure panels were empty
    there, since no run failed.
  - [x] No raw objective, prompt or result rows in logs or spans: tested
    at DEBUG, through failures too. This found a leak: a failed INSERT
    logged its parameters, the objective among them. Fixed for the run
    store and the audit log. The SQL is logged, and can contain a value
    someone typed.
- [x] **RELY-6 — Load and security verification.** (M)
  - [x] Load: 20 concurrent runs across 4 clients (`make load-test`; the
    numbers are in `docs/architecture.md`). No pool saturation, down to
    one connection; cancels took effect within 0.7 s; the HTTP p95 didn't
    move beyond noise. **Deviation:** the API and worker ran as native
    processes with throwaway Postgres and Redis containers, not in
    compose, and with a stub model. Both shared one laptop.
  - [x] Prompt-injection corpus (`tests/test_agent_injection.py`): hostile
    text from every source, and a model that obeys it.
  - [x] A threat model section in `docs/architecture.md`. There was none
    to update.
- [x] **EVAL-4 — Nightly live agent eval and comparison.** (S)
  - [x] `make eval-agent` publishes task success, finding correctness,
    evidence coverage, re-plan rate, tokens and latency per case, as a
    versioned JSON artifact (kept 90 days).
  - [x] Comparison with the single-question pipeline on every golden
    question, from the same night's report.
  - [x] Regression thresholds that fail the nightly run
    (`evals/thresholds.toml`). **They are guesses until a live run has
    been possible** (blocked with BASE-1); only the mechanics are tested,
    on recorded answers.

**Exit:** a killed worker loses no completed work. Operators can see why
any run stopped. Cost per run is measured and capped.

---

## Phase 7 — MCP server 🟢 (M) → `feat(mcp): expose analysis over MCP`

- [x] **MCP-1 — Server.** (M) (D-12)
  - [x] The official Python MCP SDK (`mcp` 2.3). Tools: `describe_scope`,
    `ask_data` (synchronous, a single question), `start_analysis`,
    `get_run`, `get_report` (Markdown). They call `api/operations.py`,
    which the HTTP routes now call too: the catalogue, the budget check
    before a submission and running a reply inline moved there out of the
    routes. **Deviations:** two more tools, `answer_questions` and
    `decide_plan`, since a run can stop to ask and nothing else could move
    it on; `get_run` shows what a waiting run asks. The package is
    `mcp_server/`, as `mcp/` would shadow the SDK.
  - [x] Transports: stdio (`MCP_API_KEY`, the key itself, checked against
    `API_KEYS`) and streamable HTTP at `/mcp` in the API (`MCP_ENABLED`,
    off by default). Over HTTP, every request is authenticated against the
    same key store, stateless, with JSON responses. **Deviation:** the
    rate limit counts tool calls, where the matching route counts, not
    HTTP requests; MCP's handshake and tool listing would otherwise use up
    the default 5 a minute.
  - [x] Every MCP call runs as the authenticated client, with the same
    budgets. A question asked with `ask_data` is audited as
    `endpoint = 'mcp'`; a run's queries stay `'agent'`, with their run and
    step, however the run was started.
- [x] **MCP-2 — Tests and docs.** (S)
  - [x] The SDK's client over HTTP (both protocol versions it speaks),
    in-process as stdio would be, and a real stdio process against
    Postgres. Another client's run is `run_not_found` from every tool; a
    used-up budget is a `budget_exceeded` tool error.
  - [x] `docs/mcp.md`: Claude Code (both transports, and `.mcp.json`),
    Claude Desktop and compose set-ups, tool semantics, limits and the
    security assumptions. **Not done:** connecting a real Claude Code or
    Claude Desktop; the snippets follow their documented formats.

**Exit:** an MCP client investigates the milestone question through the
same controls, visible in the same audit log.

---

## Phase 8 — Positioning and release 🟢 (M) → `feat!: agentic-data-analyst` (2.0.0)

- [x] **SHIP-1 — Rename.** (S) (D-11)
  - [x] The distribution (`agentic-data-analyst` in `pyproject.toml`, and
    the version lookup that reads it), the default `APP_NAME` (so the
    OpenTelemetry service and the MCP server name), the API's OpenAPI
    title, the image names in the Makefile and CI, a fixed compose project
    name, the web package and the monitoring examples. The import package
    stays `ai_bi_analytics`; container, database and role names stay too.
    **After merge:** the GitHub repository is renamed (`gh repo rename`),
    with the local remote and Coveralls following.
  - [x] The CHANGELOG entry is the release commit's `BREAKING CHANGE`
    footer (semantic-release writes the CHANGELOG): the new names, what
    an upgrade changes, and that the 1.x single-question API is unchanged.
- [x] **SHIP-2 — README rewrite.** (M)
  - [x] It leads with the problem and the demo GIF, then what it does (the
    milestone, end to end), the architecture, the security model (I-1 to
    I-9 in plain words, and what remains), how to try it, API examples
    and the evaluation results.
  - [x] The single-question material moved to `docs/query-api.md`.
    **Also moved:** every setting to `docs/configuration.md`, and running
    it, the layout, commands, hooks, tests and releases to
    `docs/development.md`.
- [x] **SHIP-3 — Diagrams.** (S)
  - [x] Mermaid in `docs/architecture.md`: the request path, the run's
    states, the data-access boundary and the report pipeline; an overview
    in the README. `tests/test_docs.py` checks the state diagram against
    `TRANSITIONS`.
- [ ] **SHIP-4 — Benchmark and demo.** (S)
  - [x] The methodology and the latest results are in `evals/README.md`
    ("Latest results") and the README. **Not done:** live-model results.
    The nightly workflow has been skipping without an `OPENAI_API_KEY`
    secret; the README says so.
  - [x] A demo GIF (`docs/assets/demo.gif`, `make demo-gif`): the milestone
    report, a figure traced to its rows, and a plan approved, filmed in
    the real web app and API with recorded model answers, and labelled as
    such. **Not done:** the 2–3 minute narrated video, which is the
    maintainer's to record.
- [x] **SHIP-5 — Clean up.** (S)
  - [x] The root `agentic_data_analyst_todos.md` draft is deleted. The
    root `todos.md` is not in the repository (untracked personal notes),
    so there was nothing to fold in; the one doc that pointed at it no
    longer does.
  - [x] The status stamps in this file and in `docs/todos/README.md`.

**Exit:** a new developer runs `make docker-up` plus one command and
reproduces the demo. The evaluation numbers support every claim in the
README.

**Exit, as met:** `make docker-up` then `make demo-data` loads the shop the
demo asks about, so with an OpenAI key the milestone question runs in the
web app (the seeding and the read-only role's access were tested on the
shipped roles; the live model was not). Without a key, `make demo` runs the
same app and API with the recorded answers. Every number in the README
comes from a test, a replay or the load test; none claims live-model
accuracy.

---

## Next step

After 2.0.0: rename the GitHub repository. Then, as soon as the OpenAI
account is funded, add the `OPENAI_API_KEY` secret so the nightly
evaluation runs, set `evals/thresholds.toml` by its results, publish them
in `evals/README.md`, and fill in the first narrative review.
