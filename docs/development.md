# Development

Running it, how the repository is laid out, the commands, the hooks and
tests, and how releases are made. For a first look, `make demo` (README,
"Try it") needs no setup beyond Docker and pnpm.

## Getting started

### Prerequisites

- Python **3.12 – 3.14**
- [`uv`](https://github.com/astral-sh/uv) for environment management
- Docker + Docker Compose (for the easy path)
- An OpenAI API key
- Node 24+ and pnpm, only to work on the web app

### 1. Configure environment

Copy [`.env.example`](../.env.example) to `.env` and fill it in:

```bash
cp .env.example .env
# then edit .env: API_KEY, DATABASE_URL, OPENAI_API_KEY, ...
```

`DATABASE_URL` must use a **read-only** role. Outside `ENV=development` the API refuses to start if the role is a superuser or can create roles/databases or bypass RLS. See [configuration.md](configuration.md).

### Option A — Docker (recommended)

Brings up the web app, the API with its worker, Postgres and Redis in one command, and migrates the agent schema. The web app is on http://localhost:3000; investigations need `AGENT_ENABLED=true` in `.env`.

```bash
make docker-build
make docker-up       # or: make docker-up-dev (source mounted, auto-reload)

# In another shell, load sample data (connects as the owner role): the demo's
# shop (customers, products, orders, order_items) or a products table
make demo-data
uv run python example/gen_test_table_data.py

make docker-down     # tear down (also removes named volumes)
```

The stack is self-contained:

- The API reaches Postgres (as the read-only role) and Redis by service name, so `.env` only needs your API keys and LLM settings.
- Every port is bound to `127.0.0.1`: 8000 (API), 3000 (web), 5433 (Postgres) and 6379 (Redis). If one is taken, for example by a Redis already running on the machine, set `API_HOST_PORT`, `WEB_HOST_PORT`, `POSTGRES_HOST_PORT` or `REDIS_HOST_PORT` in `.env`, and change the matching URL there (`REDIS_URL`, or `SEED_DATABASE_URL` for `make demo-data`) for anything run on the host.
- The web app uses `API_KEY`, or `WEB_API_KEY` if you only set `API_KEYS`.
- Redis requires a password (`REDIS_PASSWORD`, default `redis_dev_pwd`).
- The API starts only once Postgres and Redis report healthy.

The image runs as an unprivileged user (uid 10001), from a digest-pinned base.

The dockerized Postgres listens on host port **5433** (mapped to container 5432). On first start with an empty volume it creates the read-only `ai_bi_readonly` role the API should use. If your `postgres_data` volume predates that, see [example/README.md](../example/README.md#which-script-do-i-need) for the one-line fix.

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

# Optional — analysis runs (AGENT_ENABLED=true and AGENT_*_DATABASE_URL in .env;
# create the role with example/agent_role.sql first)
make migrate          # as the owner role
make run_worker       # or AGENT_EXECUTION=inline in development

# Optional — seed sample data (owner role) and launch the web app
SEED_DATABASE_URL=postgresql+psycopg2://ai_bi_owner:owner_pwd@localhost:5432/ai_bi_db \
  python example/gen_test_table_data.py
make web-install
make web-dev API_KEY=<your API_KEY>   # on :3000
```

Run `make help` for the full target list.

## Project layout

```
agentic-data-analyst/
├── ai_bi_analytics/              # Application package
│   ├── agent/                    # Analysis runs
│   │   ├── store.py              # Run state (agent schema), leases, insert-only records
│   │   ├── worker.py             # python -m ai_bi_analytics.agent.worker
│   │   ├── runner.py             # The state machine: plan, execute, analyse, report
│   │   ├── planner.py            # Plan prompt + the checks a plan must pass
│   │   ├── tools/                # describe_scope, ask_data (via QueryPipeline), compute
│   │   ├── findings.py           # Metrics → findings, in code
│   │   ├── validation.py         # Findings recomputed from the evidence
│   │   ├── report/               # Report model, narrator, Markdown and HTML renderers
│   │   ├── budget.py             # Per-run limits, checked before every LLM call
│   │   ├── migrate.py            # python -m ai_bi_analytics.agent.migrate upgrade
│   │   └── migrations/           # Alembic, agent schema only
│   ├── api/
│   │   ├── deps.py               # Dependencies: settings, clients, auth, rate limit, pipeline
│   │   ├── operations.py         # What a client can do, for the routes and MCP alike
│   │   └── routes/
│   │       ├── query.py          # POST /api/v1/query, /query/next
│   │       ├── catalogue.py      # GET /api/v1/catalogue
│   │       ├── runs.py           # /api/v1/runs (analysis runs)
│   │       └── health.py         # /api/health/live, /api/health/ready
│   ├── mcp_server/               # MCP tools, over stdio (__main__.py) and at /mcp (http.py)
│   ├── core/
│   │   ├── config.py             # Settings: every tunable, one place
│   │   ├── errors.py             # Typed, client-safe errors
│   │   ├── logging_config.py     # JSON/text logs with request and trace ids
│   │   ├── metrics.py            # OpenTelemetry instruments
│   │   ├── rate_limiter.py       # Redis sliding-window limiter
│   │   ├── redis_client.py
│   │   ├── retry.py              # Backoff for transient failures (runs)
│   │   ├── security.py           # API-key store
│   │   ├── http_hygiene.py       # Security headers, body size limit
│   │   ├── startup_checks.py     # Refuse unsafe production config
│   │   ├── telemetry.py          # OTLP setup
│   │   └── lua/sliding_window_rate_limit.lua
│   ├── db/
│   │   ├── errors.py             # SQLSTATE → typed errors
│   │   └── session.py            # Engine (read-only + timeouts), role guard
│   ├── schemas/                  # Request/response models (query, catalogue, runs, errors)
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
├── docs/
│   ├── architecture.md           # Wiring, LLM layer, agent layer, threat model, decisions
│   ├── mcp.md                    # Connecting MCP clients; tools, limits, security
│   └── todos/                    # Audit findings + phased backlogs
├── evals/                        # Evaluation harness: golden questions, agent cases, scoring
├── web/                          # Web app (Next.js), its tests and image
├── example/
│   ├── readonly_role.sql         # Least-privilege role the API connects as
│   ├── audit_role.sql            # Audit schema + INSERT-only writer role
│   ├── agent_role.sql            # Agent schema + the role runs are stored as
│   ├── access_policy.toml        # Example per-client access policy
│   ├── monitoring/               # Grafana dashboard + alert rules for runs
│   ├── initdb/                   # Compose Postgres first-start hooks (the three roles)
│   ├── db_user_setup.py          # Owner + read-only roles on host Postgres
│   └── gen_test_table_data.py    # Seed sample data (owner role)
├── scripts/                      # CI and Make helpers: Postgres, e2e, load test, wheel smoke
├── tests/                        # pytest suite
│   └── integration/              # Real-Postgres checks (opt-in; make test-postgres)
│
├── Dockerfile
├── .dockerignore                 # Keeps .env, .venv, .git out of images
├── docker-compose.yml            # web + api + worker + migrate + postgres + redis
├── Makefile                      # Developer commands (make help)
├── pyproject.toml
├── uv.lock                       # Pinned dependency set (Docker uses --frozen)
├── .env.example                  # Every setting, commented
├── CHANGELOG.md                  # Generated by semantic-release
└── README.md
```

## Development workflow

```bash
make format          # ruff format + ruff --fix (package, tests, example, evals, scripts)
make format-check    # the same, check-only (what CI runs)
make lint            # ruff check (incl. bandit-style S rules) + mypy
make test            # pytest; fails below 100% line + branch coverage
make audit           # pip-audit: known vulnerabilities in locked dependencies
make check           # CI's Python checks: format-check, lint, audit, test
make test-postgres   # integration tests + both eval replays on a throwaway Postgres (Docker)
make wheel-smoke     # build the wheel and import the app from a clean venv
make eval-replay     # golden questions with recorded answers (EVAL_DATABASE_URL)
make eval            # golden questions against the real model
make eval-agent-replay   # analysis runs with recorded plans and SQL
make eval-agent      # analysis runs against the real model, with thresholds
make load-test       # 20 runs from 4 clients, stub model; latency and cancel numbers (Docker)
make api-key CLIENT=<id>   # generate a client key and its API_KEYS entry
make mcp-stdio       # the MCP server over stdio (MCP_API_KEY)
make web-check       # the web app: format, types, lint, tests, build
make web-e2e         # the web app in a browser, against the real API (Docker)
make web-types       # after an API change: regenerate the web app's types
make clean           # wipe caches (.pytest_cache, .ruff_cache, .mypy_cache, ...)
```

### Git hooks (run once per clone)

```bash
make hooks-install   # installs both the pre-commit and pre-push hooks
make hooks-run       # run every hook against all files
```

Hooks catch locally what CI would fail on ([`.pre-commit-config.yaml`](../.pre-commit-config.yaml)):

- **On commit** (changed files, a few seconds): file hygiene, private-key detection, gitleaks, actionlint for workflows, and ruff format, ruff lint and mypy from the project venv (so they can't drift from CI's versions).
- **On push** (under a minute): the full test suite with the 100% coverage gate, run with `SKIP_DOTENV=1` and CI's environment so your local `.env` can't make the result differ; `make test-postgres`, which runs the role scripts, the integration suite (no skips allowed) and both eval replays (golden questions, agent cases) on a throwaway `postgres:18` (Docker; skipped with a note without it); `make wheel-smoke`; `make audit` when `uv.lock` or `pyproject.toml` changed; and `make web-check` when `web/` changed.
- CI's image builds, Trivy scans and browser tests have no local hook. Since CI runs only on PRs, install the hooks so a failure shows up before you push.

To bypass the hooks in an emergency, use `git commit --no-verify` or `git push --no-verify`. CI still runs everything.

### Tests

Tests live under [`tests/`](../tests/) and run against a SQLite test DB, an in-memory Redis that executes the real Lua script ([fakeredis](https://github.com/cunla/fakeredis-py)), and a fake LLM provider ([`tests/fakes.py`](../tests/fakes.py)). The app is built with those clients through `create_app(settings, resources_factory=...)`, and tests swap single pieces with `app.dependency_overrides` rather than patching module paths. `make test` **fails below 100% line and branch coverage**, locally and in CI. When running a subset of tests, pass `--no-cov`.

The integration suite in [`tests/integration/`](../tests/integration/) runs against a real PostgreSQL. It covers read-only enforcement, timeouts, the guard's canonical SQL, the query scope on a dedicated schema, column privileges and the row cap; the audit role; the agent role's privileges, migrations, leases and a killed worker; and the MCP server over HTTP and as a real stdio process. CI runs it on every PR. The easy way locally is `make test-postgres`, which starts a throwaway `postgres:18`, runs the role scripts and the whole suite, and fails on any skip. Against a database of your own, the tests are skipped unless the role URLs are set, e.g. for the compose Postgres:

```bash
TEST_POSTGRES_OWNER_URL=postgresql+psycopg2://test_user:test_pwd@localhost:5433/ai_bi_db \
TEST_POSTGRES_READONLY_URL=postgresql+psycopg2://ai_bi_readonly:readonly_pwd@localhost:5433/ai_bi_db \
TEST_POSTGRES_AUDIT_URL=postgresql+psycopg2://ai_bi_audit_writer:audit_pwd@localhost:5433/ai_bi_db \
TEST_POSTGRES_AGENT_URL=postgresql+psycopg2://ai_bi_agent:agent_pwd@localhost:5433/ai_bi_db \
  uv run pytest tests/integration --no-cov
```

## Releases

Versioning and changelog are automated via [python-semantic-release](https://python-semantic-release.readthedocs.io/) using **Conventional Commits**. Tag-allowlist and bump rules live under `[tool.semantic_release]` in [`pyproject.toml`](../pyproject.toml):

| Commit type                  | Version bump |
|------------------------------|--------------|
| `feat:`                      | minor        |
| `fix:`, `perf:`, `refactor:` | patch        |
| `BREAKING CHANGE:` footer    | major        |
| `docs:`, `chore:`, `ci:`, `test:`, `style:`, `build:` | none |

Releases are fully automated and gated on CI:

1. A PR runs CI ([`ci.yaml`](../.github/workflows/ci.yaml), every action SHA-pinned):
   - format check, lint and mypy across the repo
   - dependency audit
   - tests at 100% line and branch coverage, including the Postgres integration suite
   - wheel smoke test
   - Docker image build with a Trivy scan (fixable CRITICAL/HIGH CVEs fail the build)
   - gitleaks secret scan over the full history
2. On merge, the checks aren't repeated (they ran on that PR). CI's `release-gate` job on `main` only confirms the merged PR's checks all passed, and refuses commits that didn't come from a PR.
3. Only if that gate succeeds does [`release.yaml`](../.github/workflows/release.yaml) run semantic-release, on the exact commit CI validated. It bumps the version, re-locks `uv.lock`, updates the changelog, tags, and publishes a GitHub release with the wheel and sdist attached.

Releases are serialized, so two quick merges can't collide. A red build is never released. Dependabot opens weekly update PRs for Python packages, GitHub Actions and the Docker base image, and they go through the same gates.

See [`CHANGELOG.md`](../CHANGELOG.md) for the generated history.
