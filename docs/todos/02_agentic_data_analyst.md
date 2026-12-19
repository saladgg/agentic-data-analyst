# Agentic Data Analyst — Design and Gap Analysis

Design, decisions and evidence for turning `ai-bi-analytics` into an
agentic data analyst. The execution checklist is
[`02_agentic_data_analyst_todos.md`](02_agentic_data_analyst_todos.md);
IDs match across the pair.

> **Filed 2026-12-14** against `main` at `379643a` (v1.4.0), after the
> general audit backlog ([`01`](01_general_audit_todos.md)) closed.
>
> **Input:** a ChatGPT-generated draft roadmap
> (`agentic_data_analyst_todos.md` at the repo root; deleted in Phase 8,
> and still in the git history). This document keeps its goal and its
> scope order, but it is written against the code. Section 2 says what
> changed and why: every item in the draft is either mapped here or
> listed as cut.

---

## 1. Summary

The service already does the hard, unglamorous part of an analytics
agent well. It has an AST SQL guard that regenerates canonical SQL, a
read-only role with read-only transactions, per-client scope with row
filters and redactions, an EXPLAIN cost gate, token budgets, an
INSERT-only audit log, OTLP tracing, and a result-scored eval harness
with replay. What it lacks is everything *above* a single question:
runs that outlive a request, a plan, intermediate evidence, exact
computation, and a report.

The pathway adds that layer **on top of** `QueryPipeline` and changes
almost nothing below it:

1. **The agent never writes SQL.** Its only access to data is
   `ask_data(sub_question)`, which calls `QueryPipeline.run`. Every guard,
   scope, cost gate, budget and audit row applies unchanged, because the
   agent goes through the same path as `/api/v1/query`. (D-2)
2. **Plan-and-execute, not a free-running ReAct loop.** One structured LLM
   call produces a typed plan. Code validates it and executes it. At most
   N bounded re-plans are allowed. (D-1)
3. **Numbers never come from the model.** Metrics are computed in Python
   from stored evidence. The narrator writes prose with `{{metric_id}}`
   placeholders that the renderer fills in, so a hallucinated number has
   nowhere to render. (D-5)
4. **Runs are durable rows in a new `agent` schema** with its own role,
   executed by a worker process that leases them from Postgres. No new
   infrastructure (no Celery, no object store). (D-3, D-4)
5. **Each phase ships as one PR and one release** behind
   `AGENT_ENABLED=false`, keeps the 100% coverage gate, and extends the eval
   harness in the same PR.

| Phase | Ships | Effort | Demoable result |
|---|---|---|---|
| 0 | Baseline, decisions, seed data | S–M | Decisions recorded; eval data supports a trend story |
| 1 | Run foundation | L | `POST /api/v1/runs` answers one question asynchronously, durably, cancellably |
| 2 | Tools, evidence, planner | L | A broad objective becomes a visible multi-step plan with stored evidence |
| 3 | Deterministic analysis and validation | M–L | Exact period-over-period, share and rank findings, each traced to evidence |
| 4 | Report generation | L | **First milestone:** an evidence-backed Markdown/HTML report and an "Investigate" screen |
| 4b | Web app | L | The same investigation in a Next.js app, with a URL per run. Streamlit is gone |
| 5 | Human oversight | M | Clarifying questions, plan approval, spend approval |
| 6 | Operational maturity | M | Crash recovery, retention, per-run cost, dashboards, nightly live agent eval |
| 7 | MCP server | M | Claude Desktop / any MCP client can investigate through the same controls |
| 8 | Positioning and release | M | Renamed product, rewritten README, diagrams, demo, benchmark |

The draft's "recommended first milestone" is the end of Phase 4. Phases 1
to 3 are the shortest route to it that doesn't leave a hole in the
controls.

---

## 2. Review of the draft

The draft is sound on principles: governed tools, untrusted model output,
bounded runs, evidence-backed findings, and evals built alongside the
features. It was written without the code, though, so it re-audits things
that are already shipped, adds infrastructure the problem doesn't need,
and misses the constraints that actually shape the design (section 4).

