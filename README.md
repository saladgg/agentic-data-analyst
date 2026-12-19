# Agentic Data Analyst

![Python](https://img.shields.io/badge/Python-3.14-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-API-green)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-18-blue)
![Next.js](https://img.shields.io/badge/Next.js-web%20app-black)
![MCP](https://img.shields.io/badge/MCP-server-purple)
[![Coverage Status](https://coveralls.io/repos/github/saladgg/agentic-data-analyst/badge.svg)](https://coveralls.io/github/saladgg/agentic-data-analyst)

Ask a PostgreSQL database a question, or give it an objective. The analyst plans the analysis, runs guarded read-only SQL, computes the numbers in code and writes a report in which every figure leads back to the query and the rows it came from.

![The milestone question in the web app: the report, a figure traced to its rows, then a plan waiting for approval](docs/assets/demo.gif)

<sub>The web app and the real API, database, checks and report, with the model's answers replayed from recordings. Run it yourself with `make demo`.</sub>

---

## Contents

- [The problem](#the-problem)
- [What it does](#what-it-does)
- [How it works](#how-it-works)
- [Security model](#security-model)
- [Try it](#try-it)
- [API examples](#api-examples)
- [Evaluation](#evaluation)
- [Documentation](#documentation)
- [Status](#status)

---

## The problem

"Why did revenue fall?" isn't one query. It takes several, some arithmetic, and a judgement about what the numbers show. A language model can do all of that, but wired straight to a database it can also:

- run SQL that writes, locks or reads what it shouldn't;
- show one customer another customer's data;
- make up a number, or get the arithmetic wrong, in fluent prose;
- spend without limit, or keep going after you asked it to stop;
- leave no record of what it ran, for whom.

Here each of those is stopped by code and by the database, not by asking the model nicely. The model plans and writes; code checks the plan, runs every query through one guarded path, computes every number, checks the findings against the rows, and fills the numbers into the report.

## What it does

Give it an objective:

> Compare monthly revenue by country for the six months to the end of December 2025 and identify the largest decline.

The planner turns that into three steps: ask for completed revenue per country per month (a data question, never SQL), work out the change from July to December, and rank the countries by it. Each step runs, is stored, and is visible in the API and the web app. Then code picks the finding, recomputes it from the stored rows, and the report says:

> Revenue fell most in Uganda: from July to December 2025 it changed by **-83.3%**, from **5,190** to **865**.

Every figure in that sentence is a metric computed from the evidence; select one and you see its exact value, the SQL that ran and the rows. The full report adds the findings, a chart and its table, the assumptions ("decline is the percentage change from July to December"), the caveats and the method, in JSON, Markdown or HTML.

Around that:

- **Single questions** answered at once: the SQL, the rows and the model's assumptions ([the single-question API](docs/query-api.md)).
- **People in the loop.** An ambiguous objective gets up to two questions before anything runs. A plan can wait for approval, when asked or when it would spend more than a threshold.
- **Durable runs.** A worker leases each run; it survives restarts, retries what failed for a passing reason, re-plans when a question didn't work, and stops at the next check when cancelled.
- **A web app** ([web/](web/README.md)) for asking and investigating, with sign-in through OpenID Connect.
- **An MCP server** so Claude Code, Claude Desktop or any MCP client can investigate through the same controls ([docs/mcp.md](docs/mcp.md)).
- **Operations**: OpenTelemetry traces and metrics, a Grafana dashboard and alerts, an audit log of every query, daily token budgets, and retention.

## How it works

```mermaid
flowchart LR
    web[Web app] --> api
    clients[HTTP clients] --> api
    mcp[MCP clients] -->|/mcp or stdio| api
    api[API<br/>key, rate limit, budgets] -->|a question| pipeline
    api -->|an objective| runs[(Runs<br/>agent schema)]
    worker[Worker<br/>plan, execute, analyse, report] <-->|lease| runs
    worker -->|data questions| pipeline[QueryPipeline]
    pipeline --> guard[SQL guard<br/>scope, row filters]
    guard --> data[(Business data<br/>read-only role)]
    pipeline -.-> audit[(Audit log<br/>INSERT-only role)]
    pipeline --> llm[LLM]
    worker --> llm
```

A question becomes SQL through the model, then passes an AST guard (one `SELECT`, allowed tables only, redacted columns refused, the client's row filters applied) and runs in a read-only transaction as a read-only role. An analysis run is a durable job on top: the planner proposes steps, code validates them, and each data step goes through that same pipeline. Calculations (`total`, `share`, `period_change`, `series_change`, `rank`, `summary_stats`) run in code, in `Decimal`. The narrator writes the prose with placeholders instead of numbers, and code fills them in from the metrics.

[docs/architecture.md](docs/architecture.md) has the diagrams of the request path, the run's states, the data-access boundary and the report pipeline, along with the threat model and the decisions behind the design.

## Security model

The model is assumed to be talked into anything; none of these rely on it behaving. Each is checked by tests.

1. **One way to the data.** The analysis reaches the business tables only through the query pipeline, as a question; no other code in the agent or the MCP server runs SQL against them. (I-1)
2. **The client comes from the key.** A run's tools act as the client stored on the run, set from the API key. No objective, plan or tool argument can name another client. (I-2)
3. **Another client's run doesn't exist.** Reading it, its events, evidence or report gives 404, not 403. (I-3)
4. **A role for each job.** Queries run as a read-only role, which can't see run state; the audit log is written by a role that can only insert; run state is kept by a role that sees only its own schema. The API and the worker refuse to start if the query or agent role can do more. (I-4)
5. **Limits are settings.** Steps, data questions, tokens, time and the active runs per client come from configuration; nothing in a request, a plan or a tool's output can raise them. (I-5)
6. **Numbers come from metrics.** Every number in a report is a metric computed from this run's evidence. (I-6)
7. **Cancel means stop.** Once a cancel is recorded, the run starts no new tool or model call. (I-7)
8. **Text from outside is data.** The objective, answers, data values and model output reach prompts only in marked blocks, and HTML only escaped. (I-8)
9. **No report on a failed check.** A run can't complete while a critical validation fails. (I-9)

What remains: hostile text in the data can still steer which questions get asked or how the prose reads (the numbers and SQL stay true), sampled values and summaries are sent to the model provider, and an API key identifies a client, not a person. See [the threat model](docs/architecture.md#threat-model).

## Try it

**Without an OpenAI key** (Docker, Node 24+ and pnpm). The web app and the real API on a throwaway Postgres, with the model's answers replayed from the recordings; only the recorded objectives and questions get answers:

```bash
make web-install   # once
make demo          # http://localhost:3000; Ctrl-C stops it and removes the database
```

**With a key, the whole stack** (Docker):

```bash
cp .env.example .env
# in .env: OPENAI_API_KEY, API_KEY (any 32+ characters), AGENT_ENABLED=true
# (an older .env: also QUERYABLE_TABLES=customers,products,orders,order_items)
make docker-up     # web, API, worker, Postgres, Redis; the agent schema is migrated
make demo-data     # in another shell: the shop data the demo asks about
```

Then open http://localhost:3000, choose Investigate, and give it the objective above, counting back from 31 December 2025. (Opened the app before loading the data? The API sees the new tables within `SCHEMA_CACHE_TTL_SECONDS`, 5 minutes.) Running without Docker, the roles and every setting: [docs/development.md](docs/development.md#getting-started) and [docs/configuration.md](docs/configuration.md).

## API examples

Every request carries a client's key in `x-api-key` (`make api-key CLIENT=<id>` makes one). Start a run:

```bash
curl -s localhost:8000/api/v1/runs -H "x-api-key: $KEY" -H 'content-type: application/json' -d '{
  "objective": "Compare monthly revenue by country for the six months to the end of December 2025 and identify the largest decline.",
  "as_of": "2025-12-31"
}'
# 202 {"id": "…", "status": "queued", …}   Location: /api/v1/runs/…
```

Follow it, then read the report:

```bash
curl -s localhost:8000/api/v1/runs/$RUN/events -H "x-api-key: $KEY"           # what happened, in order
curl -s "localhost:8000/api/v1/runs/$RUN/report?format=markdown" -H "x-api-key: $KEY"
```

```http
POST /api/v1/runs
Content-Type: application/json
x-api-key: <your key>
Idempotency-Key: <optional, any string>

{
  "objective": "Compare monthly revenue by country for the six months to the end of December 2025 and identify the largest decline.",
  "as_of": "2025-12-31",
  "plan_approval": false
}
```

The answer is `202` with the run (`id`, `status: "queued"`, usage, plan once there is one) and a `Location` header. `as_of` (default: today, UTC) is the date relative periods are measured from; `plan_approval: true` makes the run wait for approval before its plan runs. Then:

| Request | Gives |
| --- | --- |
| `GET /runs`, `GET /runs/{id}` | The client's runs (each with its main finding), one run |
| `GET /runs/{id}/events?after=<seq>` | What happened, in order; poll it for progress |
| `GET /runs/{id}/plan`, `/steps` | The current plan and any it replaced, with reasons; each step's outcome |
| `GET /runs/{id}/evidence`, `/evidence/{eid}` | Each query's provenance (SQL that ran, assumptions, source); its rows |
| `GET /runs/{id}/metrics`, `/findings` | The computed values; what code concluded from them |
| `GET /runs/{id}/report?format=json\|markdown\|html&profile=analyst\|executive` | The report of a completed run (Markdown and HTML as downloads) |
| `POST /runs/{id}/report?profile=executive` | Another profile, made from the stored report without a query or a model |
| `GET /runs/{id}/oversight` | What a waiting run asks: its questions, or the plan to approve |
| `POST /runs/{id}/input`, `POST /runs/{id}/approvals/{aid}` | Answer the questions; approve or reject the plan |
| `POST /runs/{id}/cancel`, `DELETE /runs/{id}` | Stop a run (it ends at the next check, before any further model call); delete a finished one, whole |

Another client's run is `404`. Submitting is rate-limited like `/query`, and refused with `429` once the client has `AGENT_MAX_ACTIVE_RUNS_PER_CLIENT` unfinished runs or its daily token budget is spent.

One question, answered at once:

```bash
curl -s localhost:8000/api/v1/query -H "x-api-key: $KEY" -H 'content-type: application/json' \
  -d '{"question": "What is total revenue by country?", "explain": false}'
```

Its endpoints, errors and limits: [docs/query-api.md](docs/query-api.md). In development, `/docs` serves the OpenAPI reference.

## Evaluation

Answers are scored on the rows they return, not on the SQL text, against a seeded shop with a planted story ([evals/README.md](evals/README.md)).

| Suite | What it checks | CI, recorded answers |
| --- | --- | --- |
| Golden questions | 14 questions through the real pipeline: guard, execution, self-correction | 14/14 |
| Analysis runs | 20 objectives as real runs: status, re-plans, evidence roles and rows, findings against known answers, reports against golden files, misbehaving narrators, questions and approvals | 20/20 |
| Integration | 49 tests on PostgreSQL 18 with the shipped roles: privileges in both directions, leases, a killed worker, the MCP server | all pass |

CI runs both suites on every pull request with the model's answers recorded, so it checks everything except the model itself. A nightly workflow runs them against the real model and compares the agent with the single-question pipeline, failing on the limits in [`evals/thresholds.toml`](evals/thresholds.toml). **It hasn't produced numbers yet:** it waits for a funded OpenAI account, so the accuracy of a live model on these cases is not yet measured, and the thresholds are placeholders until then.

A load test (`make load-test`, a stub model taking 1 s per call) ran 20 runs from 4 clients on a laptop: all completed in 25 s, a `GET /runs` stayed at 27 ms p95 during them, and cancelled runs ended within 0.7 s with no model call after the cancel ([details](docs/architecture.md#operating-analysis-runs)).

## Documentation

| | |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | Diagrams, the agent layer piece by piece, operating runs, the threat model, decisions |
| [docs/query-api.md](docs/query-api.md) | The single-question API: guard, scoping, caching, rate limits, endpoints, errors |
| [docs/configuration.md](docs/configuration.md) | Every setting |
| [docs/mcp.md](docs/mcp.md) | Connecting Claude Code and other MCP clients |
| [docs/development.md](docs/development.md) | Layout, commands, hooks, tests, releases |
| [web/README.md](web/README.md) | The web app and its sign-in |
| [evals/README.md](evals/README.md) | How answers and runs are scored |
| [example/README.md](example/README.md) | The database roles and sample data |

## Status

Version 2 renames the project from `ai-bi-analytics` (D-11), and 2.1.1 its import package to `agentic_data_analyst`; the single-question API of 1.x is unchanged. How it got here, phase by phase: [docs/todos/](docs/todos/README.md). What isn't done: live-model evaluation (above), per-person identity and roles (a key is a client), and an MCP client (not planned; [why](docs/architecture.md#decision-an-mcp-server-no-mcp-client-yet-d-12)).

## License

[MIT](LICENSE) © Salad Guyo
