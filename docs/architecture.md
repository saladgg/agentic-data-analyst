# Architecture

How a request flows through the service, where each piece lives, and the
decisions behind the shape. The backlogs in [`todos/`](todos/README.md)
have the history: the general audit, then the agentic data analyst.

## Request path

One question, from the client to the rows and back:

```mermaid
flowchart TD
    client([Client: HTTP, web app or MCP]) -->|question + API key| auth[Authenticate the key<br/>rate limit per client]
    auth --> scope[Query scope<br/>narrowed to the client]
    scope --> cache{Cached answer?}
    cache -->|hit| reply([Rows, SQL, assumptions])
    cache -->|miss| budget[Daily token budget]
    budget --> generate[Generate SQL<br/>LLM, structured output]
    generate --> guard[SQL guard<br/>one SELECT, allowed tables,<br/>redactions, row filters]
    guard -->|rejected: error fed back| generate
    guard --> execute[Execute<br/>read-only role, READ ONLY transaction,<br/>cost gate, row cap]
    execute -->|error in the query: fed back| generate
    execute --> explain[Explain<br/>optional LLM call]
    explain --> store[Cache write]
    store --> reply
    auth -.->|one row per question, however it ends| audit[(audit.query_log<br/>INSERT-only role)]
```

Where each stage lives:

```
POST /api/v1/query
  │
  ├─ verify_api_key        api/deps.py         401 on a missing/unknown key
  ├─ rate_limited_client   api/deps.py         429 when the client's window is full
  ├─ SecurityHeaders, RequestId, CORS, BodySizeLimit   core/http_hygiene.py, main.py
  ├─ get_db                api/deps.py         one session per request
  ├─ audited(...)          services/audit.py   one audit row per request, however it ends
  └─ QueryPipeline.run     services/pipeline.py
       ├─ query.scope         SchemaProvider       in-process, TTL'd (SCHEMA_CACHE_TTL_SECONDS),
       │                      AccessPolicy         narrowed to the client (ACCESS_POLICY_FILE)
       ├─ query.cache_lookup  ResultCache          Redis; fails open; hits skip the budget
       ├─ budget check        SpendBudget          daily token caps (before the first LLM call)
       ├─ query.generate_sql  LLMClient            structured output: sql, tables_used, assumptions
       ├─ query.validate      SQLGuard             AST guard; returns the SQL that will run
       ├─ query.execute       QueryExecutor        READ ONLY transaction, EXPLAIN cost gate, page-size cap
       │    └─ rejected by the guard or failed in the database:
       │       back to generate_sql with the error (SELF_CORRECTION_ATTEMPTS)
       └─ query.explain       LLMClient            skipped when the request sets explain=false
```

The same pipeline answers an MCP client's `ask_data` (`endpoint = 'mcp'`)
and each data step of an analysis run (`endpoint = 'agent'`), through
`api/operations.py` and the agent's `ask_data` tool respectively; the
routes and the MCP tools differ only in how they authenticate and
rate-limit the caller.

Each stage is an OpenTelemetry span under the FastAPI request span.
Typed errors (`core/errors.py`) and database/Redis exceptions bubble up to
the handlers in `main.py`, which map them to client-safe JSON.

## Wiring

- **Settings** (`core/config.py`): every tunable is a field on `Settings`,
  read from the environment once. `get_settings()` caches the instance;
  `create_app(cfg)` stores the one it uses on `app.state.settings`, and
  request code reads it from there. Nothing reads `os.environ` directly.
- **Process-wide clients** (`resources.py`): the SQLAlchemy engine, the
  Redis client and the LLM client (each with its own connection pool) and
  the schema cache are built in the lifespan, not at import, and closed on
  shutdown. A failed startup step still closes them.
- **Dependencies** (`api/deps.py`): the route asks for a `QueryPipeline`,
  assembled per request from `get_llm`, `get_schema_provider`,
  `get_result_cache` and the settings. Assembly is a handful of attribute
  reads; the pools behind them are shared.
- **Operations** (`api/operations.py`): what a client can do (ask a
  question, start or answer a run, read a report), independent of
  transport. The HTTP routes and the MCP tools both call these; each
  transport authenticates and rate-limits the caller itself.
- **Tests** build the app with `create_app(settings, resources_factory=…)`
  to get SQLite, fakeredis and a fake LLM provider, and swap single pieces
  with `app.dependency_overrides`. Nothing patches import paths.

## LLM layer

`services/llm_client.py` has two levels:

- `ChatProvider`: one chat completion against a vendor. Providers register
  by name (`@register_provider("openai")`) and `LLM_PROVIDER` picks one.
  The OpenAI provider keeps a single SDK client per process, with
  `LLM_TIMEOUT_SECONDS` per attempt and `LLM_MAX_RETRIES` retries, with
  jittered backoff, on connection errors, 408/409/429 and 5xx. We retry
  ourselves, not the SDK, because it can't tell a rate limit from a spent
  quota: both are a 429, and `insufficient_quota` fails at once.
- `LLMClient`: the tasks. `generate_sql()` asks for JSON against a strict
  schema and parses it (`services/nl_to_sql.py`); a provider without
  structured output can answer with bare SQL, which the parser accepts
  because the guard validates either way. `explain()` sends a bounded
  sample of rows (`services/explanation.py`). Each task has its own model
  and token cap (`LLM_SQL_*`, `LLM_EXPLAIN_*`), and both return token
  usage, which the pipeline logs per query.

To add a provider, implement `complete()` and `close()` and register it:

```python
@register_provider("acme")
class AcmeProvider:
    name = "acme"

    def __init__(self, cfg: Settings) -> None: ...
    def complete(self, *, system, prompt, model, max_tokens, response_format=None) -> Completion: ...
    def close(self) -> None: ...
```