| Draft section | Verdict | Why |
|---|---|---|
| Project principles | **Keep** | They match how the repo already works. Restated as invariants in §6.7 so they can be tested. |
| Phase 0.1–0.2 (baseline and inspect every service) | **Shrink to BASE-1** | The [general audit](01_general_audit.md) already covered every listed file with file:line evidence. Section 3 is the capability map. What remains is recording a baseline and checking that the docs match the code. |
| Phase 0.3 (six ADRs, LangGraph vs state machine "to evaluate") | **Decided here** (§5) | Leaving the orchestration choice open stalls Phase 1. Each decision says when to revisit it. |
| 1.1–1.2 agent domain model and orchestration | **Keep, split** | Phase 1 (runs, persistence, worker) comes before Phase 2 (planner, tools), so the durable lifecycle is proven with a trivial one-step plan before any LLM planning exists. |
| 1.3 tool contract | **Keep, simplify** | A Pydantic input/output model plus a few metadata fields. No YAML manifests: the schema *is* the contract, and the planner's tool catalogue is generated from it. |
| 2.1 skill manifest, versioning rules, contract tests | **Merge into TOOL-1** | "Skill" and "tool" are the same thing at this size. One registry, one contract, one contract-test suite. |
| 2.2 eight skills (`schema_discovery`, `result_profiling`, `statistical_analysis`, `trend_analysis`, `segmentation_analysis`, `chart_specification`, `evidence_catalog`, …) | **Collapse** | Three tools (`describe_scope`, `ask_data`, `compute`) and a closed set of `compute` operations. `evidence_catalog` is storage, not a tool. Chart specs are built by the renderer, not chosen by the model. |
| 2.3 evidence and provenance | **Keep** | It is the core of the design. Extended with the gaps in §4 (truncation, cache provenance, `as_of`). |
| 3 Report Generation Skill | **Keep, tighten** | Placeholder narrative (D-5) instead of "validate that displayed numbers match". The structured report lives in Postgres and is rendered on demand. **Cut:** object storage, signed download links, PDF. |
| 4.1 investigation, parallel steps | **Keep, defer parallelism** | Sequential first. The rate limit, the LLM provider and a 5+10 DB pool bound throughput anyway (PERF-2). |
| 4.2 independent validation | **Keep** | Mostly deterministic (VAL-*). No second "critic" LLM. |
| 4.3 human-in-the-loop | **Keep, narrow** | Three gates: clarification, plan approval (opt-in), spend over a threshold. Report "publication" is out of scope: nothing is shared externally. |
| 5.1 memory and semantic retrieval | **Cut** | `SemanticContext` already supplies the glossary and examples. No use case yet for vector memory. Revisit trigger in §7. |
| 5.2–5.3 failure handling, observability | **Keep** | Phase 6. Most primitives exist already (spans, metrics, typed errors). |
| 6.1 MCP server | **Keep** | Cheap, because it reuses the run API's service layer, and it is useful for the portfolio. |
| 6.2–6.3 MCP client | **Cut** | It brings untrusted remote tool descriptions into the planner, and no external tool is needed for the analysis. Revisit trigger in §7. |
| 7 evaluation, security, UX, docs | **Spread out** | Each phase extends the eval harness and its tests in the same PR. Phase 8 keeps only positioning, publishing the benchmark, and the demo. |
| Suggested package layout | **Adapted** | §6.1. `evidence/` and `skills/` merge into `agent/`. `mcp/` stays separate. |

---

## 3. What exists: reuse, extend, or new

