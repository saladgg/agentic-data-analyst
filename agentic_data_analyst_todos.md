# Agentic Data Analyst — Phased Engineering TODOs

> **Goal:** Evolve `ai-bi-analytics` into `agentic-data-analyst`: a production-oriented, stateful analytical agent that can investigate multi-step business questions, use governed analytical tools, validate its findings, and generate evidence-backed reports.
>
> **Approach:** Evolve the existing application incrementally. Preserve its deterministic SQL safety and operational controls. Add agent orchestration above the existing analytical pipeline rather than replacing that pipeline with an unconstrained LLM-driven implementation.

---

## Project principles

- [ ] Preserve the existing SQL guard, canonical SQL regeneration, read-only database role, read-only transactions, statement timeouts, access policies, row filters, redacted columns, audit logging, cost gates, token budgets, pagination and cache-scope isolation.
- [ ] Keep deterministic operations deterministic. Use an LLM for interpretation, planning and synthesis where it adds value—not for authorization, SQL policy enforcement, arithmetic that can be computed exactly, or report rendering.
- [ ] Treat model output, retrieved documents, database content and external tool output as untrusted input.
- [ ] Make every agent run inspectable: plan, state transitions, tool calls, approvals, evidence, errors, costs and final artifacts.
- [ ] Bound every execution by time, iteration, token, query and result-size budgets.
- [ ] Design reusable skills around explicit contracts, not prompt snippets alone.
- [ ] Build evaluation and regression tests alongside capabilities, not at the end.
- [ ] Prefer a small number of well-defined agents and tools over a large collection of narrowly specialized agents.

## Existing repository baseline (documented; verify against source before changing)

The public project documentation describes these existing capabilities:

- FastAPI API with a `QueryPipeline` in `ai_bi_analytics/services/pipeline.py`.
- Separate services for LLM access, NL-to-SQL, explanation, schema loading, semantic context, SQL validation, query execution, caching, audit, budgets, cursors and access policies.
- SQLGlot AST validation and canonical SQL regeneration.
- PostgreSQL read-only execution, transaction rollback and statement timeouts.
- Per-client query scope, redacted columns and row filters.
- Redis response caching, distributed rate limiting and token budgets.
- Query audit records, signed pagination cursors and query cost gates.
- Golden-question evaluation harness under `evals/`.
- OpenTelemetry tracing/metrics and structured logging.
- Streamlit demonstration UI under `frontend/`.
- Docker Compose, tests, example database setup and architecture documentation.

**Important:** The checklist below is a target plan, not a claim that every item is currently missing. During Phase 0, inspect the implementation and mark existing capabilities as reused, extended, replaced or not applicable. Avoid duplicating existing controls.

---

# Phase 0 — Repository audit and architectural baseline

**Objective:** Establish the real implementation seams, current test coverage and safe extension points before introducing agent behavior.

## 0.1 Establish a reproducible baseline

- [ ] Check out the current default branch and record the exact commit SHA.
- [ ] Follow the documented `uv` workflow to install dependencies.
- [ ] Run the existing unit test suite and record the result.
- [ ] Run the opt-in PostgreSQL integration tests where a suitable local environment is available.
- [ ] Run the existing evaluation harness against its seeded shop database.
- [ ] Run linting, formatting, type checking and the repository's CI-equivalent commands.
- [ ] Start the documented Docker Compose stack and verify health/readiness endpoints.
- [ ] Exercise the existing query endpoint, pagination, cache hit, rate-limit response and representative SQL rejection paths.
- [ ] Record baseline latency, token use, query counts and evaluation scores for representative questions.

## 0.2 Inspect the implementation and record findings

- [ ] Read `docs/architecture.md` and all existing files under `docs/todos/`.
- [ ] Inspect `services/pipeline.py` and document its public interface, dependencies, stages and exception behavior.
- [ ] Inspect `services/llm_client.py`, `services/nl_to_sql.py` and `services/explanation.py`; document provider abstraction, structured-output handling, retries, timeouts and token accounting.
- [ ] Inspect `services/sql_validator.py` and `services/query_executor.py`; identify the exact enforcement boundary and ensure future tools cannot bypass it.
- [ ] Inspect `services/schema_loader.py`, `services/semantic_context.py` and access-policy handling; document what context is safe to expose to the planner.
- [ ] Inspect `services/audit.py`, `services/budget.py`, `services/cache.py` and `services/cursors.py`; identify which controls apply per request and which need run-level equivalents.
- [ ] Inspect `api/deps.py`, `resources.py` and `main.py`; document application lifecycle and dependency-injection conventions.
- [ ] Inspect existing schemas, error types, logging, metrics and test fixtures before adding parallel abstractions.
- [ ] Review `evals/` and identify how to extend the golden dataset for multi-step tasks.
- [ ] Review the Streamlit frontend and decide whether to extend it for the first agent demo or introduce a separate interface later.

