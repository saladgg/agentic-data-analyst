# AI-Powered Business Intelligence Tool

![FastAPI](https://img.shields.io/badge/FastAPI-Backend-green)
![Python](https://img.shields.io/badge/Python-3.14-blue)
![Redis](https://img.shields.io/badge/Redis-Caching-red)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Database-blue)
![OpenTelemetry](https://img.shields.io/badge/OpenTelemetry-Observability-purple)
![Docker](https://img.shields.io/badge/Docker-Containerized-blue)
[![Coverage Status](https://coveralls.io/repos/github/saladgg/ai-bi-analytics/badge.svg)](https://coveralls.io/github/saladgg/ai-bi-analytics)

A production-grade FastAPI service that turns **natural-language questions into safe, explainable SQL** over PostgreSQL — with strict guardrails, distributed rate limiting, Redis caching, and OpenTelemetry tracing.

---

## Table of Contents

- [Why this exists](#why-this-exists)
- [How it works](#how-it-works)
- [Features](#features)
- [Tech stack](#tech-stack)
- [Project layout](#project-layout)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [API usage](#api-usage)
- [Development workflow](#development-workflow)
- [Releases](#releases)
- [Roadmap](#roadmap)
- [License](#license)

---

## Why this exists

Business users routinely need answers from relational data, but cannot write SQL. Wiring an LLM directly to a database naively introduces real risks:

- SQL injection and destructive statements
- Hallucinated columns, tables, or values
- Unbounded LLM spend
- No way to trace, debug, or audit what ran

This project demonstrates how to ship that capability **safely**: an LLM-backed pipeline wrapped in validation, read-only execution, caching, rate limiting, and observability.

---

## How it works

```
        ┌──────────────┐
        │    Client    │
        └──────┬───────┘
               │  POST /api/v1/query  (x-api-key)
               ▼
        ┌──────────────┐    ┌──────────────────────────┐
        │   FastAPI    │───▶│ Rate limiter (Redis Lua) │
        └──────┬───────┘    └──────────────────────────┘
               ▼
        ┌──────────────────────┐
        │     Query scope      │  introspected, cached in process
        └──────────┬───────────┘
                   ▼
        ┌──────────────┐    ┌──────────────────────────┐
        │ Cache lookup │───▶│ Hit → return cached JSON │
        └──────┬───────┘    └──────────────────────────┘
               │ miss
               ▼
        ┌──────────────────────┐
        │   NL → SQL  (LLM)    │◀─┐ JSON: sql, tables, assumptions
        └──────────┬───────────┘  │
                   ▼              │ rejected or failed:
        ┌──────────────────────┐  │ error fed back,
        │   SQL guard (AST)    │──┤ one retry
        └──────────┬───────────┘  │
                   ▼              │
        ┌──────────────────────┐  │
        │   PostgreSQL exec    │──┘ read-only role
        └──────────┬───────────┘
                   ▼
        ┌──────────────────────┐
        │ Explanation  (LLM)   │  optional (explain: false skips it)
        └──────────┬───────────┘
                   ▼
        ┌──────────────────────┐
        │ Cache write + return │
        └──────────────────────┘

Cross-cutting:  structured logging  •  OpenTelemetry traces and metrics
```

The pipeline lives in [`services/pipeline.py`](ai_bi_analytics/services/pipeline.py); the route only wires it up. [docs/architecture.md](docs/architecture.md) covers the wiring, the LLM layer, caching, and why the request path is synchronous.

---

## Features

### NL → SQL with strict guardrails
Generated SQL is parsed into an AST ([sqlglot](https://github.com/tobymao/sqlglot), Postgres dialect) and accepted only if it is exactly one read query (`SELECT`, `UNION`, `WITH … SELECT`) with no write, DDL, `COPY`, `SELECT INTO` or row lock anywhere in the tree, no dangerous functions (`pg_sleep`, `pg_read_file`, `lo_*`, `dblink`, `set_config`, …), and only tables in the configured query scope (`QUERYABLE_SCHEMA` / `QUERYABLE_TABLES`, never system catalogs) without touching `REDACTED_COLUMNS`. The API executes SQL **regenerated from the validated AST**, not the raw model output, so what was checked is exactly what runs. The database enforces this independently: the API connects as a read-only role (`SELECT` only, read-only transactions by default, server-side statement timeout), every query runs in an explicit `READ ONLY` transaction that is always rolled back, and outside `ENV=development` the service refuses to start on a privileged role. See [example/README.md](example/README.md#two-roles-on-purpose).

### Dynamic schema introspection
Tables and views in the queryable schema are reflected via SQLAlchemy, narrowed to `QUERYABLE_TABLES` with `REDACTED_COLUMNS` removed, and passed to the LLM. The guard enforces that same scope, so the model is never shown anything it can't query, and the reverse. No hard-coded schema strings means no schema drift between code and prompts. The scope is cached in each process for `SCHEMA_CACHE_TTL_SECONDS` (default 5 minutes), so most requests make no catalog queries.

### Self-correction and semantic context
The schema the model sees carries more than column names: table and column comments (`COMMENT ON`), foreign keys between in-scope tables, and the values of low-cardinality text columns (`SCHEMA_SAMPLE_VALUES`, so it filters on `'Electronics'` rather than guessing `'electronics'`). An optional `SEMANTIC_CONTEXT_FILE` adds a glossary of business terms and example question/SQL pairs, each checked by the guard at startup. Redacted columns contribute nothing. Sampled values are sent to the LLM provider, so redact sensitive columns or set `SCHEMA_SAMPLE_VALUES=0`.

When the guard rejects the generated SQL, or the database fails it with an error in the query itself (an unknown column, a type mismatch), the query and the error go back to the model for one more try (`SELF_CORRECTION_ATTEMPTS`). Timeouts, outages and the database's read-only refusals are never retried.

### Controls: audit log, budgets, pagination, cost gate
- **Query audit log.** Every query that reaches the pipeline gets a row in `audit.query_log`, answered, cached or failed. The row records who asked, a hash of the question, the SQL that ran, the outcome code, rows, attempts, latency and tokens. It is written through a separate connection (`AUDIT_DATABASE_URL`) as a role that may only `INSERT`: the query role can't see the log, and the audit role can't read or change it. [`example/audit_role.sql`](example/audit_role.sql) creates both, and compose runs it on first start.
- **Daily token budgets.** `CLIENT_DAILY_TOKEN_BUDGET` (with per-client overrides) and `GLOBAL_DAILY_TOKEN_BUDGET` cap LLM tokens per UTC day across all replicas (counters in Redis). Over budget the API returns `429 budget_exceeded` with `Retry-After` until midnight UTC. Cache hits and result pages cost nothing and are still served.
- **Pagination.** `limit` sets the page size. A response with more rows carries a `next_cursor`; `POST /api/v1/query/next` returns the following page without another LLM call. Cursors are signed (`CURSOR_SECRET`), expire, are bound to the client they were issued to, and are refused once the schema changes.
- **Cost gate.** With `MAX_QUERY_COST` or `MAX_QUERY_ROWS_ESTIMATE` set, the planner's estimate (`EXPLAIN`) is checked before a query runs, and an expensive query is refused (`422 query_too_expensive`) without touching data. The message names the estimate, so self-correction can try a narrower query. `statement_timeout` remains the backstop.

### Per-client scoping
`ACCESS_POLICY_FILE` ([example](example/access_policy.toml)) narrows each API client's scope within the global one:

- which tables it may query;
- extra redacted columns;
- row filters, which can use columns the client can't see.

A filter is applied by rewriting every reference to the table in the executed SQL into a filtered subquery: joins, subqueries, CTE bodies and set operations alike. The model is only shown the client's scope, and the guard enforces the same thing. Each client's scope has its own fingerprint, so cached answers and cursors never cross between clients with different access. For hard tenant isolation, mirror the filters with Postgres row-level security.

### API hygiene
- **Versioning:** endpoints live under `/api/v1`. The old `/api/query` paths still work, but answer with `Deprecation` and `Link` headers.
- **Docs:** `/docs`, `/redoc` and `/openapi.json` are on in development only (`DOCS_ENABLED`).
- **CORS:** off unless `CORS_ORIGINS` lists explicit origins.
- **Security headers:** every response carries them (deny-all CSP, `nosniff`, `X-Frame-Options: DENY`, `no-referrer`), and API responses also carry `Cache-Control: no-store`. HSTS is opt-in (`HSTS_MAX_AGE`).
- **Body size:** bodies over `MAX_REQUEST_BYTES` get `413`.
- **Errors:** every error, including 401, 404, 429 and validation errors, has the same `{detail, code, request_id}` body, and OpenAPI documents it.

### Evaluation harness
[`evals/`](evals/README.md) runs golden questions through the real pipeline against a seeded shop database and scores the returned rows, not the SQL text. CI runs it on every PR with recorded model answers (deterministic, must score 100%); a nightly workflow runs it against the real model. `--self-correction-attempts 0` and `--no-semantic-context` measure what those features are worth. Agent cases (`evals/agent_cases.toml`) run whole analysis runs the same way, with recorded plans and SQL in CI; the nightly run also compares the two and fails on the limits in `evals/thresholds.toml`.

### Task-level LLM interface
SQL generation asks the model for JSON against a strict schema: the query, the tables it used, and any assumptions it made about an ambiguous question. The assumptions are returned to the client. SQL generation and explanation each have their own model and output cap (`LLM_SQL_*`, `LLM_EXPLAIN_*`). One SDK client per process carries a timeout (`LLM_TIMEOUT_SECONDS`) and bounded retries (`LLM_MAX_RETRIES`), and token usage is logged per query. Providers register by name, so another backend is one class away ([docs/architecture.md](docs/architecture.md#llm-layer)).

### Redis distributed cache
Identical questions reuse prior responses, ignoring case and whitespace. The key also covers a fingerprint of the query scope, the SQL model and the row cap, so a schema or configuration change never serves a stale answer. The TTL is `CACHE_TTL_SECONDS` (default 5 minutes). This cuts LLM spend and trims p95 latency on repeated dashboard-style traffic. The cache is an optimisation, not a dependency: if Redis errors, the request proceeds uncached and the error is logged and counted.

### Sliding-window rate limiting
Implemented as a Redis Lua script ([`ai_bi_analytics/core/lua/sliding_window_rate_limit.lua`](ai_bi_analytics/core/lua/sliding_window_rate_limit.lua)) so the check-and-record is atomic across replicas and uses the Redis server's clock. Default policy: 5 requests per minute per client (`RATE_LIMIT_REQUESTS` / `RATE_LIMIT_WINDOW_SECONDS`), keyed on the authenticated client id. `X-Forwarded-For` is honoured only from proxies listed in uvicorn's `FORWARDED_ALLOW_IPS`. Responses carry `X-RateLimit-Limit` / `X-RateLimit-Remaining`, and 429s carry `Retry-After`. If Redis is unreachable the limiter fails closed by default (503), which keeps LLM spend bounded; `RATE_LIMIT_FAIL_OPEN=true` serves requests unthrottled instead.

### Observability
- **Structured logs** ([`core/logging_config.py`](ai_bi_analytics/core/logging_config.py)):
  - JSON (one object per line) outside development, readable text in development.
  - Every line carries `request_id`, `trace_id` and `span_id`, plus structured fields such as `sql`, `row_count` and `client_id`.
  - Questions are logged as a hash and length unless `LOG_QUESTIONS=true`, since they can contain sensitive text.
- **Traces** (`OTEL_ENABLED=true`, exported over OTLP), in a single trace per request:
  - the FastAPI request span, with health probes excluded;
  - a span per pipeline stage (`query.scope`, `query.cache_lookup`, `query.generate_sql`, `query.validate`, `query.execute`, `query.explain`);
  - SQLAlchemy and Redis spans nested under those stages;
  - an LLM span with GenAI attributes and token usage.
- **Metrics** (also OTLP):
  - `aibi.queries` (by source and client), `aibi.cache.lookups` and `aibi.schema_cache.lookups` (hit/miss), `aibi.errors` (by code), `aibi.rate_limit.denials`;
  - `aibi.llm.duration` and `aibi.llm.tokens`;
  - `aibi.query.rows` and `aibi.query.truncated`;
  - `aibi.agent.*` for analysis runs, with a Grafana dashboard and alert rules in [`example/monitoring/`](example/monitoring);
  - HTTP and DB-pool metrics from the auto-instrumentation.

Point `OTEL_EXPORTER_OTLP_ENDPOINT` at an OpenTelemetry Collector (or any OTLP backend: Grafana Alloy, Tempo/Mimir, Honeycomb, …). With `OTEL_ENABLED=false` the instrumentation does nothing.

### API-key auth
Each client sends its own key in the `x-api-key` header. The server stores only SHA-256 hashes (`API_KEYS=client_id:hash,...`), compares in constant time against every entry, and identifies the caller for rate limiting and logs. To rotate a key, list the new entry next to the old one, then remove the old. Missing or unknown keys get `401`. Generate a key with `make api-key CLIENT=<id>`. See [`core/security.py`](ai_bi_analytics/core/security.py). Suitable for internal and service-to-service use; swap in OAuth/JWT for end-user auth.

### Web app
[`web/`](web/README.md) is a Next.js app for asking questions and running investigations. It shows live progress, and any figure in a report can be followed back to its exact value, query and rows. The API key stays on the app's server, and outside development the app needs sign-in with an OpenID Connect provider.

---

## Tech stack

| Layer                  | Technology                                           |
|------------------------|------------------------------------------------------|
| API framework          | FastAPI + Uvicorn                                    |
| Database               | PostgreSQL 18 (via SQLAlchemy 2.x), read-only role   |
| SQL guard              | sqlglot (AST parse + canonical regeneration)         |
| Cache & rate limiting  | Redis 8 (Lua-scripted sliding window)                |
| LLM provider           | OpenAI (abstracted behind `services/llm_client.py`)  |
| Observability          | OpenTelemetry (OTLP traces + metrics), JSON logs     |
| Web app                | Next.js, TypeScript, Tailwind CSS, Vega-Lite         |
| Containerization       | Docker + docker-compose                              |
| Python tooling         | uv, ruff, mypy, pytest, fakeredis                    |
| Release automation     | python-semantic-release (Conventional Commits)       |

---

## Project layout

```
ai-bi-analytics/
├── ai_bi_analytics/              # Application package
│   ├── api/
│   │   ├── deps.py               # Dependencies: settings, clients, auth, rate limit, pipeline
│   │   └── routes/
│   │       ├── query.py          # POST /api/v1/query
│   │       └── health.py         # /api/health/live, /api/health/ready
│   ├── core/
│   │   ├── config.py             # Settings: every tunable, one place
│   │   ├── errors.py             # Typed, client-safe errors
│   │   ├── logging_config.py     # JSON/text logs with request and trace ids
│   │   ├── metrics.py            # OpenTelemetry instruments
│   │   ├── rate_limiter.py       # Redis sliding-window limiter
│   │   ├── redis_client.py
│   │   ├── security.py           # API-key store
│   │   ├── http_hygiene.py       # Security headers, body size limit
│   │   ├── startup_checks.py     # Refuse unsafe production config
│   │   ├── telemetry.py          # OTLP setup
│   │   └── lua/sliding_window_rate_limit.lua
│   ├── db/
│   │   ├── errors.py             # SQLSTATE → typed errors
│   │   └── session.py            # Engine (read-only + timeouts), role guard
│   ├── schemas/query.py          # Request/response models
│   ├── services/
│   │   ├── pipeline.py           # QueryPipeline: the NL → SQL → result flow
│   │   ├── llm_client.py         # Provider registry + task-level LLM client
│   │   ├── nl_to_sql.py          # SQL prompt + structured-answer parsing
│   │   ├── explanation.py        # Explanation prompt
│   │   ├── schema_loader.py      # Query scope (+ comments, FKs, values) and its cache
│   │   ├── semantic_context.py   # Glossary + example queries file
│   │   ├── sql_validator.py      # AST SQL guard (sqlglot)
│   │   ├── query_executor.py     # READ ONLY transaction, always rolled back
│   │   ├── cache.py              # Redis response cache
│   │   ├── audit.py              # Query audit log (INSERT-only role)
│   │   ├── budget.py             # Daily token budgets
│   │   ├── cursors.py            # Signed pagination cursors
│   │   └── access_policy.py      # Per-client tables, redactions, row filters
│   ├── resources.py              # Engine, Redis and LLM clients, built in lifespan
│   └── main.py                   # FastAPI app factory
│
├── evals/                        # Evaluation harness: golden questions, scoring
├── web/                          # Web app (Next.js), its tests and image
├── example/
│   ├── readonly_role.sql         # Least-privilege role the API connects as
│   ├── audit_role.sql            # Audit schema + INSERT-only writer role
│   ├── access_policy.toml        # Example per-client access policy
│   ├── initdb/                   # Compose Postgres first-start hook
│   ├── db_user_setup.py          # Owner + read-only roles on host Postgres
│   └── gen_test_table_data.py    # Seed sample data (owner role)
├── tests/                        # pytest suite
│   └── integration/              # Real-Postgres checks (opt-in)
├── docs/
│   ├── architecture.md           # Wiring, LLM layer, caching, concurrency
│   └── todos/                    # Audit findings + phased backlogs
│
├── Dockerfile
├── .dockerignore                 # Keeps .env, .venv, .git out of images
├── docker-compose.yml            # web + api + worker + postgres + redis
├── Makefile                      # uv-based developer commands
├── pyproject.toml
├── uv.lock                       # Pinned dependency set (Docker uses --frozen)
├── .env.example
├── CHANGELOG.md                  # Generated by semantic-release
└── README.md
```

---

## Getting started

### Prerequisites

- Python **3.12 – 3.14**
- [`uv`](https://github.com/astral-sh/uv) for environment management
- Docker + Docker Compose (for the easy path)
- An OpenAI API key
- Node 24+ and pnpm, only to work on the web app

### 1. Configure environment

Copy [`.env.example`](.env.example) to `.env` and fill it in:

```bash
cp .env.example .env
# then edit .env: API_KEY, DATABASE_URL, OPENAI_API_KEY, ...
```

`DATABASE_URL` must use a **read-only** role. Outside `ENV=development` the API refuses to start if the role is a superuser or can create roles/databases or bypass RLS. See [Configuration](#configuration).

### Option A — Docker (recommended)

Brings up the web app, the API with its worker, Postgres and Redis in one command. The web app is on http://localhost:3000; investigations need `AGENT_ENABLED=true` in `.env`.

```bash
make docker-build
make docker-up       # or: make docker-up-dev (source mounted, auto-reload)

# In another shell, seed sample data (connects as the owner role)
uv run python example/gen_test_table_data.py

make docker-down     # tear down (also removes named volumes)
```

The stack is self-contained:

- The API reaches Postgres (as the read-only role) and Redis by service name, so `.env` only needs your API keys and LLM settings.
- Every port is bound to `127.0.0.1`.
- The web app uses `API_KEY`, or `WEB_API_KEY` if you only set `API_KEYS`.
- Redis requires a password (`REDIS_PASSWORD`, default `redis_dev_pwd`).
- The API starts only once Postgres and Redis report healthy.

The image runs as an unprivileged user (uid 10001), from a digest-pinned base.

The dockerized Postgres listens on host port **5433** (mapped to container 5432). On first start with an empty volume it creates the read-only `ai_bi_readonly` role the API should use. If your `postgres_data` volume predates that, see [example/README.md](example/README.md#which-script-do-i-need) for the one-line fix.

### Option B — Run locally

```bash
# Install uv (one-time)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Set up venv + dev dependencies
make venv_setup
source .venv/bin/activate
make install-dev

# Start a Postgres + Redis somewhere reachable.
# Host-installed Postgres: create the database + owner and read-only roles
python example/db_user_setup.py

make run_local        # uvicorn with --reload on :8000

# Optional — seed sample data (owner role) and launch the web app
SEED_DATABASE_URL=postgresql+psycopg2://ai_bi_owner:owner_pwd@localhost:5432/ai_bi_db \
  python example/gen_test_table_data.py
make web-install
make web-dev API_KEY=<your API_KEY>   # on :3000
```

Run `make help` for the full target list.

---

## Configuration

Settings load from the environment (or `.env`) via [`core/config.py`](ai_bi_analytics/core/config.py).

| Variable | Default | Purpose |
|----------|---------|---------|
| `API_KEYS` | empty | `client_id:sha256(key)` entries, one per client (generate with `make api-key CLIENT=<id>`) |
| `API_KEY` | empty | Legacy single key, authenticates as client `default`. Outside development: 32+ chars, not a placeholder. One of `API_KEYS`/`API_KEY` is required |
| `DATABASE_URL` | — (required) | SQLAlchemy URL; must use a read-only role |
| `ENV` | `development` | `development`, `staging` or `production`. Anything but development enforces the startup checks (read-only role, allowlist, strong keys, LLM key) |
| `DB_STATEMENT_TIMEOUT_MS` | `5000` | Server-side cap per query |
| `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS` | `10000` | Server-side cap on idle open transactions |
| `DB_CONNECT_TIMEOUT_SECONDS` | `5` | Postgres connection attempt timeout |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | `5` / `10` | Connection pool per process |
| `QUERYABLE_SCHEMA` | `public` | The one schema the LLM sees and queries (also the connection's `search_path`) |
| `QUERYABLE_TABLES` | empty | Comma-separated tables/views the LLM may use. **Required outside `ENV=development`**; empty means every table in the schema |
| `REDACTED_COLUMNS` | empty | `table.column` or bare `column` entries hidden from the LLM and rejected by the guard (including `SELECT *` on those tables) |
| `MAX_QUESTION_LENGTH` | `500` | Longest accepted question, in characters |
| `MAX_RESULT_ROWS` | `1000` | Most rows per query; the guard caps `LIMIT`, and responses flag `truncated` |
| `EXPLANATION_SAMPLE_ROWS` | `20` | Rows sent to the LLM for the explanation |
| `CACHE_MAX_BYTES` | `512000` | Larger responses aren't cached |
| `CACHE_TTL_SECONDS` | `300` | Response cache lifetime; `0` disables caching |
| `SCHEMA_CACHE_TTL_SECONDS` | `300` | How long the introspected query scope is reused per process; `0` reads it every request |
| `SCHEMA_SAMPLE_VALUES` | `10` | Text columns with at most this many distinct values have them listed in the prompt; `0` disables. The values go to the LLM provider |
| `SEMANTIC_CONTEXT_FILE` | — | TOML glossary and example queries for the SQL prompt; the web app offers the example questions (format: [`evals/context.toml`](evals/context.toml)) |
| `SELF_CORRECTION_ATTEMPTS` | `1` | Retries after the guard or the database rejects generated SQL, with the error fed back; `0` disables |
| `MAX_QUERY_COST` / `MAX_QUERY_ROWS_ESTIMATE` | `0` / `0` | EXPLAIN cost gate (Postgres): refuse queries whose planner estimate is over these; `0` disables a cap |
| `CURSOR_SECRET` / `CURSOR_TTL_SECONDS` | random per process / `900` | Signs pagination cursors. Set it (32+ chars, the same on every replica) or cursors only work on the replica that issued them |
| `CLIENT_DAILY_TOKEN_BUDGET` / `CLIENT_TOKEN_BUDGETS` | `0` / empty | LLM tokens per client per UTC day (`0` = unlimited); overrides as `client_id:tokens,...` |
| `GLOBAL_DAILY_TOKEN_BUDGET` | `0` | LLM tokens per UTC day across all clients (`0` = unlimited) |
| `ACCESS_POLICY_FILE` | — | Per-client tables, redactions and row filters (TOML; [example](example/access_policy.toml)) |
| `DOCS_ENABLED` | on in development only | Serve `/docs`, `/redoc` and `/openapi.json` |
| `CORS_ORIGINS` | empty | Browser origins allowed to call the API (explicit `http(s)://` origins; no wildcard) |
| `MAX_REQUEST_BYTES` | `65536` | Larger request bodies get `413` |
| `HSTS_MAX_AGE` | `0` | `Strict-Transport-Security` max-age; `0` sends none |
| `AUDIT_DATABASE_URL` / `AUDIT_SCHEMA` | — / `audit` | INSERT-only connection for the query audit log (see [`example/audit_role.sql`](example/audit_role.sql)); unset disables it |
| `RATE_LIMIT_REQUESTS` | `5` | Requests per client per window |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | Sliding-window length |
| `RATE_LIMIT_FAIL_OPEN` | `false` | With Redis unreachable: `false` → 503, `true` → serve unthrottled |
| `REDIS_URL` | `redis://localhost:6379/0` | Cache and rate-limit store (include the password: `redis://:<pw>@host:6379/0`) |
| `REDIS_SOCKET_TIMEOUT_SECONDS` | `2` | Redis connect and read timeout |
| `WEB_CONCURRENCY` | `1` | uvicorn worker processes. Prefer one per container and scale out |
| `WORKER_THREADS` | `40` | Threads serving requests per process ([sizing](docs/architecture.md#decision-a-synchronous-pipeline-on-a-sized-threadpool-perf-2)) |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Proxies uvicorn trusts for `X-Forwarded-For` |
| `LLM_PROVIDER` / `OPENAI_API_KEY` | `openai` / — | LLM backend. Without a key the API starts only in development |
| `LLM_SQL_MODEL` / `LLM_SQL_MAX_TOKENS` | `gpt-4o-mini` / `1000` | Model and output cap for SQL generation |
| `LLM_EXPLAIN_MODEL` / `LLM_EXPLAIN_MAX_TOKENS` | `gpt-4o-mini` / `400` | Model and output cap for explanations |
| `LLM_TIMEOUT_SECONDS` / `LLM_MAX_RETRIES` | `20` / `2` | Per-attempt timeout and retries on transient errors (never on a spent quota) |
| `LOG_LEVEL` | `INFO` | Root and uvicorn log level |
| `LOG_FORMAT` | `json` outside dev, `text` in dev | Log line format |
| `LOG_QUESTIONS` | `false` | Log question text instead of a hash + length |
| `OTEL_ENABLED` | `false` | Export traces and metrics over OTLP. Configure with the standard `OTEL_EXPORTER_OTLP_*` and `OTEL_SERVICE_NAME` variables |

---

## API usage

Query endpoints live under `/api/v1` (the unversioned `/api/query` paths still work, marked deprecated). They require an `x-api-key` header holding a client key (see [API-key auth](#api-key-auth)); the `/api/health` endpoints are open.

### Health

```
GET /api/health/live   →  200 {"status": "ok"}
GET /api/health/ready  →  200 {"status": "ok", "checks": {"database": "ok", "redis": "ok"}}
                          503 {"status": "unavailable", "checks": {"database": "ok", "redis": "error"}}
```

- `live`: the process is serving. The Docker `HEALTHCHECK` uses it. `/api/health` is an alias.
- `ready`: Postgres and Redis both answer. Point load balancers and readiness probes here.

Postgres and Redis connections have short connect timeouts, so an unreachable dependency fails fast with a 503 instead of hanging requests. Shutdown closes both pools cleanly.

### Query

```http
POST /api/v1/query
Content-Type: application/json
x-api-key: <your key>

{
  "question": "What are the top 3 products by revenue?",
  "explain": true,
  "limit": 100
}
```

`explain` is optional (default `true`); `false` skips the explanation's LLM call and returns `"explanation": null`. `limit` is the page size (default and maximum `MAX_RESULT_ROWS`).

Response:

```json
{
  "sql": "SELECT product_name, SUM(revenue) AS total_revenue FROM products GROUP BY product_name ORDER BY total_revenue DESC LIMIT 3;",
  "result": [
    {"product_name": "Product A", "total_revenue": 125000},
    {"product_name": "Product B", "total_revenue":  98000},
    {"product_name": "Product C", "total_revenue":  87000}
  ],
  "row_count": 3,
  "truncated": false,
  "explanation": "The top three products by revenue are Product A, Product B, and Product C based on the total sales recorded in the database.",
  "assumptions": ["\"Top\" means highest total revenue across all time."],
  "next_cursor": null
}
```

When more rows exist than the page holds, `truncated` is `true` and `next_cursor` is set. Fetch the next page with it; no LLM call is made, and the rate limit applies:

```http
POST /api/v1/query/next
Content-Type: application/json
x-api-key: <your key>

{"cursor": "<next_cursor>"}
```

The page response has the same shape, with its own `next_cursor` (`null` on the last page). Cursors expire after `CURSOR_TTL_SECONDS` and only work for the client they were issued to.

`GET /api/v1/catalogue` lists what the calling client may ask about: its tables and columns with their comments, and the example questions from `SEMANTIC_CONTEXT_FILE` that its access covers.

`sql` is the guard's canonical form of the generated query, which is exactly what was executed. `assumptions` lists how the model read anything ambiguous in the question (empty when nothing was). Results are capped at `MAX_RESULT_ROWS`: a query without a smaller `LIMIT` gets `LIMIT MAX_RESULT_ROWS + 1`, and `truncated: true` means more rows existed than were returned.

Every error returns `{"detail", "code", "request_id"}` (validation errors add a per-field `errors` list): `422` for a rejected, failed or too expensive query, an invalid question or an invalid cursor, `401` without a valid key, `413` for an oversized body, `429` when the rate limit (`rate_limited`) or a daily token budget (`budget_exceeded`, with `Retry-After`) is reached, `502` if the LLM is unavailable, `503` if Postgres or Redis is unavailable, and `504` if a query timed out. Every response carries an `X-Request-ID` header (one you send is reused if it's safe), and the same id appears in the server logs.

Every `/api/v1/query` response carries `X-RateLimit-Limit` and `X-RateLimit-Remaining`. Over the limit, the API returns **429** with `Retry-After`.

Interactive docs are served at `/docs` (Swagger) and `/redoc` in development (or with `DOCS_ENABLED=true`).

---

## Development workflow

```bash
make format        # ruff format + ruff --fix (package, tests, example, evals, scripts)
make format-check  # the same, check-only (what CI runs)
make lint          # ruff check (incl. bandit-style S rules) + mypy
make test          # pytest; fails below 100% line + branch coverage
make audit         # pip-audit: known vulnerabilities in locked dependencies
make check         # everything CI's test job runs: format-check, lint, audit, test
make eval-replay   # golden questions with recorded answers (EVAL_DATABASE_URL)
make eval          # golden questions against the real model
make api-key CLIENT=<id>   # generate a client key and its API_KEYS entry
make web-check     # the web app: format, types, lint, tests, build
make web-e2e       # the web app in a browser, against the real API (Docker)
make web-types     # after an API change: regenerate the web app's types
make clean         # wipe caches (.pytest_cache, .ruff_cache, .mypy_cache, ...)
```

### Git hooks (run once per clone)

```bash
make hooks-install   # installs both the pre-commit and pre-push hooks
make hooks-run       # run every hook against all files
```

Hooks catch locally what CI would fail on ([`.pre-commit-config.yaml`](.pre-commit-config.yaml)):

- **On commit** (changed files, a few seconds): file hygiene, private-key detection, gitleaks, actionlint for workflows, and ruff format, ruff lint and mypy from the project venv (so they can't drift from CI's versions).
- **On push** (under a minute): the full test suite with the 100% coverage gate, run with `SKIP_DOTENV=1` and CI's environment so your local `.env` can't make the result differ; `make test-postgres`, which runs the role scripts, the integration suite (no skips allowed) and both eval replays (golden questions, agent cases) on a throwaway `postgres:18` (Docker; skipped with a note without it); `make wheel-smoke`; `make audit` when `uv.lock` or `pyproject.toml` changed; and `make web-check` when `web/` changed.
- CI's image builds, Trivy scans and browser tests have no local hook. Since CI runs only on PRs, install the hooks so a failure shows up before you push.

To bypass the hooks in an emergency, use `git commit --no-verify` or `git push --no-verify`. CI still runs everything.

### Tests

Tests live under [`tests/`](tests/) and run against a SQLite test DB, an in-memory Redis that executes the real Lua script ([fakeredis](https://github.com/cunla/fakeredis-py)), and a fake LLM provider ([`tests/fakes.py`](tests/fakes.py)). The app is built with those clients through `create_app(settings, resources_factory=...)`, and tests swap single pieces with `app.dependency_overrides` rather than patching module paths. `make test` **fails below 100% line and branch coverage**, locally and in CI. When running a subset of tests, pass `--no-cov`.

The integration suite in [`tests/integration/`](tests/integration/) runs against a real PostgreSQL. It covers read-only enforcement, timeouts, the guard's canonical SQL, the query scope on a dedicated schema, column privileges and the row cap. CI runs it on every PR. Locally it is skipped unless both URLs are set, e.g. against the compose Postgres:

```bash
TEST_POSTGRES_OWNER_URL=postgresql+psycopg2://test_user:test_pwd@localhost:5433/ai_bi_db \
TEST_POSTGRES_READONLY_URL=postgresql+psycopg2://ai_bi_readonly:readonly_pwd@localhost:5433/ai_bi_db \
  make test
```

---

## Releases

Versioning and changelog are automated via [python-semantic-release](https://python-semantic-release.readthedocs.io/) using **Conventional Commits**. Tag-allowlist and bump rules live under `[tool.semantic_release]` in [`pyproject.toml`](pyproject.toml):

| Commit type                  | Version bump |
|------------------------------|--------------|
| `feat:`                      | minor        |
| `fix:`, `perf:`, `refactor:` | patch        |
| `BREAKING CHANGE:` footer    | major        |
| `docs:`, `chore:`, `ci:`, `test:`, `style:`, `build:` | none |

Releases are fully automated and gated on CI:

1. A PR runs CI ([`ci.yaml`](.github/workflows/ci.yaml), every action SHA-pinned):
   - format check, lint and mypy across the repo
   - dependency audit
   - tests at 100% line and branch coverage, including the Postgres integration suite
   - wheel smoke test
   - Docker image build with a Trivy scan (fixable CRITICAL/HIGH CVEs fail the build)
   - gitleaks secret scan over the full history
2. On merge, the checks aren't repeated (they ran on that PR). CI's `release-gate` job on `main` only confirms the merged PR's checks all passed, and refuses commits that didn't come from a PR.
3. Only if that gate succeeds does [`release.yaml`](.github/workflows/release.yaml) run semantic-release, on the exact commit CI validated. It bumps the version, re-locks `uv.lock`, updates the changelog, tags, and publishes a GitHub release with the wheel and sdist attached.

Releases are serialized, so two quick merges can't collide. A red build is never released. Dependabot opens weekly update PRs for Python packages, GitHub Actions and the Docker base image, and they go through the same gates.

See [`CHANGELOG.md`](CHANGELOG.md) for the generated history.

---

## Roadmap

Planned work lives in [`docs/todos/`](docs/todos/README.md) as audit findings paired with phased checklists. The current backlog, [`01_general_audit_todos.md`](docs/todos/01_general_audit_todos.md), has shipped:

- **Phase 0:** SQL guard, read-only database, rate limiting, build and packaging.
- **Phase 1:** typed errors, bounded results, prompt separation, allowlisted query scope, per-client API keys, and full CI gates.
- **Phase 2:** liveness and readiness checks, OTLP traces and metrics with JSON logs, a fail-open cache, and a hardened non-root container.
- **Phase 3:** central configuration with clients built at startup, a `QueryPipeline` service with dependency injection, a task-level LLM interface with structured output, schema caching, and the Streamlit fixes.

- **Phase 4a:** an evaluation harness (CI on recorded answers, nightly on the real model), self-correction, and semantic context.

- **Phase 4b:** a query audit log written by an INSERT-only role, daily token budgets, cursor pagination, and an EXPLAIN cost gate.

- **Phase 5:** versioned API with one error shape, security headers, CORS and body limits, and per-client scoping with row filters.

The audit backlog is complete. A post-audit finding, the SQL guard resolving CTE names too loosely, is fixed in the same release.

---

## License

[MIT](LICENSE) © Salad Guyo