| Capability | Where | Use in the agent |
|---|---|---|
| NL→SQL→guard→execute, self-correction | `services/pipeline.py` `QueryPipeline.run` | **Reuse as is** behind `ask_data`, with `explain=False` |
| AST guard, canonical SQL, row filters | `services/sql_validator.py`, `access_policy.py` | **Reuse**: never called directly by agent code |
| Read-only role and transaction, statement timeout, cost gate | `db/session.py`, `services/query_executor.py`, `example/readonly_role.sql` | **Reuse** |
| Per-client scope, fingerprint | `schema_loader.QueryScope`, `AccessPolicy.scope_for` | **Reuse** for `describe_scope` and the evidence scope fingerprint |
| Token budgets (daily, per client and global) | `services/budget.py` | **Reuse** per pipeline call. **New:** a per-run budget on top (G-6) |
| Audit log | `services/audit.py`, `example/audit_role.sql` | **Extend**: `run_id`, `step_id` columns (G-10) |
| Result cache | `services/cache.py` | **Reuse**, with provenance fixed (G-4) |
| LLM provider registry, structured output | `services/llm_client.py` | **Extend**: new `plan` and `narrate` tasks on `LLMClient` (D-7) |
| Untrusted-data prompt blocks | `services/prompting.py` `untrusted_block` | **Reuse** for every planner and narrator prompt |
| Typed client-safe errors | `core/errors.py` | **Extend**: run-level errors (RUN-6) |
| Settings, lifespan resources, DI | `core/config.py`, `resources.py`, `api/deps.py` | **Extend**: `AGENT_*` settings, state engine, worker resources |
| OTLP spans and metrics, JSON logs | `core/telemetry.py`, `core/metrics.py` | **Extend**: run and step spans, `aibi.agent.*` metrics |
| Startup safety checks | `core/startup_checks.py` | **Extend**: the agent role must not be able to read business tables |
| Eval harness with replay | `evals/` | **Extend**: agent cases, per-task replay (G-13) |
| Streamlit demo | `frontend/` (removed in Phase 4b) | **Extend**: "Investigate" tab (UX-1), then **replace** with `web/` (D-13) |
| Versioned API, one error shape, security headers | `main.py`, `core/http_hygiene.py` | **Reuse** for `/api/v1/runs` |

---

## 4. Gaps the draft does not see

Each gap is a constraint the design must handle. The IDs are cited from
the todos.

**G-1 — No writable application store.** The app has exactly two database
identities: the read-only query role (`example/readonly_role.sql`) and
the INSERT-only audit role (`example/audit_role.sql`, `services/audit.py`).
Neither can hold run state. A third identity and schema are needed
(D-3), and the startup checks must prove it can't read business tables,
just as they already refuse a query role that is a superuser
(`assert_database_role_is_safe`).

**G-2 — Everything is request-scoped.** `request_id` is a `ContextVar` set
by middleware (`core/request_context.py:25`). Sessions come from `get_db`
per request, and rate limiting happens in `rate_limited_client`. A
background run has no request, so audit rows written from a worker would
carry `request_id = "-"`. Runs need their own context (run id, step id,
client id) set by the worker (RUN-5).

**G-3 — Results are capped and can be truncated.** `QueryPipeline.run`
returns at most `MAX_RESULT_ROWS` rows with `truncated=true` and a cursor.
A sum, share or growth rate computed over a truncated result is silently
wrong. Evidence records `truncated`, `compute` refuses aggregate
operations over truncated evidence (CALC-2), and the planner prompt asks
for questions that aggregate in SQL.

**G-4 — Cache hits lose provenance.** `CachedAnswer` stores the response
and `base_sql`, but not when the query ran. `RunRecord.source` knows it
was a cache hit, but `QueryResponse` doesn't say so. Evidence needs
`source` (`llm`/`cache`) and `executed_at`, so the cache entry gains
`executed_at` (EVD-2).

**G-5 — `explain=True` is the default.** Every sub-question would pay for a
second LLM call whose prose the agent doesn't use. `ask_data` always
passes `explain=False`.

**G-6 — Budgets are daily, not per run.** `SpendBudget.check` runs before
each pipeline call's first LLM call, and in-flight overshoot is accepted
(`services/budget.py` docstring). A run makes 3 to 15 LLM calls, so it
needs its own ceiling on tokens, `ask_data` calls, steps, re-plans and
wall clock, checked before every step (RUN-4). The daily budget still
applies underneath.

**G-7 — Relative time has no anchor, and the demo data can't tell a trend
story.** "The last six months" means nothing reproducible. The eval shop
(`evals/dataset.py`) has about 16 orders from January to July 2025 across
three *countries* (no region column). Runs take an explicit `as_of` date
(default: today, recorded on the run), and BASE-3 extends the seed to 12+
months with a deliberate decline in one country.