## 0.3 Produce explicit architecture decisions

- [ ] Add an ADR explaining why the existing query pipeline remains the governed SQL execution capability.
- [ ] Add an ADR choosing the orchestration approach. Evaluate LangGraph against a small explicit state-machine implementation; choose based on checkpointing, branching, inspectability, operational complexity and testability.
- [ ] Add an ADR defining the boundary between agent orchestration, deterministic tools and reusable skills.
- [ ] Add an ADR for run persistence, checkpointing and recovery.
- [ ] Add an ADR for model/provider configuration and structured outputs.
- [ ] Add an ADR for report artifact storage and evidence provenance.
- [ ] Define initial non-goals: unrestricted autonomous database access, arbitrary code execution, uncontrolled multi-agent delegation and automatic execution of consequential external actions.

**Exit criteria**

- [ ] A written baseline report exists with test/evaluation results and known gaps.
- [ ] The current pipeline's safety guarantees and extension points are documented.
- [ ] The team can explain which existing components will be reused and which new components are required.

---

# Phase 1 — Agent foundation and bounded analytical workflow

**Objective:** Introduce a stateful agent that can turn a broad analytical request into a bounded sequence of governed actions.

## 1.1 Define the agent domain model

- [ ] Define typed models for `AnalysisRequest`, `AnalysisRun`, `AnalysisPlan`, `AnalysisStep`, `ToolCall`, `ToolResult`, `EvidenceItem`, `Finding` and `AnalysisReport`.
- [ ] Give each run a stable ID, authenticated client identity, creation time, status and correlation/trace identifiers.
- [ ] Define explicit run states, for example: `queued`, `planning`, `awaiting_approval`, `executing`, `validating`, `reporting`, `completed`, `failed`, `cancelled`.
- [ ] Define typed terminal and recoverable error categories.
- [ ] Define limits for maximum plan steps, model calls, tool calls, query executions, wall-clock duration, tokens, rows and report size.
- [ ] Ensure all persisted objects are scoped to the authenticated client/tenant.

## 1.2 Add orchestration without moving security into prompts

