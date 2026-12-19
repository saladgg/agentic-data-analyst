# The single-question API

The service's foundation, and still fully supported: one natural-language
question in, guarded read-only SQL, rows and an optional explanation out.
Analysis runs ([README](../README.md)) and the MCP server
([mcp.md](mcp.md)) ask their data questions through this same pipeline,
so everything below applies to them too.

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

The pipeline lives in [`services/pipeline.py`](../agentic_data_analyst/services/pipeline.py); the route only wires it up. MCP's `ask_data` and each data step of an analysis run go through the same pipeline. [docs/architecture.md](architecture.md) covers the wiring, the LLM layer, caching, and why the request path is synchronous.

## What keeps it safe and cheap

### NL → SQL with strict guardrails
Generated SQL is parsed into an AST ([sqlglot](https://github.com/tobymao/sqlglot), Postgres dialect) and accepted only if it is exactly one read query (`SELECT`, `UNION`, `WITH … SELECT`) with no write, DDL, `COPY`, `SELECT INTO` or row lock anywhere in the tree, no dangerous functions (`pg_sleep`, `pg_read_file`, `lo_*`, `dblink`, `set_config`, …), and only tables in the configured query scope (`QUERYABLE_SCHEMA` / `QUERYABLE_TABLES`, never system catalogs) without touching `REDACTED_COLUMNS`. The API executes SQL **regenerated from the validated AST**, not the raw model output, so what was checked is exactly what runs. The database enforces this independently: the API connects as a read-only role (`SELECT` only, read-only transactions by default, server-side statement timeout), every query runs in an explicit `READ ONLY` transaction that is always rolled back, and outside `ENV=development` the service refuses to start on a privileged role. See [example/README.md](../example/README.md#four-roles-on-purpose).

### Dynamic schema introspection
Tables and views in the queryable schema are reflected via SQLAlchemy, narrowed to `QUERYABLE_TABLES` with `REDACTED_COLUMNS` removed, and passed to the LLM. The guard enforces that same scope, so the model is never shown anything it can't query, and the reverse. No hard-coded schema strings means no schema drift between code and prompts. The scope is cached in each process for `SCHEMA_CACHE_TTL_SECONDS` (default 5 minutes), so most requests make no catalog queries.

### Self-correction and semantic context
The schema the model sees carries more than column names: table and column comments (`COMMENT ON`), foreign keys between in-scope tables, and the values of low-cardinality text columns (`SCHEMA_SAMPLE_VALUES`, so it filters on `'Electronics'` rather than guessing `'electronics'`). An optional `SEMANTIC_CONTEXT_FILE` adds a glossary of business terms and example question/SQL pairs, each checked by the guard at startup. Redacted columns contribute nothing. Sampled values are sent to the LLM provider, so redact sensitive columns or set `SCHEMA_SAMPLE_VALUES=0`.

When the guard rejects the generated SQL, or the database fails it with an error in the query itself (an unknown column, a type mismatch), the query and the error go back to the model for one more try (`SELF_CORRECTION_ATTEMPTS`). Timeouts, outages and the database's read-only refusals are never retried.

### Controls: audit log, budgets, pagination, cost gate
- **Query audit log.** Every query that reaches the pipeline gets a row in `audit.query_log`, answered, cached or failed. The row records who asked, a hash of the question, the SQL that ran, the outcome code, rows, attempts, latency and tokens. It is written through a separate connection (`AUDIT_DATABASE_URL`) as a role that may only `INSERT`: the query role can't see the log, and the audit role can't read or change it. [`example/audit_role.sql`](../example/audit_role.sql) creates both, and compose runs it on first start.
- **Daily token budgets.** `CLIENT_DAILY_TOKEN_BUDGET` (with per-client overrides) and `GLOBAL_DAILY_TOKEN_BUDGET` cap LLM tokens per UTC day across all replicas (counters in Redis). Over budget the API returns `429 budget_exceeded` with `Retry-After` until midnight UTC. Cache hits and result pages cost nothing and are still served.
- **Pagination.** `limit` sets the page size. A response with more rows carries a `next_cursor`; `POST /api/v1/query/next` returns the following page without another LLM call. Cursors are signed (`CURSOR_SECRET`), expire, are bound to the client they were issued to, and are refused once the schema changes.
- **Cost gate.** With `MAX_QUERY_COST` or `MAX_QUERY_ROWS_ESTIMATE` set, the planner's estimate (`EXPLAIN`) is checked before a query runs, and an expensive query is refused (`422 query_too_expensive`) without touching data. The message names the estimate, so self-correction can try a narrower query. `statement_timeout` remains the backstop.

### Per-client scoping
`ACCESS_POLICY_FILE` ([example](../example/access_policy.toml)) narrows each API client's scope within the global one:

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

### Task-level LLM interface
SQL generation asks the model for JSON against a strict schema: the query, the tables it used, and any assumptions it made about an ambiguous question. The assumptions are returned to the client. SQL generation and explanation each have their own model and output cap (`LLM_SQL_*`, `LLM_EXPLAIN_*`). One SDK client per process carries a timeout (`LLM_TIMEOUT_SECONDS`) and bounded retries (`LLM_MAX_RETRIES`), and token usage is logged per query. Providers register by name, so another backend is one class away ([docs/architecture.md](architecture.md#llm-layer)).

### Redis distributed cache
Identical questions reuse prior responses, ignoring case and whitespace. The key also covers a fingerprint of the query scope, the SQL model and the row cap, so a schema or configuration change never serves a stale answer. The TTL is `CACHE_TTL_SECONDS` (default 5 minutes). This cuts LLM spend and trims p95 latency on repeated dashboard-style traffic. The cache is an optimisation, not a dependency: if Redis errors, the request proceeds uncached and the error is logged and counted.

### Sliding-window rate limiting
Implemented as a Redis Lua script ([`agentic_data_analyst/core/lua/sliding_window_rate_limit.lua`](../agentic_data_analyst/core/lua/sliding_window_rate_limit.lua)) so the check-and-record is atomic across replicas and uses the Redis server's clock. Default policy: 5 requests per minute per client (`RATE_LIMIT_REQUESTS` / `RATE_LIMIT_WINDOW_SECONDS`), keyed on the authenticated client id. `X-Forwarded-For` is honoured only from proxies listed in uvicorn's `FORWARDED_ALLOW_IPS`. Responses carry `X-RateLimit-Limit` / `X-RateLimit-Remaining`, and 429s carry `Retry-After`. If Redis is unreachable the limiter fails closed by default (503), which keeps LLM spend bounded; `RATE_LIMIT_FAIL_OPEN=true` serves requests unthrottled instead.

### Observability
- **Structured logs** ([`core/logging_config.py`](../agentic_data_analyst/core/logging_config.py)):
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
  - `aibi.agent.*` for analysis runs, with a Grafana dashboard and alert rules in [`example/monitoring/`](../example/monitoring);
  - `aibi.mcp.calls` (by tool and outcome) for the MCP server;
  - HTTP and DB-pool metrics from the auto-instrumentation.

Point `OTEL_EXPORTER_OTLP_ENDPOINT` at an OpenTelemetry Collector (or any OTLP backend: Grafana Alloy, Tempo/Mimir, Honeycomb, …). With `OTEL_ENABLED=false` the instrumentation does nothing.

### API-key auth
Each client sends its own key in the `x-api-key` header. The server stores only SHA-256 hashes (`API_KEYS=client_id:hash,...`), compares in constant time against every entry, and identifies the caller for rate limiting and logs. To rotate a key, list the new entry next to the old one, then remove the old. Missing or unknown keys get `401`. Generate a key with `make api-key CLIENT=<id>`. See [`core/security.py`](../agentic_data_analyst/core/security.py). Suitable for internal and service-to-service use; swap in OAuth/JWT for end-user auth.

## Endpoints

Endpoints live under `/api/v1` (the unversioned `/api/query` paths still work, marked deprecated). They require an `x-api-key` header holding a client key (see [API-key auth](#api-key-auth)); the `/api/health` endpoints are open.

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