**G-8 — The LLM interface is single-turn.** `ChatProvider.complete(system,
prompt, response_format)` has no native tool-calling. That is enough for
plan-and-execute (D-1) and keeps providers swappable. OpenAI's strict
`json_schema` mode requires every property to be listed in `required` and
`additionalProperties: false`, so the plan schema must be written
inside those limits and tested against them (PLAN-2).

**G-9 — A 100% line and branch coverage gate on SQLite-backed tests.**
(`pyproject.toml` `--cov-fail-under=100`). The state store must run on
SQLite for unit tests. Postgres-only behaviour (`FOR UPDATE SKIP LOCKED`
leasing, JSONB) is isolated in small functions covered by
`tests/integration/` (RUN-2, RUN-3).

**G-10 — Audit rows can't be correlated to a run.** `query_log` has no run
or step column, and the audit role can't use `RETURNING`
(`implicit_returning=False`), so the agent can't learn the id of the row
it wrote. Fix: nullable `run_id` and `step_id` columns, written from the
run context. `endpoint` gets a new value, `agent` (fits `varchar(16)`)
(RUN-5).

**G-11 — Synchronous stack on a sized threadpool** (architecture.md,
PERF-2). A run lasts from tens of seconds to minutes and must not hold a
request thread. A separate worker process with its own pools does (D-4).
The PERF-2 decision stays valid for the HTTP path.

**G-12 — The demo UI only knows `/query`.** `frontend/api.py` needs run
submission, polling and report viewing (UX-1).

**G-13 — Replay is keyed per case and answers SQL-generation calls in
order.** (`evals/replay.toml`). An agent case makes planner, SQL and
narrator calls. Replay needs to answer by task (`plan`, `sql` for each
sub-question, `narrate`), so CI can run agent cases deterministically
(EVAL-1).

**G-14 — Evidence is a new copy of business data at rest.** Rows that
used to live only in a response (and the Redis cache, TTL 300 s) are now
persisted in the `agent` schema. They are already scoped (post-guard,
post-row-filter, post-redaction), but they need tenant-checked reads,
retention (`AGENT_RUN_RETENTION_DAYS`) and purging (RELY-4). The
objective text must be stored to run at all; `LOG_QUESTIONS` still governs
logs and the audit row.

**G-15 — Quota exhaustion is retried like a rate limit** *(verified,
BASE-1)*. The OpenAI SDK retries every 429 (`LLM_MAX_RETRIES`, default 2,
with backoff), including `insufficient_quota`, which never recovers. In
the baseline each question took about 2.4 s to fail. A run would pay that
on every LLM call until its deadline. Fixed in RELY-1.

---

## 5. Decisions