- [ ] Introduce an `agent/` package (or the repository's established equivalent) for orchestration-specific code.
- [ ] Define an agent state schema containing the user objective, authorized scope reference, plan, completed steps, pending steps, evidence references, budget counters and run status.
- [ ] Implement a planner that produces a structured plan with purpose, required inputs, expected outputs, dependencies and completion criteria for each step.
- [ ] Validate plans deterministically before execution: reject unsupported step types, excessive depth/length, unauthorized capabilities and budget violations.
- [ ] Implement a bounded execution loop with explicit stop conditions.
- [ ] Support sequential steps and conditional continuation based on validated tool results.
- [ ] Add cancellation and deadline propagation.
- [ ] Persist state transitions and enough checkpoint data to resume safely.
- [ ] Ensure the agent cannot modify its own permissions, budget limits or security policy.
- [ ] Keep the existing `QueryPipeline` behind a narrow analytical tool interface; do not let the planner construct a database connection or execute raw SQL directly.

## 1.3 Expose existing analytical capabilities as tools

- [ ] Define a typed tool contract with name, description, input schema, output schema, required permissions, timeout and side-effect classification.
- [ ] Wrap the existing governed query pipeline as an `execute_analytical_query` capability.
- [ ] Expose schema/semantic-context discovery only within the authenticated client's existing query scope.
- [ ] Expose result metadata such as columns, row count, truncation/pagination state, assumptions, query ID and execution metrics.
- [ ] Ensure tool errors are structured and distinguish invalid SQL, denied scope, timeout, unavailable database, cost refusal and transient infrastructure failures.
- [ ] Preserve audit records for every executed query and correlate them to the parent agent run.
- [ ] Ensure tool output is bounded; do not place arbitrarily large result sets into the LLM context.
- [ ] Add a deterministic result summarizer for large tabular outputs, preserving references to the underlying result.

## 1.4 API and run lifecycle

- [ ] Add versioned endpoints to submit an analysis objective and retrieve run status.
- [ ] Add endpoints to retrieve the plan, step history, evidence and report artifact, subject to the same client authorization.
- [ ] Add cancellation and, where safe, resume endpoints.
- [ ] Decide whether runs execute inline initially or through a background worker. If background execution is introduced, make submission idempotent and persist the run before enqueueing.
- [ ] Return a run ID for long-running tasks rather than holding an HTTP request open.
- [ ] Add request/response schemas and stable error contracts.

## 1.5 Tests

- [ ] Test valid plan parsing and invalid plan rejection.
- [ ] Test maximum-step, time, token and tool-call limits.
- [ ] Test that the agent can invoke the existing pipeline but cannot bypass its SQL guard.
- [ ] Test tenant/client scope propagation through every tool call.
- [ ] Test cancellation, timeout and model/tool failure behavior.
- [ ] Test that a run cannot read another client's state, results or artifacts.
- [ ] Test deterministic state transitions independently of the LLM.
- [ ] Add an end-to-end test for a two- or three-step analytical investigation.

**Exit criteria**

- [ ] A user can submit a broad question and receive a visible plan and a completed multi-step analysis.
- [ ] Every database operation still passes through existing SQL validation and read-only execution.
- [ ] Runs are bounded, persisted and auditable.

---

# Phase 2 — Analytical skills and evidence model

**Objective:** Turn useful analytical operations into reusable, independently testable capabilities.

## 2.1 Establish a skill contract

- [ ] Define a skill manifest with stable name, version, description, input/output schemas, required permissions, execution limits and implementation entry point.
- [ ] Separate skill instructions from executable code.
- [ ] Define skill result envelopes with status, structured data, warnings, provenance and references to generated artifacts.
- [ ] Define compatibility and versioning rules.
- [ ] Define deterministic skills versus model-assisted skills explicitly.
- [ ] Add contract tests that every skill must pass.
- [ ] Keep skill discovery metadata separate from secrets and privileged runtime configuration.

## 2.2 Implement the initial analytical skill set

- [ ] `schema_discovery`: describe available tables, columns, relationships and semantic context within the caller's authorized scope.
- [ ] `query_execution`: invoke the existing governed query pipeline; never execute unvalidated SQL.
- [ ] `result_profiling`: calculate row counts, null rates, distinct counts, distributions and basic data-quality indicators where appropriate.
- [ ] `statistical_analysis`: perform deterministic descriptive statistics, comparisons and trend calculations with explicit assumptions.
- [ ] `trend_analysis`: compute time-series changes, growth rates and period-over-period comparisons with defined handling for missing periods.
- [ ] `segmentation_analysis`: compare groups or categories using deterministic calculations.
- [ ] `chart_specification`: produce validated chart specifications from structured result data.
- [ ] `evidence_catalog`: register query IDs, result references, calculations, source scope and timestamps for later report citations.
- [ ] Keep the initial set small; add skills only when they support a demonstrated analytical workflow.

## 2.3 Evidence and provenance

- [ ] Define an immutable evidence reference model for query results, calculations, schema context and retrieved business definitions.
- [ ] Give each evidence item a stable ID and source type.
- [ ] Record the query ID or calculation ID, execution timestamp, authorized scope fingerprint and relevant parameters.
- [ ] Store large result sets outside the model context and pass bounded summaries plus evidence references.
- [ ] Require findings to reference one or more evidence IDs.
- [ ] Distinguish observed facts, computed metrics, model-generated interpretations, assumptions and recommendations.
- [ ] Prevent report generation from citing evidence that does not belong to the current authorized run.
- [ ] Define retention and deletion behavior for result artifacts and run evidence.

**Exit criteria**

- [ ] Skills can be invoked without the agent and tested independently.
- [ ] Every analytical finding can be traced to data or a documented calculation.
- [ ] Skills return typed, bounded results with consistent error semantics.

---

# Phase 3 — Report Generation Skill (first-class portfolio component)

**Objective:** Build a reusable reporting capability that turns validated analytical findings and evidence into a polished, auditable deliverable.

This is a core component of the product, not merely a final prompt that asks an LLM to summarize the conversation.

## 3.1 Define the report contract and lifecycle

- [ ] Create a `report_generation` skill with a versioned manifest and typed input/output models.
- [ ] Define input as structured findings, evidence references, analysis scope, audience, reporting objective, time period, assumptions, warnings and requested report format.
- [ ] Define output as a report artifact reference, report metadata, validation results and a structured section outline.
- [ ] Support report profiles such as executive summary, operational analysis and detailed analyst report.
- [ ] Make report generation idempotent for the same run, input version and report profile.
- [ ] Store report status and artifact metadata independently from the conversational response.
- [ ] Define a report schema with sections, claims, metrics, charts, tables, evidence references, assumptions and limitations.

## 3.2 Separate analytical truth from narrative generation

- [ ] Implement deterministic metric formatting and calculation helpers.
- [ ] Generate tables and chart specifications from validated structured data.
- [ ] Use the LLM to draft explanations, transitions, executive summaries and recommendations—not to invent metric values.
- [ ] Require every quantitative claim to reference an evidence item or deterministic calculation.
- [ ] Preserve units, currency, timezone, denominator, comparison period and rounding rules.
- [ ] Label correlation, association and descriptive observations accurately; do not present them as proven causation.
- [ ] Require recommendations to state the evidence and assumptions on which they depend.
- [ ] Include caveats when sample size, data coverage, freshness or quality is insufficient.
- [ ] Avoid unsupported forecasts unless a defined forecasting method and evaluation evidence exist.

## 3.3 Report structure and presentation

- [ ] Implement a default report structure:
  - Title, reporting period and generation metadata.
  - Executive summary.
  - Business question and analytical scope.
  - Key findings.
  - Supporting metrics, tables and charts.
  - Interpretation and possible contributing factors.
  - Recommendations and suggested next investigations.
  - Methodology, assumptions and limitations.
  - Evidence/source appendix.
- [ ] Support configurable section inclusion and ordering.
- [ ] Create a consistent visual/report theme with accessible typography and chart labels.
- [ ] Include report metadata: run ID, generated timestamp, report version, skill version and data freshness.
- [ ] Ensure charts have titles, axis labels, units, legends where needed and accessible descriptions.
- [ ] Handle empty results, partial results, truncated results and conflicting evidence explicitly.
- [ ] Keep the report readable when charts or optional sections are absent.

## 3.4 Rendering and artifact formats

- [ ] Make Markdown the canonical first output format because it is easy to test, diff and version.
- [ ] Add HTML rendering using templates with escaped/untrusted content handling.
- [ ] Evaluate PDF export as a subsequent format; do not make PDF generation block the first usable reporting milestone.
- [ ] Store generated artifacts in configured object storage or a controlled local development artifact store.
- [ ] Store metadata and ownership in PostgreSQL; avoid storing large binary artifacts directly in ordinary run rows.
- [ ] Generate short-lived, authorization-checked download links if remote object storage is used.
- [ ] Add artifact retention and cleanup policies.
- [ ] Ensure a report can be regenerated from persisted structured inputs and a known skill/template version.

## 3.5 Report validation and safety

- [ ] Validate the report object against its schema before rendering.
- [ ] Validate that every quantitative claim has an evidence reference.
- [ ] Validate that referenced evidence belongs to the current run and authorized client.
- [ ] Check that displayed numbers match the referenced metric values after formatting.
- [ ] Detect missing units, comparison periods and denominators where required.
- [ ] Flag causal language when the analysis only supports correlation or description.
- [ ] Sanitize HTML and prevent script injection from user questions, database values or retrieved content.
- [ ] Do not allow report text to trigger tools or change agent execution state.
- [ ] Record validation warnings and block publication when critical validation fails.
- [ ] Support human review/approval before a report is marked published or shared externally.

## 3.6 Report evaluation

- [ ] Create golden report cases with known findings, evidence and expected sections.
- [ ] Test evidence coverage: percentage of factual/quantitative claims with valid provenance.
- [ ] Test numerical fidelity against source metrics.
- [ ] Test section completeness and schema validity.
- [ ] Test hallucinated metric detection with adversarial examples.
- [ ] Test handling of incomplete, contradictory and stale data.
- [ ] Test rendering with long tables, empty sections, unusual characters and untrusted text.
- [ ] Evaluate narrative quality with a rubric and human review; do not use an LLM-only score as the sole quality gate.
- [ ] Track report-generation latency, token use and cost.

**Exit criteria**

- [ ] The report skill can be invoked independently with structured input.
- [ ] It produces a downloadable, evidence-backed Markdown report and a rendered HTML version.
- [ ] Quantitative claims are traceable and validated.
- [ ] Reports are reproducible from stored inputs and versioned templates.
- [ ] The agent can invoke the skill as one step in a larger workflow.

---

# Phase 4 — Multi-step investigation, validation and human oversight

**Objective:** Make the agent capable of investigating an objective, checking its own analytical work and asking for approval when appropriate.

## 4.1 Investigation workflow

- [ ] Add a workflow for broad questions that require multiple queries and analytical steps.
- [ ] Let the planner choose from registered skills based on their descriptions and schemas.
- [ ] Support dependencies between steps and conditional branches.
- [ ] Support limited parallel execution only for independent, read-only tasks.
- [ ] Aggregate results into a shared evidence catalog rather than relying on free-form conversation history.
- [ ] Ask a focused clarification question when the requested metric, period, segment or business definition is genuinely ambiguous.
- [ ] Detect when the available data cannot answer the question and explain the limitation.
- [ ] Stop when the objective is satisfied, the plan is exhausted or a configured budget is reached.

## 4.2 Independent validation

- [ ] Add a validation stage that checks whether the evidence supports each proposed finding.
- [ ] Recompute critical metrics deterministically where possible.
- [ ] Check query/result consistency, comparison periods, denominators and missing data.
- [ ] Detect duplicate or contradictory findings.
- [ ] Request a targeted follow-up query when evidence is insufficient and budget allows.
- [ ] Keep validation separate from the agent's narrative-generation prompt.
- [ ] Record validation outcomes and unresolved caveats.

## 4.3 Human-in-the-loop

- [ ] Define approval policies for expensive queries, sensitive scopes and report publication.
- [ ] Persist approval requests with run ID, proposed action, reason, scope and expiry.
- [ ] Require the approving user to be authorized for the affected client/tenant.
- [ ] Resume the workflow from a checkpoint after approval or rejection.
- [ ] Record approver identity, decision, timestamp and any supplied comment.
- [ ] Ensure rejection cannot be silently overridden by the agent.
- [ ] Allow users to cancel a run and prevent subsequent tool calls after cancellation.

**Exit criteria**

- [ ] The agent can investigate a broad objective through multiple governed operations.
- [ ] Findings are validated against evidence.
- [ ] Approval and rejection paths are auditable and enforceable.

---

# Phase 5 — Memory, persistence, resilience and operational maturity

**Objective:** Make long-running analytical work durable and diagnosable without introducing unnecessary memory complexity.

## 5.1 Persistence and memory

- [ ] Persist runs, plans, step states, tool-call metadata, approvals, evidence references and report metadata.
- [ ] Implement checkpoint/resume semantics for interrupted runs.
- [ ] Keep working state separate from long-term knowledge.
- [ ] Persist conversation/session references without treating the entire transcript as authoritative business knowledge.
- [ ] Add semantic retrieval only when there is a clear use case, such as retrieving approved business glossary entries or prior reports.
- [ ] Apply tenant/client authorization to memory retrieval and artifact access.
- [ ] Provide retention, export and deletion behavior for stored sessions and artifacts.

## 5.2 Failure handling

- [ ] Define retry policies by failure category; do not retry policy denials or deterministic validation failures blindly.
- [ ] Use bounded exponential backoff with jitter for transient provider or infrastructure failures.
- [ ] Make task submission, checkpoint writes and artifact creation idempotent.
- [ ] Handle duplicate queue delivery safely.
- [ ] Define behavior when an MCP/tool server or model provider is unavailable.
- [ ] Add per-provider and per-tool timeouts.
- [ ] Ensure partial runs are clearly marked and do not appear as successful reports.
- [ ] Add dead-letter handling or an equivalent operator-visible failure path for exhausted background tasks.
- [ ] Test worker termination and restart during an active run.

## 5.3 Observability and cost control

- [ ] Create a trace spanning request, planning, each agent transition, skill/tool invocation, database query, validation and report rendering.
- [ ] Propagate run ID, step ID, client ID and trace context across background jobs.
- [ ] Record model/provider, model latency, token usage and estimated cost per model call.
- [ ] Record tool latency, retry count, result size and failure category.
- [ ] Add run-level counters for model calls, tool calls, query executions and elapsed time.
- [ ] Add dashboards for task completion, failure rate, p50/p95 duration, cost per completed task and report validation failures.
- [ ] Avoid logging raw prompts, secrets, sensitive query values or full result sets by default.
- [ ] Add configurable retention and redaction for traces and audit data.

**Exit criteria**

- [ ] Interrupted runs can recover without duplicating unsafe work.
- [ ] Operators can inspect why a run succeeded, failed or stopped.
- [ ] Cost and execution limits are enforced and visible.

---

# Phase 6 — MCP interoperability

**Objective:** Expose selected capabilities through MCP and allow the agent to consume external MCP tools without making MCP a prerequisite for the core product.

## 6.1 MCP server

- [ ] Select a small, stable set of read-only capabilities to expose first.
- [ ] Implement an MCP server using the official Python MCP SDK or its supported high-level server API.
- [ ] Expose tools with clear descriptions and typed input schemas.
- [ ] Reuse the same authorization and validation layer used by internal tool calls.
- [ ] Ensure MCP invocation cannot bypass query scope, SQL guardrails, budgets or audit logging.
- [ ] Define authentication and transport configuration for local development and remote deployment.
- [ ] Add integration tests with a real MCP client.
- [ ] Document tool semantics, limits, errors and security assumptions.

## 6.2 MCP client

- [ ] Implement a client adapter for connecting to configured MCP servers.
- [ ] Discover remote tools and normalize their schemas into the internal tool contract.
- [ ] Require explicit server allowlisting and per-tool authorization.
- [ ] Treat remote tool descriptions and outputs as untrusted data.
- [ ] Enforce timeouts, output-size limits and concurrency limits.
- [ ] Record server identity and tool provenance in execution traces.
- [ ] Handle server disconnects and protocol errors predictably.
- [ ] Do not automatically trust or execute every discovered tool.

## 6.3 Demonstration

- [ ] Connect a local development MCP server that exposes a useful read-only capability.
- [ ] Demonstrate one task that combines an internal analytical skill with an external MCP tool.
- [ ] Document how to configure, authorize, inspect and revoke an MCP server connection.

**Exit criteria**

- [ ] The product exposes at least one useful capability through MCP.
- [ ] The agent can consume an explicitly configured external MCP server.
- [ ] MCP tools remain subject to the same execution, security and observability policies.

---

# Phase 7 — Evaluation, release quality and portfolio presentation

**Objective:** Prove that the agent is useful, safe, measurable and runnable by another engineer.

## 7.1 Evaluation suite

- [ ] Preserve the existing single-query golden evaluation as a baseline.
- [ ] Add multi-step task cases with expected intermediate evidence and final outcomes.
- [ ] Include ambiguous questions, unsupported questions and insufficient-data scenarios.
- [ ] Include adversarial prompts attempting to bypass SQL, tenant and tool restrictions.
- [ ] Include transient tool failure, timeout, malformed model output and interrupted-run cases.
- [ ] Measure task success, evidence coverage, answer correctness, SQL success, tool-selection quality, recovery success, latency and cost.
- [ ] Compare the original single-query pipeline with the agentic workflow on tasks where both approaches are applicable.
- [ ] Run deterministic checks in CI and model-dependent evaluations in a controlled scheduled workflow.
- [ ] Store evaluation datasets and score outputs with version information.
- [ ] Set explicit regression thresholds before calling the agent production-ready.

## 7.2 Security and performance verification

- [ ] Test cross-client access to runs, evidence and reports.
- [ ] Test prompt injection in business glossary content, retrieved documents, database text and tool outputs.
- [ ] Test oversized tool outputs and report inputs.
- [ ] Test query cost and token-budget exhaustion.
- [ ] Load-test concurrent runs and background workers.
- [ ] Test database connection pool behavior under concurrent analytical work.
- [ ] Verify cancellation and timeout behavior under load.
- [ ] Run dependency and container security checks.
- [ ] Document known limitations and threat model.

## 7.3 Developer and user experience

- [ ] Extend the demo UI to show the objective, plan, current step and run status.
- [ ] Let users inspect tool calls and evidence without exposing secrets or unauthorized data.
- [ ] Show progress, approval requests, warnings and partial-failure states.
- [ ] Add a report viewer with download/export options.
- [ ] Allow users to inspect the evidence behind a finding.
- [ ] Provide a seeded demo dataset and repeatable demo scenarios.
- [ ] Keep the API usable independently of the demo frontend.

## 7.4 Documentation and release

- [ ] Rename/reposition the product as `Agentic Data Analyst` while retaining clear migration and repository history.
- [ ] Write a new README explaining the problem, architecture, capabilities, security model and demo.
- [ ] Add architecture diagrams for the request lifecycle, orchestration graph, skill boundary and report-generation pipeline.
- [ ] Document local setup, environment configuration, seeded data and test commands.
- [ ] Document API endpoints and example requests/responses.
- [ ] Document skill authoring and registration.
- [ ] Document MCP server/client setup and security configuration.
- [ ] Publish an evaluation methodology and representative benchmark results.
- [ ] Add a short demo video showing a multi-step investigation and report generation.
- [ ] Add ADRs explaining important design trade-offs.
- [ ] Publish a versioned release with a changelog and reproducible deployment instructions.

**Exit criteria**

- [ ] A new developer can run the project and reproduce the demo.
- [ ] A reviewer can inspect the agent's plan, tool calls, evidence and report.
- [ ] Evaluation results support the project's claims.
- [ ] Security and operational limitations are documented.

---

# Recommended first end-to-end milestone

Do not wait until every phase is complete to demonstrate value. Build this narrow vertical slice first:

1. User asks: "Compare monthly revenue by region for the last six months and identify the largest decline."
2. Agent creates a short structured plan.
3. Agent discovers the authorized schema/context.
4. Agent invokes the existing governed query pipeline.
5. Agent receives bounded results and registers evidence.
6. Agent invokes deterministic trend/segmentation analysis.
7. Agent validates the key metric and comparison period.
8. Agent invokes the Report Generation Skill.
9. Report skill produces a Markdown report with a summary, table, chart specification, evidence references and limitations.
10. User can inspect the run and retrieve the report.

- [ ] Implement this vertical slice before expanding the number of agents, skills or integrations.
- [ ] Add tests for every boundary in the slice.
- [ ] Record a demo and baseline evaluation result.

# Suggested initial package direction

Adapt names to the existing repository conventions after Phase 0; do not force a large restructure merely to match this example.

```text
ai_bi_analytics/
├── agent/
│   ├── state.py
│   ├── planner.py
│   ├── graph.py
│   ├── runner.py
│   ├── policies.py
│   └── checkpoints.py
├── skills/
│   ├── contracts.py
│   ├── registry.py
│   ├── analytical_query/
│   ├── result_profiling/
│   ├── statistical_analysis/
│   ├── trend_analysis/
│   ├── chart_specification/
│   └── report_generation/
│       ├── manifest.yaml
│       ├── models.py
│       ├── skill.py
│       ├── validation.py
│       ├── renderers/
│       │   ├── markdown.py
│       │   └── html.py
│       └── templates/
├── evidence/
│   ├── models.py
│   ├── catalog.py
│   └── storage.py
├── mcp/
│   ├── server.py
│   └── client.py
└── ...
```

# Definition of done for the portfolio project

The project is ready to be presented as a substantial Agentic AI engineering portfolio piece when:

- [ ] A user can delegate a multi-step analytical objective, not just ask for one SQL query.
- [ ] The agent creates and executes a bounded, inspectable plan.
- [ ] All database access remains behind existing governed query execution.
- [ ] Skills have typed contracts, tests and explicit permissions.
- [ ] Findings are supported by traceable evidence.
- [ ] The Report Generation Skill produces a polished, reproducible report artifact.
- [ ] Runs persist, recover from supported failures and respect cancellation.
- [ ] Human approval is enforced for configured sensitive actions.
- [ ] MCP interoperability is demonstrated without weakening security boundaries.
- [ ] Evaluation measures task quality, evidence quality, reliability, latency and cost.
- [ ] The complete application is reproducibly deployable and documented.

---

## Scope discipline

Build in this order:

**Governed agent vertical slice → evidence and skills → Report Generation Skill → validation and human approval → resilience and observability → MCP interoperability → portfolio polish.**

Do not start by building a generic agent framework, a large multi-agent organization, unrestricted code execution, or a marketplace of skills. Those are distractions until the analytical workflow proves useful and reliable.
