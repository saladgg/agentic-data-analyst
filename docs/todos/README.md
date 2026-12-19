# Audit backlogs

Each numbered pair is one audit: `NN_<topic>.md` holds the findings with
evidence and code references; `NN_<topic>_todos.md` is the execution
checklist (IDs match across the pair, and each todos file carries a
status stamp at the top). Ship order within a backlog is its phase order.

| Pair | Topic | Status stamp lives in |
| ---- | ----- | --------------------- |
| 01 | General audit — security, hardening, architecture, code quality, performance, operations, missing capabilities across the whole repo (backend, Streamlit demo, Docker/compose, CI/release, tests) | [`01_general_audit_todos.md`](01_general_audit_todos.md) — **filed 2026-11-26; complete: Phases 0–3 shipped by 2026-11-28, Phases 4–5 in v1.4.0 (2026-12-01).** P0 (v1.0.1): AST SQL guard, DB-enforced read-only role, a working rate limiter, clean builds. P1 (v1.1.0): typed errors with request ids, bounded results, prompt separation, an allowlisted query scope, per-client hashed API keys, full CI gates. P2 (v1.2.0): liveness/readiness, OTLP traces and metrics with JSON logs, a fail-open cache, and a non-root 343 MB image with hardened compose. P3 (v1.3.0): central config with clients built at startup, a DI'd query pipeline, a task-level LLM interface with structured output, a schema cache, and the Streamlit and Makefile fixes. P4a (v1.4.0): an evaluation harness, self-correction and semantic context. P4b: an INSERT-only query audit log, daily token budgets, cursor pagination and an EXPLAIN cost gate. P5: a versioned API with one error shape, security headers, CORS and body limits, and per-client scoping with row filters |
| 02 | Agentic data analyst: evolving the single-question service into an agent that plans multi-step investigations, keeps evidence, computes exact metrics and writes validated reports. It sits on top of the existing `QueryPipeline`, and no control is weakened | [`02_agentic_data_analyst_todos.md`](02_agentic_data_analyst_todos.md) — **filed 2026-12-14; Phases 0–7 released (v1.5.0–v1.10.0), Phase 8 (rename, 2.0.0) in review; complete except live-model evaluation (blocked on OpenAI quota).** P0: baseline, decisions, trend seed data. P1: durable runs (state store, worker, budgets, cancellation). P2: tools, evidence, planner. P3: exact metrics and validation. P4: reports and the Streamlit tab (first milestone). P4b: a Next.js web app in place of Streamlit. P5: clarification and approvals. P6: resilience, retention, cost. P7: MCP server. P8: rename and release (2.0.0) |

Conventions: findings are severity-tagged (🔴/🟠/🟡/🟢) with per-item
effort estimates (S ≤ ½ day, M ≤ 2 days, L > 2 days); cross-backlog
overlaps are declared in each file's header ("tracked there, not
re-filed") so one item never lives in two checklists. Findings marked
**(verified)** were reproduced during the audit, not just read off the code.