The full text (context, options, decision, revisit trigger) lives in
[`docs/architecture.md`](../architecture.md#agent-layer), which
is the single source. It was moved there in BASE-2.

| ID | Decision |
|---|---|
| D-1 | Our own plan-and-execute runner. No LangGraph, no ReAct loop. Bounded re-plans |
| D-2 | The agent reads data only through `QueryPipeline.run(explain=False)`, with a result contract. It never writes SQL |
| D-3 | Run state in an `agent` schema with a third role (`ai_bi_agent`). Alembic for the schema. Portable to SQLite for unit tests |
| D-4 | A worker that leases runs from Postgres (`SKIP LOCKED` plus heartbeat). Inline mode for tests and dev |
| D-5 | Numbers come from code. The narrator writes `{{m:id}}` placeholders, validated before rendering |
| D-6 | The report is stored JSON. Markdown and HTML (Jinja2 autoescape) are rendered on demand. Vega-Lite charts. No object storage or PDF |
| D-7 | New `plan()` and `narrate()` tasks on `LLMClient`, using existing structured output. No native tool calling |
| D-8 | Three budget layers: daily (existing), per run, and active runs per client. Limits come from settings only |
| D-9 | An append-only `run_events` log. `run_id`/`step_id` columns on `audit.query_log` |
| D-10 | `AGENT_ENABLED` flag, default off. One minor release per phase. 2.0.0 at the rename |
| D-11 | Rename the product, repo and distribution. Keep the `ai_bi_analytics` import package |
| D-12 | An MCP server. No MCP client for now |
| D-13 | The UI is a Next.js (TypeScript) app that holds the API key on its server. It replaces Streamlit |

---

## 6. Target design

### 6.1 Package layout

```text
ai_bi_analytics/
├── agent/
│   ├── models.py        # AnalysisRequest, Run, RunStatus, Plan, Step, Evidence, Metric, Finding
│   ├── store.py         # RunStore: runs, steps, evidence, events, reports (SQLAlchemy Core)
│   ├── leasing.py       # Postgres SKIP LOCKED claim/heartbeat (tiny, integration-tested)
│   ├── budget.py        # RunBudget
│   ├── context.py       # run/step ContextVars; feeds audit + logs + spans
│   ├── runner.py        # the state machine: plan → validate → execute → analyse → report
│   ├── worker.py        # `python -m ai_bi_analytics.agent.worker`
│   ├── planner.py       # prompt, schema, parse, deterministic plan validation
│   ├── tools/
│   │   ├── registry.py  # Tool contract, registry, catalogue text for the planner
│   │   ├── scope.py     # describe_scope
│   │   ├── ask_data.py  # QueryPipeline adapter + result contract check
│   │   └── compute.py   # closed operation set (CALC-*)
│   ├── validation.py    # finding/evidence checks (VAL-*)
│   └── report/
│       ├── models.py    # Report, Section, Claim, TableSpec, ChartSpec
│       ├── narrator.py  # placeholder-prose prompt + validator
│       ├── build.py     # findings + metrics → Report
│       └── render/      # markdown.py, html.py (+ templates/)
├── api/routes/runs.py
├── mcp_server/          # Phase 7 (named so it can't shadow the SDK's `mcp`)
└── migrations/          # Alembic, agent schema only
```

### 6.2 Run state machine

```
queued ─► planning ─► [awaiting_approval] ─► executing ─► analysing ─► reporting ─► completed
             │  ▲                                │   │
             │  └──────── replanning ◄───────────┘   │
             └─► needs_input (clarification) ─► planning
any non-terminal ─► cancelled | failed     (terminal: completed, failed, cancelled)
```

Transitions are a static table in `runner.py`, tested without an LLM
(RUN-1). Each transition appends a `run_events` row in the same
transaction as the status update. `failed` carries a typed `error_code`
(RUN-6) and whatever partial evidence exists. Partial runs are never
`completed`.

### 6.3 Plan

```jsonc
{
  "objective_restated": "...",
  "assumptions": ["Revenue = sum(quantity*unit_price) on completed orders"],
  "steps": [
    {"id": "s1", "tool": "ask_data",
     "question": "Monthly revenue per country, Jul–Dec 2025, completed orders",
     "expects": {"period": "month", "segment": "country", "measure": "revenue"},
     "depends_on": []},
    {"id": "s2", "tool": "compute", "op": "period_change",
     "input": "s1", "params": {"from": "2025-07", "to": "2025-12"},
     "depends_on": ["s1"]},
    {"id": "s3", "tool": "compute", "op": "rank", "input": "s2",
     "params": {"by": "pct_change", "order": "asc", "top": 1}, "depends_on": ["s2"]}
  ]
}
```

Deterministic plan validation (PLAN-3): known tools and ops only, an
acyclic dependency graph with references that resolve, step count ≤
`AGENT_MAX_STEPS`, `ask_data` count ≤ remaining budget, `compute` inputs
pointing at steps whose output type the op accepts, and an estimated
token cost under the run budget. A failed plan gets one re-prompt with
the validator's message (mirroring FEAT-2 self-correction), then the run
fails with `plan_invalid`.

### 6.4 Tool contract

```python
class Tool(Protocol[In, Out]):
    name: str
    description: str             # shown to the planner (static, ours)
    input_model: type[In]        # Pydantic; planner args are validated against it
    output_model: type[Out]
    side_effects: Literal["none"]  # only read-only tools exist; enforced by the registry
    timeout_seconds: float
    def run(self, args: In, ctx: ToolContext) -> Out: ...
```

`ToolContext` carries the principal's `client_id`, the run budget, the DB
session factory, the `QueryPipeline` and the run context. It is built by
the runner from the **run row**, never from plan content, so a plan can't
change whose scope it runs in. Errors map to a closed set:
`unsafe_sql`, `query_failed`, `query_too_expensive`, `query_timeout`,
`llm_unavailable`, `dependency_unavailable`, `budget_exceeded`,
`contract_mismatch`, `truncated_input`, and (since CALC-1)
`invalid_input` and `insufficient_evidence`. Each has a retry policy
(RELY-1).

### 6.5 Evidence and metrics

`Evidence(id, run_id, client_id, step_id, kind=query_result, question,
sql, assumptions, columns, rows, row_count, truncated, source, executed_at,
scope_fingerprint, context_fingerprint, sql_model)`. It is immutable once
written. `rows` stays at or under `MAX_RESULT_ROWS` and the total per run
stays under `AGENT_MAX_EVIDENCE_BYTES`. The planner and narrator see only a
**deterministic summary** (columns, row count, first/last k rows,
min/max per numeric column), never the full table (EVD-3).

`Metric(id, run_id, op, value: Decimal, unit, period, comparison_period,
denominator, evidence_ids, params)`. `Finding(id, kind ∈ {observation,
comparison, anomaly, limitation}, metric_ids, evidence_ids, validated,
caveats)`. Findings are assembled by code from `compute` outputs. The LLM
only *phrases* them (D-5).

### 6.6 Budgets (defaults, all `AGENT_*` settings)

| Limit | Default | Enforced |
|---|---|---|
| Steps per plan | 8 | plan validation |
| `ask_data` calls per run | 6 | plan validation, then each call |
| Re-plans | 2 | runner |
| Tokens per run (all LLM calls, including NL→SQL) | 60 000 | before each LLM call; usage from `RunRecord` and task usage |
| Wall clock | 300 s | between steps; cooperative deadline passed into tools |
| Evidence bytes per run | 2 MB | at evidence write |
| Active runs per client | 2 | submission |
| Report size | 200 KB rendered | report build |

### 6.7 Invariants the tests must prove

- **I-1** No code path in `agent/` or `mcp/` executes SQL against the
  business database except `QueryPipeline.run` and `.page` (a test scans
  imports: no `text(`, `execute(` or `QueryExecutor` in `agent/`).
- **I-2** A run's tools always use the run row's `client_id`. Plan or
  objective text can't change it.
- **I-3** Every read endpoint (`runs`, `events`, `evidence`, `report`)
  returns 404, not 403, for another client's run.
- **I-4** The `ai_bi_agent` role can't `SELECT` business tables or
  `audit.*`. The query role can't see `agent.*`. Checked at startup and in
  integration tests.
- **I-5** Budgets come only from `Settings`. No request field, plan field
  or tool output can raise them.
- **I-6** Every quantitative token in a rendered report comes from a
  `Metric` that references evidence belonging to the same run and client.
- **I-7** A cancelled run starts no new tool call or LLM call after the
  cancellation is persisted.
- **I-8** Model output, evidence values and the objective reach prompts
  only inside `untrusted_block`s, and reach HTML only escaped.
- **I-9** A report can't be `completed` while any critical validation
  fails.

---

## 7. Not planned, and what would change that

| Item | Why not | Revisit when |
|---|---|---|
| LangGraph / agent frameworks | D-1 | Loops or dynamic fan-out needed |
| Agent-written SQL | D-2 | Never directly; a semantic-layer `metric_query` tool if NL→SQL keeps failing contracts |
| Arbitrary code execution (pandas/Python sandbox) | Unbounded attack and cost surface; the closed `compute` set covers the target questions | A demonstrated question class the op set can't express, *and* a real sandbox |
| Vector memory / semantic retrieval | `SemanticContext` covers the glossary; no retrieval use case yet | Users want to cite prior reports, or the glossary outgrows the prompt |
| MCP client | Untrusted tool descriptions in the planner; no external tool needed | A concrete external read-only source (e.g. a CRM or FX rates) is needed in an analysis |
| Multi-agent delegation | One planner and a deterministic executor are enough | Independent long sub-investigations |
| Parallel step execution | Throughput is bounded elsewhere (PERF-2) | Run latency dominated by independent `ask_data` steps |
| Forecasting | No method or evaluation evidence | A defined method with a backtest |
| PDF / object storage / signed links | D-6 | Binary artifacts required |
| Report publication / external sharing | Nothing leaves the system | A share or export integration exists |

---

## 8. Milestone scenario (end of Phase 4)

Adapted to the data (countries, not regions; pinned `as_of`):

> *"Compare monthly revenue by country for the six months to the end of
> December 2025 and identify the largest decline."* `as_of = 2025-12-31`

1. `POST /api/v1/runs` returns `202 {run_id}`. The run is `queued`.
2. The worker claims it. `describe_scope` gives the planner the client's
   narrowed scope.
3. The planner returns the §6.3 plan. Validation passes and it is stored
   and visible at `GET /runs/{id}/plan`.
4. `ask_data` runs the sub-question through `QueryPipeline` (guard, row
   filters, cost gate, audit row with `run_id`). The result matches the
   `expects` contract and is stored as evidence `e1`.
5. `compute period_change` and `compute rank` produce metrics `m1…m3`
   with evidence refs.
6. Validation checks: `e1` is not truncated, all six months are present
   for every country (or a caveat is recorded), and recomputing `m1` from
   `e1` matches.
7. The narrator drafts placeholder prose, the validator accepts it, and
   the report is built and rendered.
8. `GET /runs/{id}/report?format=markdown|html` returns a summary, a
   table, a Vega-Lite line chart, findings with evidence ids, method,
   assumptions, limitations and run metadata.
9. The "Investigate" screen shows the plan, live step status, the
   evidence behind each finding, and the report.

The seed data (BASE-3) is built so the correct answer is known, which
makes this scenario the first agent golden case (EVAL-2).

---

## 9. Baseline (BASE-1)

Recorded 2026-12-14 on `379643a` (v1.4.0). Local run: Fedora 45,
uv 0.10.9, Python 3.14.3. Postgres 18 (`postgres:18` image) set up with
the CI steps: `readonly_role.sql`, then `audit_role.sql`, as the CI role
names.

| Gate | Result | Wall time |
|---|---|---|
| `make check`: format-check, ruff, mypy (83 files), pip-audit (OSV) | pass; no known vulnerabilities | 75 s (pip-audit dominates) |
| `make test` | 587 passed, 30 skipped (the integration suite, without Postgres); **100.00 %** line and branch coverage (2 274 statements, 484 branches) | 9.9 s |
| `pytest tests/integration` on Postgres 18 | 30 passed, 0 skipped | 2.7 s |
| `make eval-replay` on Postgres 18 | **14/14 (100 %)**; 16 LLM calls (2 self-corrections: `revenue_by_country`, `electronics_revenue`) | 1.7 s |
| `make eval` (live model) | **not recorded**: the configured OpenAI account returns `429 insufficient_quota` | — |

**Open: the live baseline.** Per-question latency, tokens and live
accuracy (the numbers EVAL-4 compares the agent against) need a funded
key. The harness records tokens per case but not latency. Until EVAL-4
adds a `latency_ms` field to `CaseResult`, time the run with a wrapper
around `evals.run.run_case`. The eval calls `pipeline.run(...,
explain=False)`, the same mode `ask_data` uses, so it is the right
comparison. Record the numbers here when they exist. The nightly
`eval.yaml` run fails for the same reason until the `OPENAI_API_KEY`
secret has credit behind it.

**Finding from the failed live run (G-15):** each question took about
2.4 s to fail (p50 2 439 ms, max 4 854 ms over 14 cases). The OpenAI SDK
retries every 429 (`LLM_MAX_RETRIES=2`, with backoff), including
`insufficient_quota`, which can never succeed on a retry. Today that
costs latency. In a multi-step run it would cost latency on every step
until the run deadline. RELY-1 classifies quota exhaustion as
non-retryable and fails the run fast with `llm_unavailable`. The same
fix helps the `/query` path.
