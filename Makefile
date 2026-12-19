# ==========================================================
# Agentic Data Analyst - Makefile
# Developer commands, with uv (Python) and pnpm (web/)
# ==========================================================

.DEFAULT_GOAL := help

.PHONY: help
help:
	@echo "Set up"
	@echo "  make venv_setup         Create .venv with a uv-managed Python 3.14"
	@echo "  make install            Install runtime dependencies"
	@echo "  make install-dev        Install dev dependencies (tests, lint)"
	@echo "  make install-test       Install runtime + test dependencies"
	@echo "  make update             Upgrade locked dependency versions"
	@echo "  make hooks-install      Install pre-commit + pre-push hooks (once per clone)"
	@echo "  make api-key CLIENT=<id>  Generate a client API key + API_KEYS entry"
	@echo ""
	@echo "Run"
	@echo "  make run_local          Run the API with auto-reload on :8000"
	@echo "  make run_prod           Run the API without reload"
	@echo "  make migrate            Upgrade the agent schema (AGENT_MIGRATION_DATABASE_URL)"
	@echo "  make run_worker         Run the analysis-run worker (AGENT_ENABLED=true)"
	@echo "  make mcp-stdio          Run the MCP server over stdio (MCP_API_KEY; docs/mcp.md)"
	@echo "  make web-dev API_KEY=<key>  Run the web app on :3000 against the local API"
	@echo "  make demo               The demo on :3000 without an OpenAI key (recorded answers)"
	@echo "  make demo-data          Load the demo shop into the compose Postgres (then a real key)"
	@echo "  make demo-gif           Re-record docs/assets/demo.gif"
	@echo ""
	@echo "Check"
	@echo "  make format             Format code and apply lint fixes"
	@echo "  make format-check       Check formatting without changing files (CI)"
	@echo "  make lint               ruff + mypy"
	@echo "  make test               Run tests (fails under 100% line+branch coverage)"
	@echo "  make audit              Audit dependencies for known vulnerabilities"
	@echo "  make check              CI's Python checks: format-check, lint, audit, test"
	@echo "  make test-postgres      Integration tests + both eval replays on a throwaway Postgres (Docker)"
	@echo "  make wheel-smoke        Build the wheel and import it from a clean venv"
	@echo "  make hooks-run          Run every hook (both stages) on all files"
	@echo "  make load-test          20 analysis runs against the API and a worker, stub model (Docker)"
	@echo ""
	@echo "Evaluate (evals/README.md; EVAL_DATABASE_URL)"
	@echo "  make eval-replay        Golden questions with recorded answers"
	@echo "  make eval               Golden questions against the real model (OPENAI_API_KEY)"
	@echo "  make eval-agent-replay  Agent cases with recorded plans and SQL"
	@echo "  make eval-agent         Agent cases against the real model, with thresholds"
	@echo ""
	@echo "Web app (web/README.md)"
	@echo "  make web-install        Install the web app's dependencies (Node 24+, pnpm)"
	@echo "  make web-types          Regenerate the web app's API types after an API change"
	@echo "  make web-check          Everything CI checks in web/: format, types, lint, tests, build"
	@echo "  make web-audit          Audit the web app's dependencies"
	@echo "  make web-e2e            Browser tests against the real API (Docker)"
	@echo ""
	@echo "Docker and packaging"
	@echo "  make docker-build       Build the API and web images"
	@echo "  make docker-up          Run web + api + worker + postgres + redis (images as built)"
	@echo "  make docker-up-dev      Same, with the source mounted and auto-reload"
	@echo "  make docker-down        Stop the stack and delete its volumes"
	@echo "  make build              Build the wheel and sdist into dist/"
	@echo "  make clean              Remove caches and build output"

# ----------------------------------------------------------
# Dependency Management
# ----------------------------------------------------------
# `only-managed` uses a uv-managed interpreter, not the system Python.

.PHONY: venv_setup
venv_setup:
	uv venv --python 3.14 --python-preference only-managed
	@echo "Activate with: source .venv/bin/activate (or prefix commands with uv run)"

.PHONY: install install-dev install-test update

# Main install (production / default dependencies)
install:
	uv sync

# Development dependencies (main + dev group)
install-dev:
	uv sync --group dev

# Test/CI dependencies (main + test group, no dev)
install-test:
	uv sync --group test

# Update dependencies (upgrade versions in lockfile)
update:
	uv lock --upgrade

# ----------------------------------------------------------
# Linting & Formatting
# ----------------------------------------------------------

SOURCE = agentic_data_analyst
# Everything ruff formats and lints (mypy's file list is in pyproject.toml).
LINT_PATHS = agentic_data_analyst tests example evals scripts web/e2e

.PHONY: api-key
api-key:
	@test -n "$(CLIENT)" || (echo "usage: make api-key CLIENT=<client_id>" && exit 2)
	uv run python -m agentic_data_analyst.core.security $(CLIENT)

.PHONY: format format-check lint test check

format:
	uv run ruff format $(LINT_PATHS)
	uv run ruff check $(LINT_PATHS) --fix

format-check:
	uv run ruff format --check $(LINT_PATHS)

lint:
	uv run ruff check $(LINT_PATHS)
	uv run mypy

test:
	uv run pytest

# What CI's test job runs, in the same order. test-postgres and
# wheel-smoke cover the rest of it (and run as pre-push hooks).
check: format-check lint audit test

# Integration tests + eval replay on a throwaway postgres:18 (needs Docker).
.PHONY: test-postgres wheel-smoke
test-postgres:
	scripts/ci-postgres.sh

