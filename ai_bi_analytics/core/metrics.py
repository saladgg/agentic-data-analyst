"""
Application metrics (audit OPS-2).

Instruments are created on OpenTelemetry's proxy meter at import time:
they record nothing until ``core.telemetry.setup_telemetry`` installs a
provider, and then start exporting without being re-created.

Attribute values are low-cardinality on purpose (model, outcome, error
code, client id); questions, SQL and table names stay in logs and traces.
"""

from opentelemetry import metrics

_meter = metrics.get_meter("ai_bi_analytics")

queries = _meter.create_counter(
    "aibi.queries",
    description="Answered /api/query requests, by source (llm or cache).",
)
llm_duration = _meter.create_histogram(
    "aibi.llm.duration",
    unit="s",
    description="LLM call latency, by model and outcome.",
)
llm_tokens = _meter.create_counter(
    "aibi.llm.tokens",
    unit="{token}",
    description="LLM tokens, by model and type (input or output).",
)
cache_lookups = _meter.create_counter(
    "aibi.cache.lookups",
    description="Response cache lookups, by result (hit, miss or error).",
)
budget_denials = _meter.create_counter(
    "aibi.budget.denials",
    description="Requests refused by a daily token budget, by scope.",
)
budget_record_failures = _meter.create_counter(
    "aibi.budget.record_failures",
    description="Token spend that couldn't be recorded (Redis errors).",
)
audit_failures = _meter.create_counter(
    "aibi.audit.failures",
    description="Audit log entries that couldn't be written.",
)
query_cost_rejections = _meter.create_counter(
    "aibi.query.cost_rejections",
    description="Queries refused by the EXPLAIN cost gate.",
)
query_corrections = _meter.create_counter(
    "aibi.query.corrections",
    description="Self-correction retries, by outcome (fixed or failed).",
)
schema_cache_lookups = _meter.create_counter(
    "aibi.schema_cache.lookups",
    description="Query-scope cache lookups, by result (hit or miss).",
)
errors = _meter.create_counter(
    "aibi.errors",
    description="Client-visible errors, by stable error code.",
)
rate_limit_denials = _meter.create_counter(
    "aibi.rate_limit.denials",
    description="Requests rejected by the rate limiter.",
)
rate_limit_fail_open = _meter.create_counter(
    "aibi.rate_limit.fail_open",
    description="Requests served unthrottled because Redis was unreachable.",
)
query_rows = _meter.create_histogram(
    "aibi.query.rows",
    unit="{row}",
    description="Rows returned per executed query.",
)
query_truncations = _meter.create_counter(
    "aibi.query.truncated",
    description="Executed queries whose result hit MAX_RESULT_ROWS.",
)

# Analysis runs (agent backlog RUN-5).
agent_runs = _meter.create_counter(
    "aibi.agent.runs",
    description="Analysis runs that reached a terminal state, by status.",
)
agent_run_duration = _meter.create_histogram(
    "aibi.agent.run.duration",
    unit="s",
    description="Analysis run wall time from start to terminal state, by status.",
)
agent_steps = _meter.create_counter(
    "aibi.agent.steps",
    description="Executed run steps, by tool and outcome (ok or an error code).",
)
agent_oversight = _meter.create_counter(
    "aibi.agent.oversight",
    description=(
        "What runs asked people, by kind (clarification, plan or spend) and "
        "outcome (asked, answered, approved, rejected or expired)."
    ),
)
agent_validations = _meter.create_counter(
    "aibi.agent.validations",
    description="Validation checks on runs' findings, by check and outcome.",
)
agent_reports = _meter.create_counter(
    "aibi.agent.reports",
    description="Reports built, by narrative (model or template) and reason.",
)
agent_report_duration = _meter.create_histogram(
    "aibi.agent.report.duration",
    unit="s",
    description="Time to narrate and build a run's report.",
)
agent_run_tokens = _meter.create_counter(
    "aibi.agent.run.tokens",
    unit="{token}",
    description="LLM tokens spent by analysis runs, by type (input or output).",
)
