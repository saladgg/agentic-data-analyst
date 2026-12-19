# CHANGELOG


## v2.1.1 (2026-12-19)

### Refactoring

- Rename the import package to agentic_data_analyst, and clean up
  ([#32](https://github.com/saladgg/agentic-data-analyst/pull/32),
  [`4a59bce`](https://github.com/saladgg/agentic-data-analyst/commit/4a59bce95007db12b0088ba82b4362035ab6fc98))

* refactor: rename the import package to agentic_data_analyst

The product, distribution and repository became agentic-data-analyst in 2.0.0 (D-11); the package
  kept ai_bi_analytics. No one runs the platform yet, so it follows now with no alias: run commands
  are `python -m agentic_data_analyst.mcp_server` (MCP clients), `agentic_data_analyst.main:app`,
  `agentic_data_analyst.agent.worker` and `agentic_data_analyst.agent.migrate`. Database, role and
  container names and the aibi.* metrics are unchanged.

- Every reference outside the CHANGELOG and the history in docs/todos. - D-11 in
  docs/architecture.md and the README record the change. - Drops agent.models.DESCRIBE_SCOPE, which
  nothing used.

* chore: retire the old products seed script and stale ignores

- example/gen_test_table_data.py seeded a products table of fake data; `make demo-data` loads the
  demo shop the README uses (and replaces that table anyway). The development guide and
  example/README.md now use it for both Docker and host Postgres. - .gitignore drops Poetry and a
  path from before the package existed.


## v2.1.0 (2026-12-19)

### Features

- Trace a figure to its own rows, and configurable compose ports
  ([#31](https://github.com/saladgg/agentic-data-analyst/pull/31),
  [`5f697ff`](https://github.com/saladgg/agentic-data-analyst/commit/5f697ff02e855cd83fd6de129b47a888feb3aa4e))

* fix(web): a figure's trace starts with its own rows, and the report hint says only what can be
  selected

- The trace panel showed a source's first 12 rows, so for Uganda's -83.3% it showed Kenya's. A
  figure's rows now come first: those of its segment (the source's segment column, from its roles),
  then the rest, and the caption says so ("12 of 18 rows, Uganda's first"). A source opened directly
  keeps its order. - A report with no figures said "Select any underlined figure". The hint now
  names figures (and chart points) when there are some, else sources when there are some, else
  nothing.

* feat(compose): the host ports `make docker-up` publishes can be changed

API_HOST_PORT, WEB_HOST_PORT, POSTGRES_HOST_PORT and REDIS_HOST_PORT, set in .env, move what compose
  publishes on 127.0.0.1; the defaults are unchanged (8000, 3000, 5433, 6379). A machine already
  running Redis on 6379 couldn't start the stack.


## v2.0.0 (2026-12-19)

### Features

- Agentic-data-analyst (agentic data analyst phase 8)
  ([#29](https://github.com/saladgg/agentic-data-analyst/pull/29),
  [`d72743f`](https://github.com/saladgg/agentic-data-analyst/commit/d72743f555f05487453e63a063d8d7134445a049))

* feat!: rename to agentic-data-analyst

The product is an analyst now, not a single-question BI backend (D-11).

- Distribution: agentic-data-analyst (pyproject.toml, uv.lock), and the version lookup that reads
  it. - Default APP_NAME, so the OpenTelemetry service name and the MCP server's name:
  agentic-data-analyst. - OpenAPI title: Agentic Data Analyst API. - Image names in the Makefile and
  CI, the web package, and the monitoring examples. - docker-compose.yml has a fixed project name,
  so volumes and networks no longer follow the checkout's directory name.

The import package stays ai_bi_analytics; container, database and role names are unchanged.

BREAKING CHANGE: the project is renamed agentic-data-analyst. Install it under the new distribution
  name. Telemetry reports service.name agentic-data-analyst unless APP_NAME or OTEL_SERVICE_NAME is
  set, so dashboards and alerts filtered on ai-bi-backend need updating. Compose now names its
  project agentic-data-analyst: its volumes are new, so the first `make docker-up` starts with an
  empty database (the old volumes remain under the old project until removed). The single-question
  API of 1.x (/api/v1/query, /query/next, /catalogue) is unchanged.

* feat: demo without a key, demo data and the recorded GIF

- make demo: the web app and the real API on a throwaway Postgres, with the model's answers replayed
  from the recordings. In demo mode an objective or question without a recording says so (an
  objective completes with that limitation), explanations say none is recorded, and reports credit
  "replayed answers", not a model. - make demo-data: loads the demo shop into the compose Postgres,
  so `make docker-up` plus this reproduces the demo with a real key. .env.example now lists those
  four tables in QUERYABLE_TABLES (it listed only products, so the demo couldn't be answered); a
  test ties the two together. - make demo-gif: re-records docs/assets/demo.gif (464 KB) in a real
  browser. - make help is grouped by purpose and lists every target; image names follow the rename.

* fix(llm): a spent quota or a refused request isn't retried as an outage

OpenAI now reports a spent balance as code credit_balance_exhausted (type insufficient_quota). The
  client knew only two codes, so it retried the request, and a run retried again, before telling the
  user to try again shortly.

- A quota error is recognised by its type as well as its code. - The message says what helps: no
  credit left (an operator adds some), a refused request (an operator checks the key and settings),
  or, for what may pass, try again shortly. No account details.

* docs: README rewrite, diagrams, eval results and cleanup (phase 8)

- README: the problem and the demo first, then what it does (the milestone end to end), the
  architecture, the security model (I-1 to I-9 in plain words), how to try it, API examples and
  evaluation. - The single-question material moves to docs/query-api.md; every setting to
  docs/configuration.md; running it, layout, commands, tests and releases to docs/development.md. -
  docs/architecture.md: Mermaid diagrams of the request path, the run's states, the data-access
  boundary and the report pipeline; tests/test_docs.py checks the state diagram against TRANSITIONS.
  - evals/README.md: latest results, and that live-model numbers are not measured yet. - The root
  agentic_data_analyst_todos.md draft is deleted; the backlog's Phase 8 ticked, with what isn't
  done.

### Breaking Changes

- The project is renamed agentic-data-analyst. Install it under the new distribution name. Telemetry
  reports service.name agentic-data-analyst unless APP_NAME or OTEL_SERVICE_NAME is set, so
  dashboards and alerts filtered on ai-bi-backend need updating. Compose now names its project
  agentic-data-analyst: its volumes are new, so the first `make docker-up` starts with an empty
  database (the old volumes remain under the old project until removed). The single-question API of
  1.x (/api/v1/query, /query/next, /catalogue) is unchanged.


## v1.10.0 (2026-12-18)

### Features

- **mcp**: Expose analysis over MCP (agentic data analyst phase 7)
  ([#28](https://github.com/saladgg/agentic-data-analyst/pull/28),
  [`a7c6f64`](https://github.com/saladgg/agentic-data-analyst/commit/a7c6f649ba98ebc9b1fe463203b57319c7e2ed08))

* feat(mcp): expose analysis over MCP (agentic data analyst phase 7)

MCP clients such as Claude Code and Claude Desktop can ask questions and run investigations as one
  API client, through the same controls.

- Tools (MCP-1): describe_scope, ask_data, start_analysis, get_run, answer_questions, decide_plan
  and get_report (Markdown). Each calls the same operation as its HTTP route, now in
  api/operations.py. - Transports: stdio (python -m ai_bi_analytics.mcp_server, acting as the client
  whose key is MCP_API_KEY) and stateless streamable HTTP at /mcp in the API (MCP_ENABLED, off by
  default), each request authenticated by x-api-key against the same key store. - The client's
  scope, row filters, token budgets and active-run cap apply; the rate limit counts tool calls where
  the route counts. Another client's run is run_not_found. Errors are tool errors that start with
  the API's code. Questions are audited as endpoint 'mcp'. - Metric aibi.mcp.calls{tool,outcome}. -
  Tests (MCP-2): the SDK's client over HTTP in both protocol versions and in-process; on Postgres,
  the milestone question investigated over MCP into the same audit log, and a real stdio process.
  The no-SQL import check (I-1) now covers mcp_server/. - docs/mcp.md: set-up for Claude Code,
  Claude Desktop and compose, tool semantics, limits and security assumptions.

* docs: bring the README, Makefile help and docs up to date through phase 7

- README: analysis runs in the intro, overview, features and API usage; every setting in the
  configuration table; the project layout, development commands, integration-test roles and roadmap
  as they are. - Makefile: help grouped, with mcp-stdio, load-test and web-audit. -
  docs/architecture.md: the agent layer through Phase 7, with the MCP server in the component table
  and the threat model. - example/README.md: the fourth (agent) role and the files added since. -
  The general audit's status stamp: complete, released in v1.4.0.


## v1.9.0 (2026-12-17)

### Features

- **agent**: Human oversight and operational maturity (agentic data analyst phases 5–6)
  ([#26](https://github.com/saladgg/agentic-data-analyst/pull/26),
  [`87caca5`](https://github.com/saladgg/agentic-data-analyst/commit/87caca51521498fd594983d45f220c764cdc6257))

* feat(agent): clarification and approvals (agentic data analyst phase 5)

An analysis run can stop and wait for a person, in two places.

- Questions (HITL-1): when an objective has no clear metric, period or segment, the planner may ask
  up to 2 questions before anything runs, each with suggested answers. - Approvals (HITL-2): a plan
  waits if the request asked for it, if its estimated tokens are over
  AGENT_APPROVAL_TOKEN_THRESHOLD, or if it replaces an approved plan. The runner checks that it runs
  exactly the plan that was approved. - A waiting run holds no worker, and is cancelled after
  AGENT_INPUT_TTL_SECONDS. - API: GET /runs/{id}/oversight, POST /runs/{id}/input and POST
  /runs/{id}/approvals/{aid}. - Web app: forms for both, and a record of what was asked and decided.
  - Migration 0005 adds clarifications and approvals.

* feat(agent): resilience, retention and run observability (agentic data analyst phase 6)

- Retries (RELY-1): runs wait and try again when the model or a database is unavailable, within
  their deadline. A spent OpenAI quota fails at once, for /query too. - Crash tests (RELY-2): a
  worker killed mid-step loses no completed step, and only one of two workers claims a run. - Stuck
  runs (RELY-3): a gauge and example alert rules. - Deletion (RELY-4): DELETE /runs/{id}, and
  AGENT_RUN_RETENTION_DAYS for the worker to purge old runs (off by default). Migration 0006 lets
  the agent role delete finished runs, whole, and nothing else. - Cost (RELY-5): tokens by task and
  an estimated cost from LLM_PRICES, and a Grafana dashboard. Failed statements no longer log their
  parameters, which held objectives. - Load and security (RELY-6): make load-test, a
  prompt-injection corpus and a threat model. - Nightly evaluation (EVAL-4): rates, a comparison
  with the single-question pipeline, and limits that fail the run.


## v1.8.0 (2026-12-16)

### Features

- **web**: A Next.js web app that replaces Streamlit (agentic data analyst phase 4b)
  ([#24](https://github.com/saladgg/agentic-data-analyst/pull/24),
  [`ca0f456`](https://github.com/saladgg/agentic-data-analyst/commit/ca0f4565b8744d4d6facd402decf3ed3426fe39d))

Ask questions, run investigations, and follow any figure in a report back to its query and rows. The
  API stays the only backend.

- Server (WEB-2, WEB-3): the browser calls the app, which checks the session, route and origin and
  adds the API key; the key never reaches the browser. Sign-in with OpenID Connect (code and PKCE),
  required outside development. Strict CSP, without eval. - Ask (WEB-4, WEB-9): example questions
  and the data there is to ask about, a list of answers with chart and table side by side, paging,
  and a way on to an investigation. - Investigate (WEB-5, WEB-9): live steps with early figures, a
  report that opens with the answer and its chart, and a panel that traces figures and chart marks
  to their source. - API (WEB-10): GET /api/v1/catalogue lists what a client may query, and each run
  in GET /api/v1/runs has its main finding as headline. - Reports (version 2): charts point at the
  segment the findings name, and each value names its metric or query result. - Explanations are
  asked for as plain text, without Markdown. - Delivery (WEB-7): web image, compose service, CI
  jobs, Dependabot and hooks. Types are generated from the API's OpenAPI schema. - Streamlit, its
  tests and its dependencies are removed (WEB-8).


## v1.7.0 (2026-12-16)

### Features

- **agent**: Exact metrics and evidence-backed reports (agentic data analyst phases 3–4)
  ([#23](https://github.com/saladgg/agentic-data-analyst/pull/23),
  [`2f6edff`](https://github.com/saladgg/agentic-data-analyst/commit/2f6edff53f5449323fe5983d162c7beed189d5ba))

* feat(agent): exact metrics and validated findings (agentic data analyst phase 3)

Code, not the model, now computes what a run's data shows, and checks it before the run can
  complete.

- Compute (CALC-1, CALC-2): a compute tool with a closed set of operations (total, share,
  period_change, series_change, rank, summary_stats) in Decimal. Values that can't be computed are
  typed as undefined. Truncated or unreadable input is refused and leads to a re-plan; missing and
  partial periods are caveats, never interpolated. - Findings (VAL-1): assembled by code from the
  metrics, each with its metrics and evidence. - Validation (VAL-2): every metric is recomputed from
  the stored rows by an independent implementation; a mismatch ends the run as validation_failed.
  One follow-up question when a period has no data. - Storage and API: insert-only agent.metrics and
  agent.findings (migration 0003), GET /runs/{id}/metrics and /findings. - Evals (EVAL-2): five
  cases scored on metric identity and value.

* feat(agent): evidence-backed reports and the Investigate tab (agentic data analyst phase 4)

A completed run now has a report in which every number comes from a stored metric. This is the first
  milestone of the agent roadmap.

- Report (RPT-1, RPT-2): stored as data in insert-only agent.reports (migration 0004), in the
  transaction that completes the run. Tables and Vega-Lite charts come from evidence and metrics.
  Profiles: analyst, and executive as a view of it. - Narrator (RPT-3, RPT-4): LLMClient.narrate
  writes prose with placeholders that code fills in. Invented numbers, foreign ids, figures for the
  wrong segment, uncited recommendations and dropped caveats are rejected; after one retry the
  report uses fixed phrases and says so. - Rendering and API (RPT-5, RPT-6): deterministic Markdown
  and autoescaped HTML with its own CSP and pinned scripts. GET and POST /runs/{id}/report. -
  Validation also recomputes metrics that no finding cites, since the report's tables show them. -
  Streamlit (UX-1): an Investigate tab with live step status, the report, evidence and downloads. -
  Evals (EVAL-3): golden reports, misbehaving narrators, report coverage, and a rubric for human
  review. - Backlog: Phase 4b and decision D-13, a Next.js web app that replaces Streamlit.


## v1.6.0 (2026-12-16)

### Features

- **agent**: Planned multi-step investigations (agentic data analyst phase 2)
  ([#22](https://github.com/saladgg/agentic-data-analyst/pull/22),
  [`e791ffc`](https://github.com/saladgg/agentic-data-analyst/commit/e791ffc2ee2b775347f48823676378ad978e8eef))

* ci: run the checks on PRs only; gate releases on the merged PR's checks

A merge to main is the commit its PR already checked, so lint-test, docker-build and secret-scan no
  longer re-run on the push. On main only release-gate runs: it finds the PR the commit was merged
  from and requires that PR's three checks to have succeeded (main has no branch protection),
  refusing direct pushes. release.yaml still triggers off CI succeeding.

* build(hooks): run the Postgres suite, eval replay and wheel smoke on push

- scripts/ci-postgres.sh (`make test-postgres`): a throwaway postgres:18 with the shipped role
  scripts, the integration suite (no skips) and eval replay, as CI runs them. Skips with a note
  without Docker. - scripts/wheel-smoke.sh (`make wheel-smoke`), also used by CI. - pip-audit runs
  on push only when uv.lock or pyproject.toml changed. - ruff now covers evals/ (it was outside
  `include`, so CI never linted it); fix the one unsorted import it found.

* feat(agent): planned multi-step investigations (agentic data analyst phase 2)

A run is now planned by the model, checked by code and executed through read-only tools, re-planning
  when a step fails in a way another question may avoid.

- Planner (PLAN-1..3): LLMClient.plan with LLM_PLAN_MODEL and a strict analysis_plan schema; static
  rules, everything else in untrusted blocks; tolerant parsing; deterministic validation (tools,
  inputs, dependencies, cycles, reused ids, step/ask_data/token budget) with one re-prompt, then
  plan_invalid. An empty plan with a limitation completes the run. - Tools (TOOL-1..4): a registry
  of read-only tools with a closed error set; describe_scope (the client's narrowed scope via the
  new public QueryPipeline.scope); ask_data (a question, never SQL, through the audited pipeline)
  with a result contract on period/segment/measure roles, one rephrase, then contract_mismatch. -
  Evidence (EVD-1..3): insert-only agent.plans and agent.evidence (migration 0002, triggers refuse
  UPDATE/DELETE), per-run byte cap, full provenance; cache entries carry executed_at and
  QueryResponse gains source/executed_at; bounded Decimal-exact summaries for the planner. - Runner
  (PLAN-4): topological execution, bounded re-planning (AGENT_MAX_REPLANS) with evidence and failure
  summaries, renumbered step ids, resume-safe replanning. - API (RUN-9): GET /runs/{id}/plan,
  /evidence, /evidence/{eid}, all client-scoped; RunResponse gains plan_version and limitation. -
  Evals (EVAL-1): evals/agent_cases.toml and evals/agent_run.py with a task-aware replay provider;
  make eval-agent-replay in CI, the push hook and test-postgres; make eval-agent nightly.


## v1.5.0 (2026-12-14)

### Features

- **agent**: Durable analysis runs (agentic data analyst phases 0–1)
  ([#20](https://github.com/saladgg/agentic-data-analyst/pull/20),
  [`e6b0e4e`](https://github.com/saladgg/agentic-data-analyst/commit/e6b0e4e6f46113e001294c4fd8d003bf8e3d6966))

* docs: agentic data analyst design, backlog and decisions (phase 0)

- docs/todos/02_agentic_data_analyst.md: review of the ChatGPT draft, reuse map, gaps G-1..G-15,
  target design, invariants I-1..I-9 and the baseline (BASE-1; live-model numbers blocked on OpenAI
  quota). - docs/todos/02_agentic_data_analyst_todos.md: phased backlog P0-P8. -
  docs/architecture.md: decisions D-1..D-12 and the planned agent layer. -
  agentic_data_analyst_todos.md: the original draft, kept for reference.

* test(evals): seed a 12-month trend story with known answers (BASE-3)

128 deterministic orders over 2025 with a planted story (Uganda declines -83.3% in H2, Home grows
  +900%, a Tanzania gap in April) and cancelled or pending decoys that reverse it if a query forgets
  the status filter. evals/facts.toml holds portable reference queries for it; all 14 golden cases
  pass unchanged on SQLite and Postgres.

* feat(agent): run model, state store and migrations (RUN-1, RUN-2)

- agent/models.py: run and step states with a static transition table, usage, plans and events. -
  agent/store.py: RunStore in SQLAlchemy Core (SQLite and Postgres). Every read is scoped by client;
  idempotent creation, an active-runs cap, SKIP LOCKED leasing with heartbeats, and lease-guarded
  writes. - Alembic migrations for the agent schema (0001_runs) and `python -m
  ai_bi_analytics.agent.migrate`. - example/agent_role.sql + initdb script: ai_bi_agent may read and
  write agent.* only (no DELETE), revoked from public and audit. - Typed run errors.

* feat(agent): runner, run budget and worker (RUN-3 to RUN-6, RUN-8)

- agent/runner.py: executes a run's fixed plan [ask_data(objective)] through QueryPipeline in an
  audited session; resumes past completed steps; fails worker_lost after AGENT_MAX_ATTEMPTS lease
  expiries. - agent/budget.py: steps, ask_data calls, tokens and wall-clock from settings only.
  GuardedProvider checks cancellation, the lease and the budget before every LLM call, so a cancel
  stops a step mid-way (I-7). - agent/worker.py: concurrent runs, heartbeats, graceful SIGTERM,
  liveness file; `python -m ai_bi_analytics.agent.worker`. - AGENT_* settings (AGENT_ENABLED off by
  default), agent-role safety check, inline mode refused outside development. - Audit log rows carry
  run_id/step_id (audit_role.sql stays idempotent); bind_run sets request_id run:<id>;
  agent.run/agent.step spans and aibi.agent.* metrics.

* feat(api): analysis run endpoints (RUN-7)

POST /api/v1/runs (202 + Location, Idempotency-Key), GET /runs, /runs/{id}, /steps, /events?after=,
  POST /runs/{id}/cancel. Mounted only with AGENT_ENABLED; another client's run is 404 on every
  route. Writes are rate-limited and pre-check the daily budget; inline mode runs the run in a
  background task. Objective cleaning is shared with /query.

* chore(agent): compose, make targets, CI and docs for runs

- Compose: a one-shot migrate service (as the owner) and a worker service; the agent role is created
  at initdb. AGENT_ENABLED defaults to false and a disabled worker exits 0 and stays down. - make
  migrate / make run_worker; AGENT_* settings in .env.example. - CI creates the agent role; Postgres
  integration tests cover role privileges both ways, migrations, SKIP LOCKED claiming and audit run
  columns. - docs: the architecture's agent layer now describes what is built; RUN-1..RUN-8 ticked
  with deviations recorded.


## v1.4.0 (2026-12-01)

### Features

- Evaluation harness, controls, API hygiene and per-client scoping (audit phases 4–5)
  ([#15](https://github.com/saladgg/agentic-data-analyst/pull/15),
  [`ab4f9c3`](https://github.com/saladgg/agentic-data-analyst/commit/ab4f9c3adb6ba5828201ace44729c959dabb9a8d))

* feat(llm): self-correction and semantic context for SQL generation

Audit FEAT-2 and FEAT-3.

- Self-correction: when the guard rejects generated SQL, or the database fails it with an error in
  the query (unknown column, type mismatch), the query and the error go back to the model for
  another try (SELF_CORRECTION_ATTEMPTS, default 1). Timeouts, outages and read-only refusals are
  never retried. The database's own message reaches the model, bounded, but never the client. Adds
  the aibi.query.corrections{outcome} metric and `attempts` in the query log. - Schema text: each
  table line is followed by notes: - table and column comments; - foreign keys between in-scope
  tables; - the distinct values of text columns with at most SCHEMA_SAMPLE_VALUES of them (default
  10). Values are sampled on a short-lived read-only connection when the scope is rebuilt;
  unreadable columns are skipped, and redacted columns contribute nothing. - SEMANTIC_CONTEXT_FILE:
  a TOML glossary and example queries. Each example must pass the guard, and a bad file fails
  startup. - Comments, keys, values and the context file are all in the response cache key. -
  ResultCache.get no longer touches Redis when caching is disabled. - Tests share one set of
  in-memory OpenTelemetry exporters (tests/metric_helpers.py).

* feat(evals): golden-question evaluation harness, in CI and nightly

Audit FEAT-8.

- evals/: - a seeded shop database (with COMMENTs); - 14 golden questions with portable reference
  SQL; - scoring on results rather than SQL text: values normalised; column names, order and extra
  columns tolerated; row order only for top-N cases; - a runner (python -m evals.run). - CI runs
  `make eval-replay` on the Postgres service with recorded model answers and requires 100%. Two
  answers fail first and pass only through self-correction. - .github/workflows/eval.yaml runs `make
  eval` nightly against the real model, fails below 0.8 and uploads the report. It skips with a
  notice until an OPENAI_API_KEY repository secret exists. - --self-correction-attempts 0 and
  --no-semantic-context measure what those features are worth. - evals/ is linted, type-checked and
  under the 100% coverage gate, and is kept out of the wheel and the Docker image.

* docs: evaluation harness, self-correction and semantic context

- evals/README.md: running the harness, how scoring works, adding cases. - docs/architecture.md:
  what the model sees, the retry rules, measuring accuracy. - README and .env.example list the new
  settings. The README notes that sampled values go to the LLM provider. - Backlog: Phase 4a ticked,
  plus the audit-log decision.

* feat(controls): query audit log, daily token budgets, cursor pagination and an EXPLAIN cost gate

Audit FEAT-1, FEAT-9, FEAT-4 and FEAT-5.

- Audit log: - One row in audit.query_log per request that reaches the pipeline: answered, cached,
  paged or failed. Each row records who, a hash of the question, the SQL that ran, the outcome code,
  attempts, rows, latency, tokens and the SQL model. - It is written through AUDIT_DATABASE_URL as a
  role that may only INSERT (example/audit_role.sql; compose runs it on first start). GENERATED
  ALWAYS identity and no RETURNING mean the role needs no SELECT or sequence privilege. The query
  role is refused the schema. - A failed write is counted (aibi.audit.failures), not fatal. - Token
  budgets: - CLIENT_DAILY_TOKEN_BUDGET (with CLIENT_TOKEN_BUDGETS overrides) and
  GLOBAL_DAILY_TOKEN_BUDGET, as Redis counters per UTC day. - Checked before the first LLM call;
  cache hits and pages are free. Over budget returns 429 budget_exceeded with Retry-After to
  midnight UTC. - Tokens are recorded even for failed requests. - Pagination: - `limit` on the
  request, `next_cursor` on the response, and POST /api/query/next. - Cursors are HMAC-signed
  (CURSOR_SECRET), expire, are bound to the client, and are refused once the scope changes. - A page
  re-checks the carried SQL with the guard and runs it wrapped in LIMIT/OFFSET (built from the AST),
  with no LLM call. - Cost gate: with MAX_QUERY_COST / MAX_QUERY_ROWS_ESTIMATE set, EXPLAIN (FORMAT
  JSON) runs in the READ ONLY transaction first. Over a cap returns 422 query_too_expensive, which
  is fed back to self-correction. - AppError can carry response headers (Retry-After). The pipeline
  fills a RunRecord as it goes, which the audit log and the budget both read. - Startup: a
  CURSOR_SECRET under 32 characters is refused. Outside development, a missing CURSOR_SECRET or
  AUDIT_DATABASE_URL is warned about. - CI runs audit_role.sql, and the integration suite proves the
  audit role can only INSERT, pages partition a result, and the cost gate works on real plans.

* docs: audit log, token budgets, pagination and the cost gate

- README covers: - the controls feature section; - the new settings; - `limit`, `next_cursor` and
  /api/query/next in the API usage, and the new error codes. - docs/architecture.md: the request
  path with the audit and budget steps, how pages run, and how each control fails. -
  example/README.md: the third (audit) role and the manual commands for existing volumes. -
  .env.example lists the new settings. - Backlog: Phase 4b ticked, with its deviations.

* fix(security): resolve CTE names with Postgres scoping in the SQL guard

The guard exempted every unqualified table whose name matched any CTE in the statement from the
  table allowlist. Postgres doesn't scope CTE names that way: a non-recursive CTE is not visible
  inside its own body or in the CTEs before it. So in

WITH secrets AS (SELECT * FROM secrets) SELECT * FROM secrets

the inner `secrets` is the real table. The guard passed it with QUERYABLE_TABLES not listing it, and
  the read-only role's schema-wide SELECT then let it run (verified on Postgres 18). This bypassed
  the query scope (SEC-7), not the read-only enforcement (SEC-2).

A table reference now counts as a CTE only if that CTE is visible where the reference appears: -
  earlier CTEs in the same WITH list (all of them, itself included, with RECURSIVE); - the CTEs of
  the query it belongs to, and of every enclosing query.

Tests cover self-shadowing, forward references, CTEs local to a subquery, chained CTEs and recursive
  CTEs.

* feat(api): versioned /api/v1, one error shape, security headers, CORS allowlist and a body size
  limit

Audit FEAT-6.

- Routes: - The query endpoints live under /api/v1. - /api/query and /api/query/next keep working,
  but are left out of the schema and answer with `Deprecation: true` and a `Link` to the successor
  (on errors too). - Health stays unversioned at /api/health. - /docs, /redoc and /openapi.json are
  on in development only, unless DOCS_ENABLED says otherwise. - Every error has the same body,
  {detail, code, request_id}: - HTTP errors map to unauthorized, not_found, method_not_allowed,
  rate_limited or http_error; - validation errors use invalid_request, with a readable `detail` and
  the per-field `errors`. - The query routes declare ErrorResponse for 401/413/422/429/502/503/504
  in OpenAPI. - SecurityHeadersMiddleware (outermost, so even the JSON 500 gets them): - nosniff,
  X-Frame-Options DENY and no-referrer; - a deny-all CSP except on the docs; - Cache-Control
  no-store on /api; - HSTS only when HSTS_MAX_AGE is set. - CORS: off unless CORS_ORIGINS lists
  explicit http(s) origins (no wildcard). No credentials; the rate-limit and request-id headers are
  exposed to browsers. - BodySizeLimitMiddleware (MAX_REQUEST_BYTES, default 64 KiB) returns 413
  request_too_large up front from Content-Length, and for chunked bodies as soon as the stream
  passes the cap. - Tests, the Streamlit demo and its tests use /api/v1.

* feat(access): per-client tables, redactions and row filters

Audit FEAT-7.

- ACCESS_POLICY_FILE (TOML; example/access_policy.toml) gives each client, and an optional
  [default], the tables it may use, extra redacted columns, and a row filter per table. Filters must
  be plain conditions on the table's columns (no subqueries, tables, aggregates or windows) and pass
  the SQL guard; they are validated at startup. - The client's scope is the global one, narrowed
  (cached per client and global fingerprint). It drives the prompt, the guard, the response cache
  key and the cursor fingerprint, so different access never shares a cache entry or a cursor.
  Sampled column values are dropped for row-filtered tables, and foreign keys and comments are
  pruned. - apply_row_filters rewrites every reference to a filtered table in the checked SQL into
  (SELECT * FROM t WHERE <filter>) AS <alias>. That covers joins, subqueries, CTE bodies and set
  operations, using Postgres's CTE scoping so a CTE named like the table can't hide the real read.
  Pages are filtered the same way. - Integration test on Postgres covers a plain read, a shadowing
  CTE and a self-join.

* docs: API hygiene, per-client scoping, and the CTE scoping fix

- README: - the per-client scoping and API hygiene sections; - the new settings; - /api/v1 in every
  example, and the single error shape. - docs/architecture.md: the middleware stack, client scope
  narrowing, how row filters are applied, and CTE scoping. - .env.example: ACCESS_POLICY_FILE,
  DOCS_ENABLED, CORS_ORIGINS, MAX_REQUEST_BYTES and HSTS_MAX_AGE. - Backlog: Phase 5 ticked and the
  post-audit guard fix recorded. The backlog is complete.


## v1.3.0 (2026-11-28)

### Features

- **api**: Query pipeline with injected clients, structured LLM output and a schema cache
  ([#12](https://github.com/saladgg/agentic-data-analyst/pull/12),
  [`22c28ba`](https://github.com/saladgg/agentic-data-analyst/commit/22c28ba56c9d8102ef05d84a148995cbe706b51b))

* feat(api): query pipeline with injected clients, structured LLM output and a schema cache

Phase 3 of the general audit (ARCH-1, ARCH-2, ARCH-3, PERF-1, PERF-2, CQ-2).

- Settings: every tunable is a field (Redis URL and timeouts, DB connect timeout and pool size,
  per-task LLM model and token cap, LLM timeout and retries, schema-cache TTL, worker threads). ENV
  is a Literal, OPENAI_API_KEY a SecretStr, and both URLs stay out of repr. get_settings() replaces
  the import-time singleton. - resources.py builds the engine, Redis client, LLM client and schema
  cache in the lifespan and closes them on shutdown, even if a later startup step fails. Nothing
  connects at import. - QueryPipeline (services/pipeline.py) owns the NL -> SQL -> result flow. The
  route takes it, the session and the rate-limited caller as dependencies. Auth and the rate limit
  run before a session opens. - LLM layer: a ChatProvider registry, and an LLMClient with
  generate_sql() (strict JSON schema: sql, tables_used, assumptions) and explain(), each with its
  own model and token cap. Both return usage, which is logged per query. One SDK client per process,
  with a timeout and bounded retries. - The response gains `assumptions`. The request gains
  `explain` (false skips the second LLM call). A cached answer stored without an explanation is
  explained once and the entry upgraded. - SchemaProvider caches the query scope in process for
  SCHEMA_CACHE_TTL_SECONDS. The scope's fingerprint, the SQL model and the row cap form the response
  cache key. Cached responses are re-validated, and a stale shape is a miss. - Outside development,
  startup now requires OPENAI_API_KEY. - Tests build the app with fakes through create_app(settings,
  resources_factory=...) and use dependency_overrides. Nothing patches import paths. The Product
  model moved to tests/fixtures.

* fix(frontend): stop the demo crashing on small results and show API errors clearly

Audit CQ-3.

- auto_chart read columns 2 and 3 and raised IndexError on 2-3 column results. It now charts the
  first label column against the first numeric one, skips id columns, and draws nothing when no pair
  fits. - The demo POSTs to /api/query; the trailing slash forced a redirect. - ApiError carries the
  API's message, code and request id. 429s mention Retry-After, and validation errors are joined
  into one message. - The page flags truncated results and the model's assumptions, and has an
  "Explain the result" toggle that maps to the new `explain` flag.

* chore(dx): re-enable mypy checks, fix Makefile targets and project URLs

Audit CQ-2 and DX-1.

- mypy runs with union-attr and arg-type enabled again. - `make help` lists the targets that exist.
  Added `make check` (what CI's test job runs). - Removed the `release` target (it depended on a
  missing `publish`) and `tempTarget`. - Fixed `venv_setup`, which backgrounded uv and sourced the
  venv in a throwaway shell. - Fixed `clean`, which treated .pyc and .coverage as directories. It
  now also skips .venv. - The pyproject URLs point at real pages.

* docs: architecture notes, configuration reference and Phase 3 status

- docs/architecture.md covers: - the request path and how clients are wired and injected; - the LLM
  layer and how to add a provider; - both caches and why the scope isn't shared through Redis; - the
  PERF-2 decision to stay synchronous on a sized threadpool. - README: the pipeline diagram, the
  task-level LLM interface, the schema cache, the explain flag and assumptions, and the new
  settings. - .env.example lists the new settings. - Backlog: Phase 3 ticked, with its deviations.

* fix(config): don't refuse to start on .env entries the app doesn't read

pydantic-settings forbids unknown .env keys by default. .env.example has carried REDIS_PASSWORD
  (read by docker compose) since v1.2.0, so `cp .env.example .env` produced a config the app refused
  to load. The same applied to FORWARDED_ALLOW_IPS (uvicorn) and the OTEL_EXPORTER_* variables once
  uncommented. Unknown entries are now ignored. Environment variables were never affected.

Tests load .env.example itself and a .env with those extras.


## v1.2.0 (2026-11-27)

### Features

- **ops**: Health checks, OTLP observability, cache resilience and a hardened container
  ([#11](https://github.com/saladgg/agentic-data-analyst/pull/11),
  [`e98c6c8`](https://github.com/saladgg/agentic-data-analyst/commit/e98c6c8ca9b6df05d06511c36398277951774e81))

* docs(audit): mark ARCH-4 done and split CQ-2 into done and open parts

ARCH-4 shipped with SEC-3 in Phase 0 but was still unticked. CQ-2 was partly done in Phase 1
  (security.py holds the key store, black/isort dropped, the stray noqa removed); the remaining
  sub-items are listed.

* feat(ops): liveness and readiness endpoints, connect timeouts, clean shutdown

OPS-3: /api/health always returned ok, even with Postgres or Redis down, and nothing bounded a
  connection attempt, so a blackholed dependency hung requests on the OS TCP timeout.

- /api/health/live (process up; /api/health kept as an alias) and /api/health/ready (SELECT 1 +
  PING; 503 naming the failed check, details only in the log). Both unauthenticated and outside the
  rate limiter. - Postgres connect_timeout 5 s; Redis socket and connect timeouts 2 s and a periodic
  health check (build_redis_client) - lifespan disposes the DB pool and closes Redis on shutdown -
  Docker HEALTHCHECK on /live using the image's Python (slim has no curl) - compose: pg_isready and
  redis-cli healthchecks; the API waits for service_healthy

Verified in the built image: Docker reports healthy, /ready returns 503 naming redis promptly when
  Redis is absent, and docker stop runs the cleanup.

* feat(ops): structured logs, OTLP traces and metrics across the query pipeline

OPS-2: observability was advertised but not wired. No tracer provider or exporter existed, trace ids
  in logs were always N/A, extra={...} fields were silently dropped by the text formatter, LOG_LEVEL
  was ignored, and there were no metrics.

Logs - LOG_LEVEL applies to root and uvicorn; LOG_FORMAT is json outside development and text in it
  (small in-repo JsonFormatter: one object per line with extras as keys) - ContextLogFilter adds
  trace_id/span_id from the active span next to request_id - questions are logged as a sha256 prefix
  + length unless LOG_QUESTIONS

Traces and metrics (OTEL_ENABLED; standard OTEL_EXPORTER_OTLP_* config, http/protobuf or grpc) -
  tracer and meter providers with service.name/version/environment - FastAPI (health excluded),
  SQLAlchemy and Redis instrumentation - a span per pipeline stage, and a manual LLM span with GenAI
  attributes and token usage (openai 3.x's httpx2 has no instrumentor) - aibi.queries,
  cache.lookups, errors{code}, rate_limit.denials, llm.duration, llm.tokens, query.rows,
  query.truncated - the FastAPI and OTel version comes from package metadata (was 0.1.0)

opentelemetry-instrumentation-sqlalchemy 0.66b2 (latest) declares sqlalchemy < 2.1 and silently
  skipped our 2.1.9. It is instrumented with skip_dep_check (its cursor-execute hooks are unchanged
  in 2.1) plus greenlet, which its setup imports. A test asserts SQL spans exist.

Verified against a real OpenTelemetry Collector: request, stage, LLM, Redis and SQL spans and the
  aibi.* metrics arrived, and a JSON log line's trace_id matched the exported trace.

* fix(ops): make the cache fail open and give the rate limiter an explicit Redis-outage policy

PERF-3: Redis was a hard dependency. Any error in the cache or the limiter failed the whole request,
  even though the cache is only an optimisation. Cache keys were also exact-text, so 'Top 3
  products' and 'top 3 products' never shared an entry.

- cache reads and writes fail open (logged, counted as aibi.cache.lookups{result=error}); corrupt
  entries read as misses. The hit/miss/error metric moved into the cache module, which is the only
  place that can tell them apart. - RATE_LIMIT_FAIL_OPEN, default false: a limiter outage returns
  503 so LLM spend stays bounded; true serves unthrottled and counts aibi.rate_limit.fail_open -
  keys use the case- and whitespace-normalised question plus a separator before the schema text -
  CACHE_TTL_SECONDS (default 300; 0 disables caching)

Tests cover each Redis failure mode, both limiter policies, and a full query succeeding with the
  cache down.

* fix(api): keep rate-limit headers on error responses

The error handlers (SEC-4) build a fresh JSONResponse, which dropped the X-RateLimit-Limit/Remaining
  headers the route had already set. Clients saw them only on success. Found while exercising the
  full compose stack: a 502 from an unreachable LLM had no rate-limit headers.

The route keeps its rate-limit headers on request.state, and the AppError, DBAPIError and RedisError
  handlers copy them onto the error response.

* build(docker): non-root, digest-pinned, demo-free API image; hardened compose

OPS-4 (remainder): - the image runs as USER app (uid/gid 10001); app code is root-owned and
  read-only to it - python:3.14-slim and the build-time uv image are pinned by digest - CMD adds
  --proxy-headers and --timeout-graceful-shutdown 20; worker count via uvicorn's WEB_CONCURRENCY
  (default 1, scale by containers) - HEALTHCHECK --start-interval=2s, so a fresh container turns
  healthy in seconds rather than after the first 30 s interval - the project itself is installed
  (non-editable). OPS-2 reads the version from package metadata, and --no-install-project never
  installed it, so the container crashed at startup while unit tests passed. CI's Docker job now
  starts the image and requires it to turn healthy as uid 10001. - streamlit, pandas, plotly,
  python-dotenv and requests moved to a 'frontend' dependency group (included in dev): 906 MB -> 343
  MB

Compose: - dropped the obsolete version key; ports bound to 127.0.0.1 - Redis requires a password
  (REDIS_PASSWORD; healthcheck via REDISCLI_AUTH) - the API gets in-network DATABASE_URL (read-only
  role) and REDIS_URL, and its start command matches the image's - restart: unless-stopped - source
  bind mount + --reload moved to docker-compose.dev.yml (make docker-up-dev)

Verified with the full stack: every service healthy, /ready ok, Redis refusing unauthenticated
  clients, Postgres showing the API only as ai_bi_readonly, the dev overlay reloading on change;
  Trivy clean.

* docs: record Phase 2 and update the roadmap

The backlog status stamp, the docs/todos index and the README roadmap now reflect Phase 2 (OPS-2,
  OPS-3, OPS-4, PERF-3), the two bugs the full-stack run surfaced, and Phase 3 as next.


## v1.1.0 (2026-11-26)

### Features

- **security**: Harden the request path, add per-client API keys and CI/local gates
  ([#7](https://github.com/saladgg/agentic-data-analyst/pull/7),
  [`e14ca72`](https://github.com/saladgg/agentic-data-analyst/commit/e14ca72c6e34d2caf01e122d9d9c77feba838c1e))

* chore(license): license the project under MIT

Matches the py-authz licensing: an MIT LICENSE file and a README footer linking it. pyproject uses
  the PEP 639 SPDX form (license = "MIT", license-files) rather than the deprecated { text = ... }
  table, so the wheel carries License-Expression: MIT and ships the LICENSE file.

* fix(security): return typed, client-safe errors with request ids

SEC-4: the route wrapped the whole pipeline in 'except Exception' and returned str(exc) as a 400.
  Database hosts, SQL text and provider error details reached clients, and outages were reported as
  client errors.

- core/errors.py: AppError hierarchy carrying status, a stable code and a client-safe message
  (UnsafeSQLError 422, QueryExecutionError 422, QueryTimeoutError 504, LLMUnavailableError 502,
  DependencyUnavailableError 503) - db/errors.py maps driver errors by Postgres SQLSTATE: 57014
  timeout, 25006/42501 read-only policy, 08/53/57P unavailable, and code-less psycopg2 connection
  failures - handlers for AppError, DBAPIError and RedisError log the detail and return {detail,
  code, request_id}; the route's blanket try/except is gone - the OpenAI client wraps provider
  errors and empty completions in LLMUnavailableError - RequestIdMiddleware (pure ASGI, outermost)
  accepts a safe X-Request-ID or generates one, echoes it, adds it to every log line, and turns
  unhandled exceptions into a generic JSON 500 that carries it

Tests assert each status/code mapping, that secrets in exception text never appear in responses but
  do appear in logs, and the request-id edge cases.

* fix(security): bound questions and separate prompt rules from untrusted text

SEC-6: the question was an unbounded str (a megabyte question was forwarded to the LLM), and both
  prompts were one f-string mixing rules, schema, the question and, for explanations, raw database
  rows. That gave attackers a second injection channel through any writable column.

- QueryRequest strips control characters and whitespace and enforces 3..MAX_QUESTION_LENGTH (default
  500) characters; violations are a 422 before any LLM call - BaseLLMClient.complete takes an
  optional system message; rules now go there and untrusted content goes in the user message -
  services/prompting.untrusted_block wraps the question, schema, SQL and result rows in named tags
  and removes any copy of the tag from the content, so it can't close the block early - both rule
  sets tell the model tagged content is data, never instructions; result rows are sent as JSON
  (default=str for Decimal and dates)

This is about cost and answer quality. The SQL guard and the read-only role remain the security
  boundary.

* fix(security): scope the LLM and the SQL guard to an explicit allowlist

SEC-7: every table in the default schema was sent to a third-party LLM and was queryable. Pointed at
  an operational database, users, sessions and payments tables were disclosed and readable.

- QUERYABLE_SCHEMA (default public; also the connection search_path, validated as a plain
  identifier), QUERYABLE_TABLES and REDACTED_COLUMNS (table.column or bare column) settings -
  outside ENV=development the app refuses to start without QUERYABLE_TABLES (new
  core/startup_checks.py, run in lifespan) - schema_loader builds one QueryScope (tables and views,
  allowlist applied, redacted columns removed). It feeds both the prompt and the guard, so the model
  is never shown anything it can't query, and the reverse. This also drops the second introspection
  pass per request. - the guard accepts the configured schema and rejects redacted columns, any
  SELECT * other than COUNT(*), and whole-row references (row_to_json(u)) on restricted tables. It
  is deliberately conservative; database column privileges are the authoritative layer. -
  readonly_role.sql takes an optional schema variable (default public), sets the role's search_path,
  and documents column-level grants

Integration tests on Postgres 18 cover a dedicated schema with a view resolving through search_path,
  and a column-level grant making Postgres refuse both the hidden column and SELECT *.

* fix(security): bound result sets, explanation input and cached responses

SEC-5: queries had no row cap. fetchall() materialised the whole result, which then went into the
  explanation prompt, into Redis and back to the client. One broad question or cartesian join could
  exhaust memory and blow up LLM cost.

- the guard rewrites the outermost LIMIT to MAX_RESULT_ROWS + 1 (default 1000) unless the query
  already asks for fewer; OFFSET is kept and FETCH FIRST, LIMIT ALL and expression limits are
  handled, so Postgres itself stops at the cap - the executor uses fetchmany(cap + 1) as a second
  bound and returns QueryResult(rows, truncated); responses gain row_count and truncated - the
  explanation prompt gets at most EXPLANATION_SAMPLE_ROWS (default 20) plus a row-count line, and
  the rules tell the model not to present a sample as the full answer - responses above
  CACHE_MAX_BYTES (default 512000) are not cached

README documents the bounds, the new response fields, and the error contract from SEC-4. Verified on
  Postgres 18: the capped canonical SQL truncates and reports it.

* feat(auth): per-client hashed API keys with constant-time lookup

SEC-8: one shared static key compared with !=, no rotation path, no caller identity, 422 on a
  missing header, nothing stopping the change-me placeholder in production, and the Streamlit demo
  printed the key to stdout on start.

- API_KEYS=client_id:sha256(key),... : the server stores only hashes, each client has an identity,
  and rotation is two entries side by side (validated on load; duplicate client ids rejected) -
  ApiKeyStore compares against every entry with hmac.compare_digest without stopping early -
  APIKeyHeader security scheme (shown in OpenAPI); missing or unknown keys get 401 with
  WWW-Authenticate: APIKey; the dependency returns a Principal - the legacy API_KEY still works as
  client 'default' (now a SecretStr); outside development it must be 32+ chars and not a placeholder
  (new startup check) - the rate limiter keys on client:<id> for authenticated requests, closing the
  SEC-3 follow-up; logs carry client_id - 'make api-key CLIENT=<id>' / 'python -m
  ai_bi_analytics.core.security' generates a key and its API_KEYS entry - removed the API-key print
  from frontend/api.py

Tests isolate Settings from the process env and the local .env file.

* ci: lint, format-check and type-check the whole repo; add bandit rules

CI-1: ruff and mypy only covered ai_bi_analytics/, so tests, the Streamlit demo and the bootstrap
  scripts drifted (unformatted files, unsorted imports, a deprecated declarative_base, a type
  error).

- make format, format-check and lint cover ai_bi_analytics, tests, frontend and example; mypy's file
  list lives in pyproject - ruff 'S' (flake8-bandit) rules are on everywhere, with per-file ignores
  for test asserts and fixture SQL and for psql/subprocess and random use in example/ - the one
  package assert (row-cap type narrowing) is an explicit check, since python -O strips asserts -
  example models use SQLAlchemy 2 DeclarativeBase; long lines split

* build(deps): clear all known dependency vulnerabilities and add make audit

CI-1: nothing audited dependencies. pip-audit (OSV) found 248 known

vulnerabilities in 13 packages: in the API's runtime path (starlette, urllib3, anyio, idna, certifi,
  pydantic-settings, opentelemetry-api), in the Streamlit demo's tree (pillow, gitpython, tornado),
  and in dev tools (virtualenv, filelock, black).

- relocked with upgrades within the declared constraints. uv.lock had been frozen since it was first
  committed. - streamlit was pinned ==1.55.0, which held pillow below the fixed 13.x; now >=1.55.0,
  resolving to 1.67.0 (verified with Streamlit's AppTest) - openai's unbounded floor resolved to
  3.x; the chat.completions, APIError and APIConnectionError surfaces this code uses are unchanged,
  and the floor is now the tested >=3.60.0 - dropped black and isort; ruff already formats and sorts
  imports - added pip-audit (dev) and 'make audit' - frontend/api.py fails clearly instead of
  sending x-api-key: None (caught by the newer requests stubs)

pip-audit now reports no known vulnerabilities; 287 tests pass, including Postgres integration.

* build(docker): ship an image with no known fixable HIGH/CRITICAL CVEs

Trivy 0.72.0 (CRITICAL/HIGH, fixable only) failed the image on: - libzstd1: Debian fix released
  after the base image was built - msgpack and urllib3 vendored in the base image's system pip,
  which the app never uses - zip, quinn-proto and rustls-webpki inside the uv 0.10.9 binary

It also found 536 MB of uv download cache baked into a layer.

- apt-get upgrade layer, keyed on an APT_CACHE_BUST build arg so CI's layer cache can't pin stale
  packages - system pip uninstalled - uv bind-mounted from its pinned official image for the 'uv
  sync' step only, so it never ships; UV_NO_CACHE so no cache is baked in - CMD runs
  .venv/bin/uvicorn instead of 'uv run' (no runtime re-sync or download; pulled forward from OPS-4)
  - compose uses the same entrypoint and keeps the image's venv behind an anonymous /app/.venv
  volume, which the source bind mount used to hide

Image 1.68 GB -> 906 MB. Trivy exits 0, the container serves /api/health, and the compose-style
  bind-mount startup works.

* ci: Postgres integration, audit, image scan, secret scan, SHA-pinned actions

CI-1 / TEST-1: - lint-test: a Postgres 18 service; the shipped readonly_role.sql creates the
  read-only role, so the integration suite (read-only enforcement, guard output, query scope, row
  cap) runs on every PR, and the step fails if it silently skips - 'make audit' (pip-audit via OSV)
  gates on known dependency CVEs - coverage.xml goes to Coveralls (non-blocking; the 100% gate is
  the real check) - docker-build: builds from a clean checkout with a daily apt cache-bust and scans
  with Trivy (fixable CRITICAL/HIGH fail the build) - secret-scan: gitleaks 8.30.1 over full history
  (clean today) - every action SHA-pinned; workflow token is contents: read - Dependabot for uv,
  GitHub Actions and Docker, weekly, minor/patch grouped

release.yaml already waits for all of CI to pass on main.

* docs: record Phase 1 and document the new workflow and CI gates

The 01 backlog ticks every Phase 1 item and records: - deviations: a LIMIT rewrite instead of a
  subquery wrapper, and a single QUERYABLE_SCHEMA - additions: QueryExecutionError, request ids,
  make api-key, gitleaks - the OPS-4 parts pulled forward by the Trivy work - uv 0.10.9's own CVEs,
  to fix together with menu-yetu - open decisions: v1.0.0 assets, Coveralls, the uv bump

README lists the new make targets, what the integration suite and CI cover, Dependabot, and the
  updated roadmap.

* style: normalise end-of-file newlines

Found by the new end-of-file-fixer hook.

* ci: add pre-commit and pre-push hooks that mirror CI

There were no local hooks (the README claimed a .pre-commit-config.yaml that didn't exist), so
  formatting, lint, typing, CVE and coverage failures only surfaced in CI after a push.

- commit stage: file hygiene, detect-private-key, gitleaks 8.30.1 (same version as CI), actionlint,
  and ruff format, ruff check and mypy run from the project venv via 'uv run', so hooks can't drift
  from CI's tool versions - push stage: 'make audit' and the full test suite with the 100% line +
  branch coverage gate (about 2 s here) - SKIP_DOTENV=1 makes Settings ignore the local .env, so the
  push-stage tests see the same configuration as CI - make hooks-install / hooks-run; README and
  backlog (DX-1) updated

Verified in a scratch clone: a commit with unformatted code and a private key is rejected, and a
  push of untested code (99.33% coverage) is rejected before reaching the remote.


## v1.0.1 (2026-11-26)

### Chores

- **BE-2036**: Rename setup_scripts to example and refresh quick-start docs
  ([`26ce93a`](https://github.com/saladgg/agentic-data-analyst/commit/26ce93aa075d3e223bc00a32433fdc400c733e82))

- Move setup_scripts/{db_user_setup,gen_test_table_data}.py under example/ and rewrite the example
  README with separate Docker vs host-Postgres flows, prerequisites, and a verification snippet. -
  Update the root README directory tree and command snippets to reference the new example/ path (and
  surface db_user_setup.py, which the old tree omitted). - Switch the release workflow's Semantic
  Release step from secrets.CI_TOKEN to the built-in secrets.GITHUB_TOKEN to remove the dependency
  on a custom PAT.

- **DE-1032**: Refresh README and modernize FastAPI/Pydantic v2 idioms
  ([`8b090da`](https://github.com/saladgg/agentic-data-analyst/commit/8b090da7b2d7b40aa01d7c3c10fdb104caa8211a))

- Rewrite README to match the real ai_bi_analytics/ package layout, fix quickstart commands and API
  path, and add Releases, frontend, and ToC sections - Replace deprecated @app.on_event("startup")
  with FastAPI lifespan context manager in main.py - Migrate Settings from inner Config class to
  model_config = SettingsConfigDict (Pydantic v2 idiom)

### Refactoring

- **audit**: Add general audit findings and phased backlog
  ([#6](https://github.com/saladgg/agentic-data-analyst/pull/6),
  [`38b72dd`](https://github.com/saladgg/agentic-data-analyst/commit/38b72dd76b2fd33fe06b700e689966f9f446c52f))

* docs(audit): add general audit findings and phased backlog

Adds docs/todos/ with the 01 general audit pair: findings with evidence (01_general_audit.md) and
  the phased execution checklist (01_general_audit_todos.md), plus an index README.

* fix(build): make clean-clone Docker builds and released wheels work

OPS-1: uv.lock was gitignored while the Dockerfile syncs with --frozen, so docker build failed on
  any fresh clone. The *.dockerignore rule also ignored .dockerignore itself, leaving COPY . . free
  to bake .env, .venv, test.db and .git into an image layer. Commit uv.lock, stop ignoring
  .dockerignore and add one.

PKG-1: [tool.setuptools] packages listed only the top-level package, so the v1.0.0 wheel shipped
  just __init__.py and main.py and could not be imported. Use package discovery, ship the Lua script
  as package data, drop build from runtime deps, use a PEP 440 version (PSR writes it in number
  format), and add a CI step that installs the wheel into a clean venv and imports it.

* fix(security): enforce read-only query execution at the database

SEC-2: read-only was a README claim, not a property of the system. The bootstrap script created the
  app user WITH SUPERUSER, so any SQL-guard bypass ran with full database (and, via COPY TO PROGRAM,
  host) privileges.

Defence in depth that holds even if the SQL guard is bypassed: - every Postgres connection starts
  with default_transaction_read_only and server-side statement / idle-in-transaction timeouts - each
  query runs in an explicit READ ONLY transaction that is always rolled back - outside
  ENV=development the app refuses to boot if its role is SUPERUSER, CREATEROLE, CREATEDB or
  BYPASSRLS (fails closed when the role can't be verified) - example/readonly_role.sql creates a
  least-privilege SELECT-only role with the same defaults pinned on the role; compose creates it on
  first start; db_user_setup.py now creates an owner + read-only role pair and passes values as psql
  variables instead of f-string SQL

Verified against Postgres 18 by tests/integration/test_postgres_readonly.py (skipped unless
  TEST_POSTGRES_*_URL are set): multi-statement writes, a smuggled COMMIT, writable CTEs, GRANT,
  pg_sleep timeout and pg_read_file are all refused.

* fix(security): make the rate limiter actually limit

SEC-3: the limiter could never reject a request. Against a real Redis,

20 rapid requests from one client were all allowed: - the Lua script returned the limit itself when
  the window was full, and the caller only rejected counts above the limit - members were
  whole-second timestamps, so a burst in one second collapsed into a single entry - the bucket key
  came from a client-supplied X-Forwarded-For header, so a new value per request bypassed it
  entirely

The script now returns an explicit {allowed, count, retry_after_ms}, takes time from Redis TIME,
  scores in milliseconds with unique members, and uses PEXPIRE. The bucket is the socket peer
  address (uvicorn applies X-Forwarded-For only from FORWARDED_ALLOW_IPS proxies). 429s carry
  Retry-After and every response carries X-RateLimit-Limit/Remaining. The limit and window are
  settings, and the script loads via importlib.resources instead of a CWD-relative path (ARCH-4).

Tests now run the real Lua via fakeredis[lua]. The hand-written fakes had different semantics and
  hid this bug. The route also exercises the real cache module now. Re-verified against
  redis-server: 5 allowed, 15 blocked, spoofed XFF ignored.

* fix(security): replace substring SQL checks with an AST guard

SEC-1: the validator was four string checks, and it was the only real control between an
  attacker-steerable LLM and the database. Reproduced bypasses: 'SELECT 1; GRANT ...' (only two
  semicolons were rejected), pg_sleep, pg_read_file, lo_import, set_config, and pg_shadow reads.
  With 'SELECT 1; COPY ... TO PROGRAM' and a superuser role, that is host RCE.

The guard now parses with sqlglot (postgres dialect) and accepts only: - exactly one statement whose
  root is SELECT or a set operation - no write, DDL, COPY, GRANT, SET, transaction, SELECT INTO or
  FOR UPDATE/SHARE node anywhere, CTEs included - no dangerous functions (pg_*, lo_*, dblink,
  *_to_xml, set_config, current_setting, sequence functions, ...) - only reflected tables from the
  default schema, never system catalogs

It returns SQL regenerated from the validated AST, and the route executes that instead of the raw
  model output. What was checked is exactly what runs, and comments are dropped.

CQ-1: parsing also fixes false positives. created_at, last_update, 'Delete Key' literals, every CTE,
  and fenced model output were rejected before.

Tests: a 100+ case adversarial/acceptance corpus. Integration tests confirm the canonical SQL runs
  on Postgres 18 with the original meaning, including dollar-quoted payloads staying literals.

* docs(audit): mark Phase 0 shipped and document the new guardrails

README now describes the AST guard (canonical SQL execution), the database-enforced read-only role,
  and the rate limiter's headers, settings and proxy trust. The 01 backlog records what shipped per
  item, where it deviated from the plan, and what stays open (v1.0.0 asset decision, client-id
  keying pending SEC-8).

* docs(readme): document Phase 0 guardrails, configuration and license

- add a Configuration table covering the new DB timeout and rate-limit settings and
  FORWARDED_ALLOW_IPS - getting-started steps now use the read-only role for the API and the owner
  role for seeding - document rate-limit headers and that the returned sql is what ran - document
  the opt-in Postgres integration suite - correct claims that weren't true: pre-commit config,
  Coveralls upload, and OpenTelemetry DB/Redis spans - add the Roadmap section the table of contents
  already linked to - add a proprietary License footer matching pyproject.toml

* docs(audit): point Phase 0 checklist at rewritten commit hashes

* ci: gate releases on green CI and enforce 100% coverage

Coverage: pytest now fails under 100% line AND branch coverage (--cov-branch --cov-fail-under=100,
  mirrored in [tool.coverage]). The suite is at 100% for both (318 statements, 58 branches).

CI: runs on pull requests as well as main. The format step was 'make format', which rewrites files
  and always exits 0; it is now a check-only 'make format-check'.

Release, aligned with menu-yetu's pipeline: - triggers on workflow_run of CI and only when that run
  succeeded on main, instead of racing CI on push (a red build could be released) - releases the
  exact CI-validated SHA (checkout by head_sha, then reattach main so PSR accepts it; a newer main
  fails fast) - serialized with a non-cancelling concurrency group - actions SHA-pinned; uv 0.10.9
  and python-semantic-release 9.21.1 pinned; leftover debug step removed - build_command 'uv lock &&
  uv build' keeps uv.lock's own version in step with each release (committed via assets) and builds
  the wheel and sdist attached to the GitHub release

Dry run of PSR 9.21.1 against v1.0.0 computes 1.0.1 for this branch.

* docs: record CI/release gating and the coverage gate

README explains the CI-gated release flow and the 100% coverage gate. The 01 backlog ticks the CI-1
  and TEST-1 items that shipped and now references Phase 0 commits by subject rather than hash, so
  the references survive history rewrites.


## v1.0.0 (2026-04-25)

### Bug Fixes

- **BE-2034**: Fix semantic release failure
  ([`9061f69`](https://github.com/saladgg/agentic-data-analyst/commit/9061f69e26c757caf2b0263aaea4b0d21ae606be))

- **DT-2025**: Ensure make install* runs against active venv
  ([`15ec9af`](https://github.com/saladgg/agentic-data-analyst/commit/15ec9af11572328481366481823883ef73bd953c))

### Chores

- Improve documentation
  ([`dc2931e`](https://github.com/saladgg/agentic-data-analyst/commit/dc2931e975d7ef775682d273c2e64d898d02a59c))

- Improve project documentation
  ([`14cb025`](https://github.com/saladgg/agentic-data-analyst/commit/14cb0259111997af3c8f067b8936f0ef19f514c2))

### Documentation

- **DT-2026**: Improve technical documentation.
  ([`9a7831e`](https://github.com/saladgg/agentic-data-analyst/commit/9a7831ef678b58059471b7337c20bb9b68a78e76))

### Features

- Add initial versioning support and expand Makefile helpers
  ([`2c41210`](https://github.com/saladgg/agentic-data-analyst/commit/2c41210bd8e7ae4850c1d2fa4362a5f612fb3fef))

- add mypy type checker integration - update ruff configuration (enable more rules, adjust line
  length, etc.) - improve natural language → SQL prompt for better accuracy and robustness -
  introduce basic version bumping helpers in Makefile

- Add rate limiting, caching layer, and dynamic schema introspection
  ([`0499eb9`](https://github.com/saladgg/agentic-data-analyst/commit/0499eb9d1a9dbb7590b47c480b4a6cfcff49881e))

- Implemented SlowAPI-based request rate limiting (5 req/min) - Added TTL-based in-memory caching to
  reduce repeated LLM calls - Introduced dynamic SQL schema introspection via SQLAlchemy inspector -
  Refactored NL→SQL prompt to merge strict generation rules with dynamic schema - Improved logging
  and structured query execution flow

Enhances system robustness, cost control, and production readiness.

- Migrate to Redis-backed rate limiting and distributed caching
  ([`d734a7a`](https://github.com/saladgg/agentic-data-analyst/commit/d734a7a823171c5adf945500184217cf799c8d6c))

- Removed in-memory SlowAPI rate limiting - Implemented Redis fixed-window rate limiter - Replaced
  TTLCache with Redis-based response caching - Extended Docker Compose with Redis service - Improved
  horizontal scalability and persistence

Enhances production readiness and distributed system capability.

- **backend**: Initialize AI-powered BI backend architecture with uv, CI, and Docker support
  ([`3e5a1a8`](https://github.com/saladgg/agentic-data-analyst/commit/3e5a1a891c00ea0c3b416a21a04b82f9bedadfb8))

- scaffold FastAPI application with modular structure - implement AI service layer for LLM-powered
  query analysis - integrate SQLAlchemy with PostgreSQL - configure uv-based dependency management
  and locking - add Makefile for linting, formatting, testing, and Docker workflows - introduce
  Dockerfile optimized for layer caching - configure GitHub Actions CI pipeline - set up ruff,
  black, isort, and pytest tooling - establish clean project structure aligned with backend best
  practices

- **BE-2033**: Add semantic release pipeline based on python semantic release (PSR) package
  ([#5](https://github.com/saladgg/agentic-data-analyst/pull/5),
  [`f0283fa`](https://github.com/saladgg/agentic-data-analyst/commit/f0283fa63916dff0fe17cd98344ab5c94cc60808))

- **core**: Bootstrap production-ready AI BI backend with clean architecture and modern tooling
  ([`7828b26`](https://github.com/saladgg/agentic-data-analyst/commit/7828b26c009df83415cc899d56350f525ee72764))

- design layered backend architecture (API, services, persistence) - integrate LLM-driven analytics
  service layer - configure PostgreSQL via SQLAlchemy ORM - adopt uv for fast, reproducible
  dependency management - add Docker support with optimized build caching - implement CI pipeline
  with linting and testing gates - standardize development workflow via Makefile - enforce
  formatting and static analysis using ruff and black

- **DT-2025**: Add structured logging configuration and OpenTelemetry instrumentation
  ([`0646046`](https://github.com/saladgg/agentic-data-analyst/commit/0646046fd7f806c5e9d9101757e44d420453f53a))

- Introduced centralized logging configuration for FastAPI application - Added environment-aware log
  levels (DEBUG for dev, INFO for production) - Implemented verbose and simple formatters with
  trace/span correlation support - Configured console logging handlers for uvicorn and application
  modules - Integrated OpenTelemetry FastAPI instrumentation for distributed tracing - Prepared
  logging pipeline for OTLP-compatible observability backends

- **DT-2025**: Upgrade Redis rate limiting to Lua sliding-window implementation
  ([`def8d12`](https://github.com/saladgg/agentic-data-analyst/commit/def8d12c7a503666c83f1d8a3df5e19c07d0b177))

- Added Redis Lua script to perform sliding-window rate limiting - Eliminates multi-command pipeline
  in favor of single atomic execution - Reduces network overhead and improves concurrency guarantees
  - Maintains accurate request quotas across distributed API instances

- **FE-2028**: Add minimal Streamlit UI for querying and visualizing results
  ([`edd9477`](https://github.com/saladgg/agentic-data-analyst/commit/edd9477b939848d63c282997a6c7f1aec696dd07))

- Add Streamlit app as frontend interface for /api/query endpoint - Implement question input and API
  integration - Display query results in tabular format - Add automatic chart generation for numeric
  results - Show generated SQL inline under Results section - Include explanation section for query
  insights - Structure frontend into api and utils modules

### Refactoring

- **BE-2032**: Rename repo to ai-bi-analytics
  ([`0b1c014`](https://github.com/saladgg/agentic-data-analyst/commit/0b1c014e2b9b48fbfa7a55076f8abe6d64f17840))