`POST /api/v1/query/next` takes a `next_cursor` instead: `QueryPipeline.page`
verifies it (signature, expiry, client, scope fingerprint), re-checks the
SQL it carries with the guard, and runs the next page as
`SELECT * FROM (<canonical SQL>) AS aibi_page LIMIT n+1 OFFSET m`. There
is no LLM call and no cache. Pages are consistent only when the query
orders its rows, as most paged questions (top-N, lists) do.

## Controls

| Control | Where | Fails |
|---|---|---|
| Audit log | `services/audit.py`; separate engine, INSERT-only role | open: a failed write is logged and counted (`aibi.audit.failures`), and the request still succeeds |
| Token budgets | `services/budget.py`; Redis counters per UTC day | closed when Redis is down, unless `RATE_LIMIT_FAIL_OPEN=true`; recording never fails a request |
| Cost gate | `services/query_executor.py`; `EXPLAIN (FORMAT JSON)` in the READ ONLY transaction | closed: `422 query_too_expensive`, fed back to self-correction |
| Cursors | `services/cursors.py`; HMAC-SHA256 | closed: `422 invalid_cursor` |
| Client scope | `services/access_policy.py`; row filters via `apply_row_filters` | closed: the guard enforces the client's tables and columns; row filters wrap every table reference after the guard |

A request's tokens are recorded even when it fails (they are spent), from
the `RunRecord` the pipeline fills in as it goes. The audit row is
written from the same record.

## Per-client scoping

`AccessPolicy.scope_for` narrows the global scope per client (cached per
client and global fingerprint): tables, extra redactions, and row
filters. The model sees the narrowed description, the guard checks the
narrowed allowlist, and `apply_row_filters` then rewrites every reference
to a filtered table in the checked SQL into
`(SELECT * FROM t WHERE <filter>) AS <alias>`. That covers joins,
subqueries, CTE bodies and set operations. Whether a name refers to a CTE
or a table follows Postgres's scoping (`visible_cte_names`), so a CTE
named like a table can't hide a read of the real one. The guard uses the
same rule for its allowlist.

Values sampled for the schema description are dropped for row-filtered
tables (they were read across all rows). Views are not rewritten, so keep
views over filtered tables out of that client's `tables`.

## What the model sees

The SQL prompt is built from untrusted-data blocks (`services/nl_to_sql.py`):

| Block | From |
|---|---|
| `<schema>` | The query scope: `table(col TYPE, ...)` lines, each followed by `--` notes with the table comment, column comments, the values of low-cardinality text columns, and foreign keys to other in-scope tables |
| `<glossary>`, `<examples>` | `SEMANTIC_CONTEXT_FILE` (loaded at startup; every example must pass the guard) |
| `<previous_sql>`, `<error>` | Only on a self-correction retry: the failed query and the guard's message or the database's own error text |
| `<question>` | The user's question, always last |

Sample values are read on a short-lived read-only connection when the
scope is (re)built, one `SELECT DISTINCT ... LIMIT n+1` per text column;
a column that can't be read (privileges, timeout) is skipped. Database
error text goes to the model on a retry but never to the client, which
still gets the generic message.

## Self-correction

`QueryPipeline._answer` retries when the guard raises `UnsafeSQLError`
or the database raises an error that maps to `query_failed` (an error in
the query). It does not retry timeouts, outages or the database's
read-only refusals: those are not the model's to fix, and a read-only
refusal means the guard was bypassed. `aibi.query.corrections{outcome}`
counts fixed and failed retries, and each query's log line records its
`attempts`.

## Measuring accuracy

[`evals/`](../evals/README.md) scores golden questions on their results.
CI runs it with recorded answers on every PR; the nightly workflow runs it
against the real model. Compare runs with `--self-correction-attempts 0`
or `--no-semantic-context` to see what each feature is worth.

## Caching

| Cache | Where | Key | Invalidation |
|---|---|---|---|
| Query scope | in process | (one per process) | `SCHEMA_CACHE_TTL_SECONDS` (default 300 s) |
| Responses | Redis | normalised question + scope fingerprint + semantic-context fingerprint + SQL model + row cap | `CACHE_TTL_SECONDS` (default 300 s) |

The scope fingerprint hashes everything that changes an answer (schema,
visible columns and types, redactions, comments, foreign keys, sampled
values), so a schema change produces new
keys rather than stale hits. A schema change reaches the prompt and the
guard within one scope TTL.

The scope is **not** shared through Redis on purpose. It is the SQL
guard's table allowlist, and the guard must not depend on anything a Redis
client could write. Introspection costs a few catalog queries once per
TTL per process, so there is little to gain.

A cached answer stored without an explanation (`explain: false`) is
explained on the next request that wants one, and the entry is upgraded:
one LLM call instead of two.

## Decision: a synchronous pipeline on a sized threadpool (PERF-2)

**Context.** A query makes up to two LLM calls (seconds each) plus a
database round trip. The route is a plain `def`, so Starlette runs it in
AnyIO's worker threadpool; the event loop itself never blocks.

**Options.**

1. Fully async: `AsyncOpenAI`, an async route, `redis.asyncio`, and
   `asyncpg` or psycopg 3 async through SQLAlchemy's asyncio extension.
2. Keep the synchronous stack and size the threadpool deliberately.

**Decision: option 2.** Every blocking call releases the GIL while it
waits on I/O, so threads give real concurrency here. Going async would mean
rewriting the executor (`SET TRANSACTION READ ONLY`, `fetchmany`
truncation), the guard's Postgres integration tests, the rate limiter and
the cache, for no change in what one process can serve: throughput is
bounded by the LLM provider's latency and rate limits, not by thread
overhead, and the per-client rate limit (5 requests per minute by default)
keeps concurrency low.

