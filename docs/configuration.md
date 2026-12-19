# Configuration

[`.env.example`](../.env.example) has every setting, commented. Settings load from the environment (or `.env`) via [`core/config.py`](../agentic_data_analyst/core/config.py).

| Variable | Default | Purpose |
|----------|---------|---------|
| `API_KEYS` | empty | `client_id:sha256(key)` entries, one per client (generate with `make api-key CLIENT=<id>`) |
| `API_KEY` | empty | Legacy single key, authenticates as client `default`. Outside development: 32+ chars, not a placeholder. One of `API_KEYS`/`API_KEY` is required |
| `DATABASE_URL` | — (required) | SQLAlchemy URL; must use a read-only role |
| `APP_NAME` | `agentic-data-analyst` | Service name in logs, telemetry and the MCP server |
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
| `SEMANTIC_CONTEXT_FILE` | — | TOML glossary and example queries for the SQL prompt; the web app offers the example questions (format: [`evals/context.toml`](../evals/context.toml)) |
| `SELF_CORRECTION_ATTEMPTS` | `1` | Retries after the guard or the database rejects generated SQL, with the error fed back; `0` disables |
| `MAX_QUERY_COST` / `MAX_QUERY_ROWS_ESTIMATE` | `0` / `0` | EXPLAIN cost gate (Postgres): refuse queries whose planner estimate is over these; `0` disables a cap |
| `CURSOR_SECRET` / `CURSOR_TTL_SECONDS` | random per process / `900` | Signs pagination cursors. Set it (32+ chars, the same on every replica) or cursors only work on the replica that issued them |
| `CLIENT_DAILY_TOKEN_BUDGET` / `CLIENT_TOKEN_BUDGETS` | `0` / empty | LLM tokens per client per UTC day (`0` = unlimited); overrides as `client_id:tokens,...` |
| `GLOBAL_DAILY_TOKEN_BUDGET` | `0` | LLM tokens per UTC day across all clients (`0` = unlimited) |
| `ACCESS_POLICY_FILE` | — | Per-client tables, redactions and row filters (TOML; [example](../example/access_policy.toml)) |
| `DOCS_ENABLED` | on in development only | Serve `/docs`, `/redoc` and `/openapi.json` |
| `CORS_ORIGINS` | empty | Browser origins allowed to call the API (explicit `http(s)://` origins; no wildcard) |
| `MAX_REQUEST_BYTES` | `65536` | Larger request bodies get `413` |
| `HSTS_MAX_AGE` | `0` | `Strict-Transport-Security` max-age; `0` sends none |
| `AUDIT_DATABASE_URL` / `AUDIT_SCHEMA` | — / `audit` | INSERT-only connection for the query audit log (see [`example/audit_role.sql`](../example/audit_role.sql)); unset disables it |
| `RATE_LIMIT_REQUESTS` | `5` | Requests per client per window |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | Sliding-window length |
| `RATE_LIMIT_FAIL_OPEN` | `false` | With Redis unreachable: `false` → 503, `true` → serve unthrottled |
| `REDIS_URL` | `redis://localhost:6379/0` | Cache and rate-limit store (include the password: `redis://:<pw>@host:6379/0`) |
| `REDIS_SOCKET_TIMEOUT_SECONDS` | `2` | Redis connect and read timeout |
| `WEB_CONCURRENCY` | `1` | uvicorn worker processes. Prefer one per container and scale out |
| `WORKER_THREADS` | `40` | Threads serving requests per process ([sizing](architecture.md#decision-a-synchronous-pipeline-on-a-sized-threadpool-perf-2)) |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Proxies uvicorn trusts for `X-Forwarded-For` |
| `LLM_PROVIDER` / `OPENAI_API_KEY` | `openai` / — | LLM backend. Without a key the API starts only in development |
| `LLM_SQL_MODEL` / `LLM_SQL_MAX_TOKENS` | `gpt-4o-mini` / `1000` | Model and output cap for SQL generation |
| `LLM_EXPLAIN_MODEL` / `LLM_EXPLAIN_MAX_TOKENS` | `gpt-4o-mini` / `400` | Model and output cap for explanations |
| `LLM_PLAN_MODEL` / `LLM_PLAN_MAX_TOKENS` | `gpt-4o-mini` / `1500` | Model and output cap for an analysis run's planner |
| `LLM_NARRATE_MODEL` / `LLM_NARRATE_MAX_TOKENS` | `gpt-4o-mini` / `1500` | Model and output cap for a report's narrative |
| `LLM_PRICES` | — | USD per million tokens by model (JSON), for a run's estimated cost; unset, no estimate |
| `LLM_TIMEOUT_SECONDS` / `LLM_MAX_RETRIES` | `20` / `2` | Per-attempt timeout and retries on transient errors (never on a spent quota) |
| `LOG_LEVEL` | `INFO` | Root and uvicorn log level |
| `LOG_FORMAT` | `json` outside dev, `text` in dev | Log line format |
| `LOG_QUESTIONS` | `false` | Log question text instead of a hash + length |
| `OTEL_ENABLED` | `false` | Export traces and metrics over OTLP. Configure with the standard `OTEL_EXPORTER_OTLP_*` and `OTEL_SERVICE_NAME` variables |
| `MCP_ENABLED` | `false` | Serve MCP at `/mcp`, authenticated by `x-api-key` ([docs/mcp.md](mcp.md)) |
| `MCP_API_KEY` | — | For the stdio server: the key (not its hash) of the client it acts as |

## Analysis runs

 All off unless `AGENT_ENABLED=true`. Per-run limits are settings only: nothing in a request can raise them.

| Variable | Default | Purpose |
|----------|---------|---------|
| `AGENT_ENABLED` | `false` | Mount `/api/v1/runs` and let the worker start |
| `AGENT_DATABASE_URL` / `AGENT_SCHEMA` | — / `agent` | Run state, as the agent role ([`example/agent_role.sql`](../example/agent_role.sql)); required with runs on |
| `AGENT_MIGRATION_DATABASE_URL` | — | The owner role `make migrate` runs as |
| `AGENT_EXECUTION` | `worker` | `worker`, or `inline` (the API runs them itself; development only) |
| `AGENT_WORKER_CONCURRENCY` / `AGENT_POLL_INTERVAL_SECONDS` | `4` / `1` | Runs per worker process; how often an idle worker looks for one |
| `AGENT_WORKER_LIVENESS_FILE` | — | A file the worker touches while alive, for a container health check |
| `AGENT_LEASE_SECONDS` / `AGENT_MAX_ATTEMPTS` | `60` / `3` | A worker's lease on a run; how often a run is taken over before it fails `worker_lost` |
| `AGENT_MAX_RETRIES` | `3` | Further tries when the model or a database is unavailable |
| `AGENT_STUCK_SECONDS` | `300` | A run nobody has worked on for this long counts as stuck (a metric) |
| `AGENT_RUN_RETENTION_DAYS` | `0` | Delete finished runs older than this, whole; `0` keeps them |
| `AGENT_MAX_OBJECTIVE_LENGTH` | `1000` | Longest accepted objective, in characters |
| `AGENT_MAX_STEPS` / `AGENT_MAX_ASK_DATA_CALLS` | `8` / `6` | Steps and data questions per run |
| `AGENT_MAX_RUN_TOKENS` / `AGENT_MAX_RUN_SECONDS` | `60000` / `300` | Tokens and wall-clock per run (time waiting for a person excluded) |
| `AGENT_MAX_ACTIVE_RUNS_PER_CLIENT` | `2` | Unfinished runs per client, waiting ones included |
| `AGENT_MAX_REPLANS` | `2` | Re-plans after a step fails in a way another question may avoid |
| `AGENT_MAX_EVIDENCE_BYTES` / `AGENT_SUMMARY_MAX_CHARS` | `2000000` / `2000` | Stored query results per run; what the planner sees of each |
| `AGENT_MAX_EVIDENCE_AGE_SECONDS` | `3600` | Findings on a cached answer older than this carry a caveat |
| `AGENT_MAX_REPORT_BYTES` | `200000` | A rendered report's size; tables are cut to fit |
| `AGENT_ASK_DATA_TOKEN_ESTIMATE` | `3000` | Tokens the planner budgets per data question |
| `AGENT_APPROVAL_TOKEN_THRESHOLD` | `0` | A plan estimated over this many tokens waits for approval; `0`: only when the request asks |
| `AGENT_INPUT_TTL_SECONDS` | `14400` | How long a run waits for an answer or approval before it is cancelled |

The web app's settings (`WEB_API_KEY`, sign-in with OpenID Connect) are in [web/README.md](../web/README.md#settings).