# 20 analysis runs from 4 clients against the API and a worker, with a stub
# model (needs Docker). Not in CI: its numbers depend on the machine.
.PHONY: load-test
load-test:
	scripts/load-test.sh

# Build the wheel and import the app from a clean venv.
wheel-smoke:
	scripts/wheel-smoke.sh

# Evaluation harness (evals/README.md). EVAL_DATABASE_URL must be a
# writable database; the shop data is seeded into schema aibi_eval.
EVAL_MIN_ACCURACY ?= 0.8

.PHONY: eval-replay eval eval-agent-replay eval-agent
eval-replay:
	uv run python -m evals.run --provider replay --min-accuracy 1.0

eval:
	uv run python -m evals.run --provider live --min-accuracy $(EVAL_MIN_ACCURACY) \
		--report eval-report.json

# Analysis runs end to end (planner, tools, contract, re-planning).
eval-agent-replay:
	uv run python -m evals.agent_run --provider replay --min-accuracy 1.0

# After `make eval`, also compares the two on the golden questions. Fails on
# the limits in evals/thresholds.toml.
eval-agent:
	uv run python -m evals.agent_run --provider live \
		--thresholds evals/thresholds.toml --report eval-agent-report.json \
		$(if $(wildcard eval-report.json),--baseline eval-report.json)

.PHONY: hooks-install hooks-run
hooks-install:
	uv run pre-commit install --install-hooks

hooks-run:
	uv run pre-commit run --all-files
	uv run pre-commit run --all-files --hook-stage pre-push

.PHONY: audit
audit:
	# OSV batches its queries; the default PyPI service issues one request
	# per installed package and times out intermittently in CI.
	uv run pip-audit -s osv --timeout 60

# ----------------------------------------------------------
# Run Application
# ----------------------------------------------------------
APP=agentic_data_analyst.main:app
HOST=0.0.0.0
PORT=8000

.PHONY: run_local
run_local:
	uv run uvicorn $(APP) --reload --host $(HOST) --port $(PORT)

.PHONY: run_prod
run_prod:
	uv run uvicorn $(APP) --host $(HOST) --port $(PORT)


# ----------------------------------------------------------
# Analysis runs (agent)
# ----------------------------------------------------------
# Migrations run as the database owner; see example/agent_role.sql.

.PHONY: migrate run_worker
migrate:
	uv run python -m agentic_data_analyst.agent.migrate upgrade

run_worker:
	uv run python -m agentic_data_analyst.agent.worker

# ----------------------------------------------------------
# Demo (README "Try it")
# ----------------------------------------------------------

.PHONY: demo demo-data demo-gif
# Without a key: recorded model answers, a throwaway Postgres (Docker).
demo:
	scripts/demo.sh

# With a key, after `make docker-up`: the shop data the demo asks about.
demo-data:
	uv run python scripts/demo_data.py

# Re-record docs/assets/demo.gif (Docker, ffmpeg).
demo-gif:
	scripts/record-demo.sh

# ----------------------------------------------------------
# MCP server (docs/mcp.md)
# ----------------------------------------------------------
# Over stdio, as the client whose key MCP_API_KEY holds. Over HTTP it is
# part of the API (MCP_ENABLED=true).

.PHONY: mcp-stdio
mcp-stdio:
	uv run python -m agentic_data_analyst.mcp_server

# ----------------------------------------------------------
# Web app (web/README.md)
# ----------------------------------------------------------

.PHONY: web-install web-dev web-types web-check web-audit web-e2e
web-install:
	cd web && pnpm install --frozen-lockfile && pnpm exec playwright install chromium

# Without sign-in. The key is the one the local API was given.
web-dev:
	@test -n "$(API_KEY)" || (echo "usage: make web-dev API_KEY=<a key the API accepts>" && exit 2)
	cd web && ENV=development API_KEY="$(API_KEY)" pnpm dev

web-types:
	uv run python scripts/export_openapi.py
	cd web && pnpm types

web-check:
	cd web && pnpm check

web-audit:
	cd web && pnpm audit

web-e2e:
	scripts/web-e2e.sh $(ARGS)

# ----------------------------------------------------------
# Docker
# ----------------------------------------------------------

.PHONY: docker-build
docker-build:
	docker build -t agentic-data-analyst .
	docker build -t agentic-data-analyst-web web

.PHONY: docker-up
docker-up:
	docker compose up --build

# Development: bind-mounts the source and reloads on change.
.PHONY: docker-up-dev
docker-up-dev:
	docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build

.PHONY: docker-down
docker-down:
	docker compose down -v

# ----------------------------------------------------------
# Packaging & Publishing
# ----------------------------------------------------------

.PHONY: build
build:
	rm -rf dist
	uv build

# Releases are automated (semantic-release on main after CI passes); see
# docs/development.md "Releases". There is no manual release target.


# ----------------------------------------------------------
# Clean
# ----------------------------------------------------------

.PHONY: clean
clean:
	# Caches and build output; never touches .venv, node_modules or .env.
	find . \( -path ./.venv -o -path ./web/node_modules \) -prune -o -type d \( -name "__pycache__" -o -name ".pytest_cache" \
		-o -name ".ruff_cache" -o -name ".mypy_cache" -o -name "htmlcov" \
		-o -name "*.egg-info" \) -exec rm -rf {} +
	find . \( -path ./.venv -o -path ./web/node_modules \) -prune -o -type f -name "*.py[co]" -delete
	rm -rf .coverage coverage.xml dist build test.db eval-report.json eval-agent-report.json
	rm -rf web/.next web/coverage web/playwright-report web/test-results web/demo-results