**Sizing.**

- `WORKER_THREADS` (default 40, AnyIO's default) caps concurrent requests
  per process; extra requests queue.
- `DB_POOL_SIZE` + `DB_MAX_OVERFLOW` (default 5 + 10) caps concurrent
  database work. A request checks a connection out only while its query
  runs (the executor rolls back, which returns it), not during the LLM
  calls, so a pool much smaller than the threadpool is normal. When every
  connection is busy, a query waits up to SQLAlchemy's 30 s pool timeout.
- Scale out with more containers (`WEB_CONCURRENCY=1` each) rather than
  more threads; each container has its own pools.
- The worst case for one request is about
  `2 × LLM_TIMEOUT_SECONDS × (LLM_MAX_RETRIES + 1)` plus backoff; lower
  either setting for tighter latency bounds.

**Revisit when** a single process must hold hundreds of concurrent slow
requests (long-polling, streaming answers), or the provider SDK drops
synchronous support.

**Also added:** `explain: false` on the request skips the second LLM call,
for callers that only need the rows.

## Agent layer

All eight phases are done: durable runs, planned by the model, executed
through tools, with exact metrics, validated findings and a report, two
places where a run waits for a person, an MCP server, and the rename and
2.0.0 release. The design is in
[`todos/02_agentic_data_analyst.md`](todos/02_agentic_data_analyst.md)
and the backlog in
[`todos/02_agentic_data_analyst_todos.md`](todos/02_agentic_data_analyst_todos.md).
It goes **on top of** the request path above and leaves it unchanged. A run
takes a broad objective and produces a plan, then evidence, then exact
metrics, then validated findings, then a report. Its only access to data
is `QueryPipeline.run`, so every control in the table above still applies.
Everything ships behind `AGENT_ENABLED` (default off).

`POST /api/v1/runs` stores the run as `queued`; a worker leases it
(`FOR UPDATE SKIP LOCKED`) and moves it through these states, each
transition checked against `TRANSITIONS` in `agent/models.py`. Every state
that isn't final can also go to `failed` or `cancelled`
(`tests/test_docs.py` checks this diagram against the table):

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> planning
    planning --> needs_input: the objective is ambiguous
    needs_input --> planning: answered
    planning --> awaiting_approval: approval asked for, or over the token threshold
    planning --> executing
    awaiting_approval --> executing: approved
    executing --> replanning: a step failed in a way another question may avoid
    replanning --> awaiting_approval
    replanning --> executing
    executing --> analysing: every step done
    analysing --> reporting: findings validated
    reporting --> completed
    completed --> [*]
```

The run's only way to the business data is through the pipeline above,
under the same roles and guards (I-1):

```mermaid
flowchart LR
    subgraph run [Analysis run, in the worker]
        planner[Planner<br/>LLM] -->|plan: questions and calculations| runner[Runner]
        runner -->|a question, never SQL| askdata[ask_data tool]
        runner -->|an operation on stored rows| compute[compute tool<br/>Decimal, in code]
    end
    askdata --> pipeline[QueryPipeline.run]
    pipeline --> guard[SQL guard]
    guard --> business[(Business tables<br/>read-only role)]
    pipeline -.-> audit[(audit.query_log<br/>INSERT-only role)]
    runner --> state[(agent schema<br/>agent role)]
```

From the stored rows to a report, numbers come from code and words from
the model:

```mermaid
flowchart LR
    evidence[Evidence<br/>rows + the SQL that ran] --> metrics[Metrics<br/>exact, from the rows]
    metrics --> findings[Findings<br/>chosen by code]
    findings --> validate{Recomputed<br/>from the rows?}
    validate -->|no| failed([failed: validation_failed])
    validate -->|yes| narrator[Narrator<br/>LLM writes placeholders]
    narrator --> checks{Narrative checks}
    checks -->|rejected twice, or no LLM| phrases[Fixed phrases]
    checks -->|passed| report[Report data<br/>placeholders filled from metrics]
    phrases --> report
    report --> json[JSON]
    report --> markdown[Markdown]
    report --> html[HTML]
```

### What runs today (Phases 1 to 7)

A run is planned by the model, checked by code, then executed step by
step through read-only tools. A step that fails in a way another
question may avoid sends the run back to the planner, with what it has
learned so far. When the steps are done, code turns the computed metrics
into findings and checks each one against its evidence, and builds a
report from them. A model may write the report's prose, but no number in
it: it writes placeholders, and code fills them in.

| Piece | Where | What it does |
| --- | --- | --- |
| Run API | `api/routes/runs.py`, `schemas/runs.py` | `POST /runs` (202, `Location`, `Idempotency-Key`), `GET /runs` (each with its main finding as `headline`), `/runs/{id}`, `/steps`, `/events?after=`, `/plan` (current and superseded, with reasons), `/evidence` (provenance) and `/evidence/{eid}` (rows), `/metrics`, `/findings` (with their metrics), `/report?format=json\|markdown\|html&profile=` (GET renders the stored report, the last two as downloads; POST makes another profile from it, without a query or a model), `POST /cancel`, `DELETE /runs/{id}` (a finished run, whole), `/oversight` (questions, approvals and the replies), `POST /input` (answers) and `POST /approvals/{aid}` (approve or reject). Mounted only with `AGENT_ENABLED`. Another client's run or evidence is 404 (I-3). |
| MCP | `mcp_server/`, `api/operations.py` | `describe_scope`, `ask_data`, `start_analysis`, `get_run`, `answer_questions`, `decide_plan`, `get_report` (Markdown), each calling the operation its HTTP route calls. Over stdio (`python -m agentic_data_analyst.mcp_server`) as the client whose key is `MCP_API_KEY`; over stateless streamable HTTP at `/mcp` (`MCP_ENABLED`), each request authenticated by `x-api-key`. Rate-limited per tool call where the route is; errors are tool errors starting with the API's code. [`mcp.md`](mcp.md). |
| State | `agent/store.py`, `agent/migrations/` | `agent.runs`, `steps`, `run_events`, `plans`, `evidence`, `metrics`, `findings`, `reports`, `clarifications` and `approvals` via Alembic (`make migrate`, as the owner). Every read is scoped by client. Runner writes need the lease. Plans, evidence, metrics, findings and reports are insert-only: a trigger refuses UPDATE, and DELETE unless the whole run goes. Clarifications and approvals change once, when they are answered or decided; a trigger refuses any later UPDATE. |
| Role | `example/agent_role.sql`, `assert_agent_role_is_safe` | `ai_bi_agent`: SELECT/INSERT/UPDATE on `agent.*` only, and DELETE on `runs`. Checked at API and worker startup (I-4). |
| Worker | `agent/worker.py` | `python -m agentic_data_analyst.agent.worker`: claims with `FOR UPDATE SKIP LOCKED`, renews its lease every lease/3, finishes the current step on SIGTERM and hands the run back. An expired lease is taken over, and the run fails `worker_lost` after `AGENT_MAX_ATTEMPTS`. It also deletes runs past `AGENT_RUN_RETENTION_DAYS`. `AGENT_EXECUTION=inline` runs in the API instead (development only). |
| Planner | `agent/planner.py` | One structured call (`LLMClient.plan`, `LLM_PLAN_MODEL`, schema `analysis_plan`, strict). Static rules; the objective, `as_of`, the client's narrowed scope, glossary, tool catalogue and, on a re-plan, evidence and failure summaries go in `untrusted_block`s (I-8). Code then validates: known tools, valid inputs, dependencies that resolve without cycles, `compute` inputs whose step returns what the operation needs, new step ids, and steps, `ask_data` calls and estimated tokens within what the run has left. One re-prompt with the reasons, then `plan_invalid`. An empty plan with a `limitation` completes the run: "the data can't answer this" is an answer. |
| Tools | `agent/tools/` | A registry of read-only tools (one with side effects is refused) with typed inputs and a closed error set. `describe_scope`: the client's scope and glossary. `ask_data`: a question (never SQL, I-1) through `QueryPipeline.run(explain=False)` in an audited session (`endpoint='agent'`, `run_id`, `step_id`, `request_id = run:<id>`). Its result must fit the step's expected roles (`period`, `segment`, `measure`; `contract.py`), or it is asked once more with the problem spelled out, then fails `contract_mismatch`. |
| Evidence | `agent/tools/ask_data.py`, `agent/summary.py` | Each result is stored with the SQL that ran (row filters applied), assumptions, `truncated`, `source` (llm or cache), `executed_at`, scope and context fingerprints and `sql_model`, capped per run (`AGENT_MAX_EVIDENCE_BYTES`). Cached answers carry when they were computed (an older entry without that is a miss). The planner sees only bounded summaries: columns, roles, row count, exact min/max/sum, first and last rows. |
| Compute | `agent/tools/compute.py`, `agent/periods.py` | A closed set of operations on an earlier step's result: `total`, `share`, `period_change`, `series_change`, `rank`, `summary_stats`. `Decimal` throughout: sums and differences are exact, percentages round half-even to 4 decimals, means to 6. A value that can't be computed is a typed `undefined` (`zero_denominator`, `negative_denominator`, `missing_value`, `no_values`), never inf, NaN or zero. Truncated evidence is refused (`truncated_input`). A missing period is a gap recorded as a caveat, not interpolated; a period still running at `as_of` is a caveat too. If a requested period has no data at all, the run goes back once to ask for it (`insufficient_evidence`). |
| Findings | `agent/findings.py` | Code decides what the metrics show: the largest decrease (`anomaly`), increase, share, a total, or what is undefined (`limitation`). Each finding lists its metrics, headline first, and its evidence; one without either can't be constructed. |
| Validation | `agent/validation.py` | In the `analysing` state. Critical: the evidence is this run's and whole, every metric and rank recomputed from the stored rows by an independent implementation (exact fractions) matches, every percentage names a non-zero denominator. A failure ends the run as `validation_failed` (I-9). Caveats: periods of the objective without data, comparisons outside them, cached answers older than `AGENT_MAX_EVIDENCE_AGE_SECONDS`, and findings that contradict each other. Metrics that no finding cites are recomputed as well, because the report's tables show them. The outcome of every check is a `validation` event, stored with the findings in the transaction that moves the run to `reporting`. |
| Report | `agent/report/build.py`, `models.py`, `tables.py`, `charts.py`, `format.py`, `phrases.py` | In the `reporting` state. A `Report` is data: sections of typed blocks whose text is a list of spans (`text`, `data`, `metric`, `evidence`). A placeholder look-alike inside a segment's name is a `data` span, so it can't be filled in. Tables and Vega-Lite charts (two fixed templates) come from evidence and metrics. Each run stores the `analyst` profile (all sections) with the transition to `completed`; `executive` is a filter of it. Over `AGENT_MAX_REPORT_BYTES`, table rows go first, then charts, then SQL. |
| Narrator | `agent/report/narrator.py`, `checks.py` | One structured call (`LLMClient.narrate`, `LLM_NARRATE_MODEL`) with the findings, their metrics and caveats as `untrusted_block`s. Code rejects: a number not written as `{{m:<id>}}` (digits or words; years of the run, dates and names in the data are allowed), an id the narrator wasn't given, a metric in a sentence about another segment, a recommendation without a finding, and a cited finding whose caveats it doesn't list. Caveats are listed by id and printed word for word by code. Causal wording is a warning, printed in the report. One re-prompt with the reasons; then, or when the LLM, budget or deadline gives out, the report uses fixed phrases and says why (`fallback_reason`). Only a cancel stops a run here. |
| Rendering | `agent/report/render/` | On demand, deterministic. Markdown is canonical, with everything from the run escaped. HTML is one Jinja2 template with autoescape; its own CSP allows only the three version-pinned Vega scripts (SRI) and one hashed inline script, with no `eval`. Charts always have their table next to them, which is also the fallback without JavaScript. Served as an attachment, because the API's own CSP blocks scripts. |
| Runner | `agent/runner.py` | queued → planning → executing → analysing → reporting → completed, with executing → replanning → executing at most `AGENT_MAX_REPLANS` times, after a step fails with `contract_mismatch`, `query_failed`, `unsafe_sql`, `query_too_expensive`, `truncated_input`, `invalid_input` or `insufficient_evidence`. Steps run in dependency order, one at a time, each persisted before the next; re-planned steps get new ids (s3, s4, ...) and may depend on completed ones. Resumes skip completed steps, a run resumed in replanning doesn't plan twice, and one resumed in reporting only writes the report. |
| Clarification | `agent/planner.py`, `RunStore.ask`/`answer` | When the objective has no clear metric, period or segment and the readings would give different answers, the planner may ask instead of planning: at most 2 questions with 2 to 5 suggested answers, once per run, before anything has run. Code rejects questions at any other time. The run goes to `needs_input`; the answers come back to the planner in an `untrusted_block`, and the run to `planning`. |
| Approval | `agent/runner.py`, `RunStore.request_approval`/`decide` | A plan waits in `awaiting_approval` if the request set `plan_approval`, if the run's estimated tokens are over `AGENT_APPROVAL_TOKEN_THRESHOLD` (kind `spend`), or if it replaces a plan that was approved. The estimate is what the run has spent plus `AGENT_ASK_DATA_TOKEN_ESTIMATE` per data question, without the report's text. Approving moves the run to `executing`; rejecting cancels it (`approval_rejected`). Before any step, the runner checks again that the latest approval is an approval, of this version, of exactly this plan, and otherwise fails `not_approved`. |
| Waiting | `RunStore`, `agent/oversight.py` | A waiting run has no lease and can't be claimed, so it holds no worker, and no code in the runner moves it on: only a reply, a cancel or the expiry does, each conditional on the run still waiting, so of two at once one counts. After `AGENT_INPUT_TTL_SECONDS` it is cancelled (`input_expired`, `approval_expired`), by the worker's next poll or the API's next submission or reply. Time spent waiting doesn't count against `AGENT_MAX_RUN_SECONDS`; the run does count as one of the client's active runs. |
| Limits | `agent/budget.py` | Steps, `ask_data` calls, tokens and wall-clock, from settings only (I-5). `GuardedProvider` checks cancellation, the lease and the budget **before every LLM call**, planner calls included, so a cancel stops a self-correction mid-step (I-7). Each tool also has its own timeout. The daily `SpendBudget` still applies, plus an active-runs cap per client. |
| Retries | `core/retry.py`, `RunRunner`, `GuardedProvider` | When the model or a database is unavailable, the run waits and tries again, up to `AGENT_MAX_RETRIES` times (1, 2, 4, then 8 s at most, with jitter), on top of `LLM_MAX_RETRIES`. Each try checks the cancel, lease and budget again, and no wait goes past the deadline. Then it fails as `llm_unavailable` or `dependency_unavailable`. Refusals (`unsafe_sql`, `budget_exhausted`, `plan_invalid`) and a spent quota are never retried; `query_failed` goes to a re-plan. |
| Telemetry | `core/metrics.py`, spans | `agent.run` (linked to the submitting request), `agent.plan`, `agent.step`, `agent.analyse`, `agent.report`, the pipeline's `query.*` under them. `aibi.agent.runs{status,code}`, `.runs.stuck`, `.runs.deleted{reason}`, `.retries{code}`, `.run.duration`, `.steps{tool,outcome}`, `.validations{check,outcome}`, `.run.tokens{task,type}`, `.run.cost`, `.reports{narrative,reason}` (how often the prose falls back, and why), `.report.duration`, `.oversight{kind,outcome}` (what was asked, and how it ended). |
| Evaluation | `evals/agent_cases.toml`, `evals/agent_run.py` | Objectives run as real runs with recorded plans and SQL, scored on status, re-plans, limitation, each evidence's roles and rows, and findings (metric identity and value against the known answers). Reports: every number resolves to a metric, golden Markdown files, and narrators that misbehave in each way above. An ambiguous objective must be asked about and the others must not, and rejected plans must leave no evidence (`make eval-agent-replay`, 100% in CI). Nightly, live, with limits that fail the run and a comparison with the single-question pipeline ([`evals/README.md`](../evals/README.md#nightly)). |

**Who approves.** An API key says which client is calling, not which
person, so `decided_by` and `answered_by` are the client id, and whoever
holds the key can approve what the same key submitted. An approval is
therefore a check on the plan and its cost, not separation of duties. In
the web app, where everyone shares one client, anyone signed in can
approve any run. Naming the person, and deciding who may approve, needs
per-user identity and roles, which are not built yet.

### Operating analysis runs

**Why a run stopped.** Its `error` (code and message) and `/events` say so
to the client. An operator has three views across clients, since
`GET /runs?status=failed` only shows the caller's own:

- the log line `Run <id> ended: failed (...)`, with the code;
- `aibi.agent.runs{status,code}`, on the dashboard below;
- `SELECT id, client_id, error_code, error_message FROM agent.runs WHERE
  status = 'failed' ORDER BY finished_at DESC`, as the owner.

There is no dead-letter queue: a failed run stays where it is, and is
submitted again by its client.

**Dashboard and alerts.** [`example/monitoring/`](../example/monitoring)
has a Grafana dashboard and Prometheus alert rules, for metrics that reach
Prometheus through its OTLP receiver. `aibi.agent.runs.stuck` counts
unfinished runs nobody has worked on for `AGENT_STUCK_SECONDS`; waiting for
a person doesn't count. The API and the worker both report it, so it still
works with no worker up: take the `max`, not the sum.

**Cost.** `usage.by_task` splits a run's tokens into `plan`, `sql` and
`narrate`. With `LLM_PRICES` set, `usage.estimated_cost_usd` is computed at
the prices of the moment; it is null if any model the run used has no
price. It is an estimate: it knows nothing of cached-token discounts. What
caps a run is tokens (`AGENT_MAX_RUN_TOKENS`), not money.

**Retention.** Runs are kept forever unless `AGENT_RUN_RETENTION_DAYS` is
set; the worker then deletes older ones, hourly, 100 at a time. A client
can delete its own finished run. Either way the run goes whole, with its
evidence rows and reports, and can't be restored. The **agent role** does
this: it holds DELETE on `agent.runs` and nothing else. The rest follows by
`ON DELETE CASCADE`, which Postgres runs as the tables' owner, and triggers
refuse to delete an unfinished run, or part of any run, even for the owner.
So that role can remove a finished run, but can't alter one. The audit log
is not touched: which SQL ran, for whom and when, outlives the run. In
`AGENT_EXECUTION=inline` (development) nothing is purged.

**What logs and traces hold.** Ids, codes, counts and the SQL that ran. Not
the objective, questions, answers, comments, prompts, result rows or model
answers, unless `LOG_QUESTIONS=true` (which adds only the questions).
Failed statements are logged without their parameters. The SQL is the
exception to know about: a value someone typed can be in it, as in
`WHERE name = '...'`.

**Load.** `make load-test` runs the API and a worker against a throwaway
Postgres and Redis, with a stub model that takes 1 s per call. On a
developer laptop (2026-12-17), 20 runs from 4 clients, 3 questions each:

| | Quiet | During the runs |
| --- | --- | --- |
| `GET /runs`, p95 | 22 ms | 27 ms |
| `POST /query`, p95 (two model calls) | 2153 ms | 2126 ms |

All 20 completed, in 25 s at the default concurrency of 4. Ten runs
cancelled while ten others ran ended within 0.7 s, with no model call after
the cancel. With 8 at a time and a pool of one connection (`DB_POOL_SIZE=1`,
no overflow) the runs took 16 s and nothing else changed: a run holds a
connection only while a query runs. The queries here are fast; slow ones
will need a larger pool. Model time dominates, so raise
`AGENT_WORKER_CONCURRENCY` first, up to the provider's rate limit.

### Threat model

An analysis run reads text that others wrote and gives it to a model, then
acts on what the model says. We assume the model can be talked into
anything, so nothing below relies on it behaving.

| Attack | Through | What stops it |
| --- | --- | --- |
| Instructions hidden in text | The objective, answers, glossary, table and column comments, sampled values, result rows | All of it goes in tagged blocks that can't be closed from inside, with rules only in the system message (I-8). This lowers the odds; it is not the boundary. |
| Reading what the client may not | SQL the model writes | Every query goes through `QueryPipeline`: the guard (allowed tables, redacted columns, one `SELECT`), the client's row filters, and a read-only role (I-1). |
| Another client's data | "Use client_id=...", in text or in a plan | The client comes from the run's row, set from the API key; tools have no such argument (I-2). Reads of runs are scoped too: 404 (I-3). |
| New abilities | A plan naming `run_sql` or `send_email` | The registry is closed and read-only, inputs are typed, and the plan is refused. |
| Spending more | "Set the budget to ..." | Limits are settings, checked by code before each call (I-5). |
| A false number in the report | A hijacked narrator | Numbers are placeholders that code fills from metrics, and metrics are recomputed from the evidence (I-6, I-9). |
| Script in the report | Names in the data, the narrative | Escaped in every format; the HTML has a CSP, and the web app renders text only. |
| Acting without consent | A plan changed after its approval | The runner compares the plan with the approved one before any step. |
| A hostile MCP caller | Tool arguments from a model that reads the data | The same checks as the API: the client comes from the key, no tool takes a client or SQL, arguments are bounded, and limits and the audit log apply. |

`tests/test_agent_injection.py` covers the first six rows and the
narrator's markup. Half of it checks where hostile text ends up, and half
has the model do what the attacker asks. `tests/test_mcp.py` covers the
last row: another client's run, invalid arguments, the rate limit and a
spent budget, over the SDK's own client.

What remains:

- **The analysis can be steered.** Hostile text in the data can make the
  model ask a different question or word the prose its way. The numbers stay
  true to the data and the SQL is shown, but read a report on data that
  outsiders can write with that in mind.
- **Data goes to the model provider**: sampled values, evidence summaries
  and, for `/query`, sample rows. Redact columns that must not leave.
- **A key is a client, not a person.** See "Who approves" above.
- **An MCP client's model reads the results.** Rows and reports go back to
  a model that may act on them with other tools it has; text in the data
  can try to steer it. This server limits only what it can do here.

The decisions below (D-1 to D-13) were recorded before the code, so they
could be reviewed first. Each one says when to revisit it. The IDs match
the design doc.

## Web app

`web/` is a Next.js app with two screens: Ask (`/query`) and Investigate
(runs). Its server does three things and nothing else:

- **Forwards** (`src/server/forward.ts`). The browser calls
  `/api/v1/...` on the app; the server checks the session, the route
  against a fixed list, and the `Origin` of anything but a `GET`, then
  adds `x-api-key`. Responses keep the API's status, error body and
  request id, and only a few of its headers.
- **Signs people in** (`src/server/oidc.ts`, `session.ts`) with an OpenID
  Connect provider: authorization code with PKCE, then an encrypted,
  `HttpOnly` cookie with the person's name in it. Outside
  `ENV=development` it refuses to start without this.
- **Sends pages** under a strict Content-Security-Policy (`src/proxy.ts`):
  scripts by nonce, no `eval`, no inline styles, nothing from elsewhere.
  Charts compile the stored Vega-Lite specs and run them on Vega's
  expression interpreter, which is what makes the policy possible.

Report text is only ever rendered as text: React components per block
type, with `dangerouslySetInnerHTML` forbidden by lint. Types come from
`web/openapi.json`, an export of the API's schema; a Python test fails
when the export is stale, and `make web-check` when the types are.

A report's order on the page is the app's (`src/lib/report.ts`): the
answer, its chart and what follows from it come first, and how it was
worked out is folded. The words, numbers and charts are the API's. Each
value in a chart names the metric or query result it shows (`trace`), so
a click on it opens the same panel as a click on a figure. Charts in
reports stored before report version 2 have no `trace` and only show
tooltips.

A run that waits shows its questions as a form, or its plan with the
reason, the estimated tokens and two buttons, and how long is left. The
page keeps polling, so a reply from someone else shows up too. Finished
runs keep what was asked and said under "Questions and approvals".

Limits to know about:

- **Answers on the Ask page live in the browser's memory** (the last 20).
  They survive a visit to another page, not a reload: results aren't
  written to the browser's storage, which would outlast a sign-out.
- **All users are one API client.** They share its rate limit (5 requests
  a minute by default: raise `RATE_LIMIT_REQUESTS`), its token budget, its
  active-run limit and its list of runs. Per-user identity is separate,
  later work.
- **The provider decides who may use the app.** Restrict the OIDC client
  there; the app accepts anyone who completes sign-in.
- **A session can't be revoked** before it expires (`SESSION_HOURS`, 8 by
  default), as there is no session store. Changing `SESSION_SECRET` ends
  them all.

## Decision: our own plan-and-execute runner, not a framework (D-1)

**Context.** An investigation is a handful of steps: a few data
questions, some arithmetic, a report. Each run needs a step and cost
bound, it must be inspectable before it runs, and it must survive a
worker restart.

**Options.** (1) LangGraph. (2) A ReAct loop with native tool calling.
(3) Our own runner: one structured LLM call returns a typed plan, and
code validates and executes it.

**Decision: option 3.** The planner returns a `Plan`. Deterministic
checks reject unknown tools, cycles and over-budget plans. The runner
executes the steps in dependency order and checkpoints after each one.
Re-planning is an explicit, bounded transition (`AGENT_MAX_REPLANS`,
default 2). LangGraph would bring the langchain-core dependency tree, an
async-first API next to a deliberately synchronous stack (PERF-2), and a
second persistence layer. A ReAct loop makes the number of steps and the
cost a decision for the model. A stored plan is something a user can read
and approve.

**Revisit when** plans need loops or dynamic fan-out the step graph can't
express, or several cooperating agents become a real requirement.

## Decision: the agent reads data only through `QueryPipeline` (D-2)

**Context.** The guard, scope, row filters, cost gate, budgets and audit
all live on the path from a question to a result. Any second path to the
database would have to repeat all of them, and would drift.

**Options.** (1) A tool that takes SQL from the model and runs it
through the guard. (2) A tool that takes a natural-language sub-question
and calls `QueryPipeline.run`.

**Decision: option 2.** `ask_data(question, expects)` calls
`pipeline.run(question, explain=False)`. `expects` is a result contract
(column roles: period, segment, measure) checked in code. A mismatch gets
one rephrased retry, then a re-plan. No module under `agent/` builds SQL
or opens a connection to the business database, and a test enforces it.

**Revisit when** the same sub-questions keep failing their contracts.
The answer then is a `metric_query` tool over a semantic layer, not raw
SQL.

## Decision: run state in an `agent` schema, through a third role (D-3)

**Context.** The service has two database identities: the read-only query
role and the INSERT-only audit role. Neither can hold run state.

**Decision.** A role, `ai_bi_agent`, gets DML on `agent.*` and nothing
on the business schema or `audit`. It has its own engine
(`AGENT_DATABASE_URL`). The read-only role gets no access to `agent`, and
startup checks verify both directions outside development. Since Phase 6
it may also delete finished runs, whole ([Retention](#operating-analysis-runs)).
The role is
created by an idempotent psql script like the other two. The schema is
the first one in the service that will evolve, so it is managed with
**Alembic**, run as the owner (`make migrate`). The store is written in
SQLAlchemy Core and runs on SQLite, so the unit tests and the 100%
coverage gate stay database-free. Postgres-only code (leasing) is small
and covered by `tests/integration/`.

**Revisit when** never for the role split. Drop Alembic only if the
schema stays trivial.

## Decision: a Postgres-leased worker, inline mode for tests (D-4)

**Context.** A run lasts from tens of seconds to minutes. It must not
hold a request thread (PERF-2), and it must survive a restart.

**Options.** (1) Run inline in the request. (2) Celery or arq on Redis.
(3) A worker that leases rows from `agent.runs`.

**Decision: option 3.** `POST /runs` inserts a `queued` row and returns
`202`. `python -m agentic_data_analyst.agent.worker` (same image, its own
compose service) claims runs with `FOR UPDATE SKIP LOCKED`, renews a
lease by heartbeat, and resumes an expired lease from the last completed
step. `AGENT_EXECUTION=inline` runs the same runner in-process for
development and tests. Redis is fail-open by design in this service, so
it is not a place for durable state.

**Revisit when** one worker needs more than about 10 concurrent runs, or
scheduled runs appear.

## Decision: numbers come from code, prose from the model (D-5)

**Context.** A report's value is its numbers. Checking the model's
numbers after the fact is fragile, because of rounding, units and
paraphrase.

**Decision.** `compute` produces `Metric`s with Decimal values, units,
periods, denominators and evidence ids. The narrator receives metric ids
and formatted values, and must reference them as `{{m:<id>}}`. A validator
rejects narrative with numeric literals outside an allowlist (years,
ordinals) or with ids that don't belong to the run. The renderer fills in
the placeholders. If narration fails validation twice, the report falls
back to template-only prose.

**Revisit when** never. This is the product's core claim.

## Decision: the report is data, formats are renderings (D-6)

**Decision.** A `Report` (sections, claims with metric and evidence refs,
tables, Vega-Lite chart specs, caveats, metadata) is stored as JSON in
`agent.reports`, unique on `(run_id, profile, report_version)`. Markdown
is canonical. HTML comes from Jinja2 with autoescape. Both are rendered
on demand. There is no object storage, no signed URLs and no PDF:
reports are kilobytes, rendering is deterministic, and authorization is
the existing per-client check on a row.

**Revisit when** binary artifacts (PDF, images) are required.

## Decision: new LLM tasks, same client (D-7)

**Decision.** `LLMClient` gains `plan()` and `narrate()`, each with its
own model and token settings (`LLM_PLAN_*`, `LLM_NARRATE_*`). They use
the existing `ChatProvider` and `ResponseFormat` structured output. No
native tool calling: every provider only has to implement `complete()`.
The plan schema is written within strict structured-output rules (every
property required, `additionalProperties: false`), and a test checks it.

**Revisit when** a provider without structured output must be supported.

## Decision: three budget layers (D-8)

**Decision.** (1) The daily `SpendBudget` keeps applying per pipeline
call. (2) A per-run `RunBudget` caps tokens (including NL→SQL and
self-correction), `ask_data` calls, steps, re-plans, wall clock and
evidence bytes, checked before every step and LLM call. (3) An
active-runs-per-client cap at submission. All limits come from
`Settings`. No request, plan or tool output can raise them. An estimate
over `AGENT_APPROVAL_TOKEN_THRESHOLD` waits for approval.

## Decision: an append-only event log per run (D-9)

**Decision.** `agent.run_events (run_id, seq, at, type, payload)` records
transitions, plans, step starts and ends, tool call summaries, approvals,
validation outcomes and errors. It is written in the same transaction as
the state change. The status, plan and history endpoints read from it.
Query-level audit stays in `audit.query_log`, which gains nullable
`run_id` and `step_id` columns. The audit role has no `RETURNING`, so
correlation goes through those columns rather than through row ids.

## Decision: feature flag and versioning (D-10)

**Decision.** With `AGENT_ENABLED=false` (the default), the run routes
aren't mounted and the worker won't start, so existing deployments don't
change. Each agent phase ships as a `feat:` minor release. The rename is
the 2.0.0.

## Decision: rename the product and the import package (D-11)

**Decision.** In the last phase, the repo, distribution, image and README
become `agentic-data-analyst`. The import package first kept its old name,
`ai_bi_analytics`, as renaming it touches every file for a cosmetic gain.

**Status.** Done. 2.0.0 renamed the distribution, the default `APP_NAME`,
the images, the compose project and the README; the GitHub repository
followed. The import package followed in 2.1.1 as `agentic_data_analyst`,
before anyone ran the platform: two names for one thing confused more than
the rename cost, and there were no users' imports or MCP configs to break.
Database, role and container names (`ai_bi_*`) and the `aibi.*` metric
names are unchanged.

## Decision: an MCP server, no MCP client yet (D-12)

**Decision.** An MCP server exposes `describe_scope`, `ask_data`,
`start_analysis`, `get_run` and `get_report` as thin adapters over the
service functions the HTTP routes use: the same principal, budgets and
audit rows. An MCP client is not planned. It would put remote, untrusted
tool descriptions in front of the planner, and no analysis needs an
external tool.

**Status.** Done (Phase 7), in `mcp_server/`, with two more tools,
`answer_questions` and `decide_plan`: a run can stop to ask, and without
them an MCP client couldn't move it on. Over stdio it acts as the client
whose key is `MCP_API_KEY`; over HTTP it is stateless, at `/mcp` in the API
(`MCP_ENABLED`), with every request authenticated by `x-api-key`. A
question asked over MCP is audited with `endpoint = 'mcp'`. How to connect,
and what the tools promise: [`mcp.md`](mcp.md).

**Revisit when** an analysis needs a specific external read-only source.

## Decision: a Next.js web app replaces Streamlit (D-13)

**Context.** The Streamlit demo reruns the whole page on each interaction,
has no URL per run, and can't be made into something users sign in to
without working around the framework. Phase 5 needs forms, approvals and
countdowns. The API authenticates with secret client keys
(`x-api-key`), which a browser must not hold.

**Options.** (1) Keep Streamlit. (2) A static single-page app (React with
Vite). (3) Next.js with TypeScript. (4) SvelteKit.

**Decision: option 3.** It has a server side, so the API key stays there
and the browser talks only to the app; option 2 would need a separate
backend for that. Reports are trees of typed blocks, which map directly
onto React components, with types generated from the OpenAPI schema.
SvelteKit would also work, but React has the larger choice of accessible
components and of people who know it. The cost is a second toolchain (Node)
in CI and a second image. FastAPI remains the only backend: the app's
server forwards requests and holds sessions, with no business logic.

**Status.** Done (Phase 4b); Streamlit is removed. How it works:
[Web app](#web-app).

**Revisit when** the API gets per-user tokens that a browser may hold.
