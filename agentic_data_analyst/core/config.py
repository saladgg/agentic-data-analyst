"""
Application configuration (audit ARCH-2).

Every tunable lives here, read from the environment (and a local ``.env``)
once. Code gets the values from ``get_settings()`` or, in request
handling, from the app's own ``Settings`` (``app.state.settings``, which
``create_app`` takes as an argument); nothing reads ``os.environ``
directly or builds clients at import time.
"""

import os
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RedisDsn,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

Environment = Literal["development", "staging", "production"]
DEFAULT_LLM_MODEL = "gpt-4o-mini"


class ModelPrice(BaseModel):
    """USD per million tokens."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)


class Settings(BaseSettings):
    """
    Application settings loaded from environment variables.

    Attributes:
        app_name (str): Application name.
        env (Environment): development, staging or production. Anything
            but development enforces the production safety checks.
        log_level (str): Logging verbosity level.
        api_key (SecretStr | None): Legacy single API key (client "default").
        api_keys (list[str]): ``client_id:sha256hex`` entries, one per client.
        database_url (str): SQLAlchemy database connection string.
        db_connect_timeout_seconds (int): Connection attempt timeout.
        db_pool_size / db_max_overflow (int): SQLAlchemy pool sizing.
        redis_url (RedisDsn): Redis for rate limiting and caching.
        redis_socket_timeout_seconds (float): Redis connect/read timeout.
        llm_provider (str): Registered LLM provider name.
        openai_api_key (SecretStr | None): OpenAI API key.
        llm_sql_model / llm_explain_model / llm_plan_model /
            llm_narrate_model (str): Model per task.
        llm_sql_max_tokens / llm_explain_max_tokens / llm_plan_max_tokens /
            llm_narrate_max_tokens (int): Output cap per task.
        llm_timeout_seconds (float): Per-attempt LLM request timeout.
        llm_max_retries (int): Retries on transient LLM errors.
        llm_prices (dict): USD per million tokens, by model.
        schema_cache_ttl_seconds (int): How long an introspected query
            scope is reused (0 disables).
        worker_threads (int): Threadpool size for the sync request path.
        db_statement_timeout_ms (int): Server-side cap on any single query.
        db_idle_in_transaction_timeout_ms (int): Server-side cap on a
            session sitting idle inside an open transaction.
        rate_limit_requests (int): Requests allowed per client per window.
        rate_limit_window_seconds (int): Sliding-window length.
        max_question_length (int): Longest accepted question, in characters.
        max_result_rows (int): Most rows a query may return; more are
            truncated (the database stops at the cap).
        explanation_sample_rows (int): Rows sent to the LLM for explanation.
        cache_max_bytes (int): Responses larger than this aren't cached.
        queryable_schema (str): The one schema the LLM sees and queries.
        queryable_tables (list[str]): Tables/views the LLM may use. Empty
            means every table in ``queryable_schema`` (development only).
        redacted_columns (list[str]): ``table.column`` or ``column``
            entries hidden from the LLM and rejected by the SQL guard.
        agent_* : Analysis runs (docs/architecture.md, "Agent layer").
    """

    app_name: str = Field(default="agentic-data-analyst", alias="APP_NAME")
    env: Environment = Field(default="development", alias="ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    # None: JSON outside development, text in development (audit OPS-2).
    log_format: Literal["json", "text"] | None = Field(default=None, alias="LOG_FORMAT")
    # Questions are user text and may be sensitive: by default logs carry
    # a hash and length, not the text.
    log_questions: bool = Field(default=False, alias="LOG_QUESTIONS")
    # Traces and metrics over OTLP; exporter settings come from the standard
    # OTEL_EXPORTER_OTLP_* variables.
    otel_enabled: bool = Field(default=False, alias="OTEL_ENABLED")

    api_key: SecretStr | None = Field(default=None, alias="API_KEY")
    api_keys: Annotated[list[str], NoDecode] = Field(
        default_factory=list, alias="API_KEYS"
    )
    # repr=False: both URLs can carry passwords.
    database_url: str = Field(alias="DATABASE_URL", repr=False)
    db_connect_timeout_seconds: int = Field(
        default=5, gt=0, alias="DB_CONNECT_TIMEOUT_SECONDS"
    )
    db_pool_size: int = Field(default=5, ge=1, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=10, ge=0, alias="DB_MAX_OVERFLOW")
    db_statement_timeout_ms: int = Field(
        default=5000, gt=0, alias="DB_STATEMENT_TIMEOUT_MS"
    )
    db_idle_in_transaction_timeout_ms: int = Field(
        default=10000, gt=0, alias="DB_IDLE_IN_TRANSACTION_TIMEOUT_MS"
    )

    redis_url: RedisDsn = Field(
        default=RedisDsn("redis://localhost:6379/0"), alias="REDIS_URL", repr=False
    )
    redis_socket_timeout_seconds: float = Field(
        default=2.0, gt=0, alias="REDIS_SOCKET_TIMEOUT_SECONDS"
    )

    rate_limit_requests: int = Field(default=5, gt=0, alias="RATE_LIMIT_REQUESTS")
    rate_limit_window_seconds: int = Field(
        default=60, gt=0, alias="RATE_LIMIT_WINDOW_SECONDS"
    )
    # When Redis is unreachable: false (default) rejects requests with 503,
    # keeping LLM spend bounded; true serves them unthrottled.
    rate_limit_fail_open: bool = Field(default=False, alias="RATE_LIMIT_FAIL_OPEN")

    queryable_schema: str = Field(default="public", alias="QUERYABLE_SCHEMA")
    queryable_tables: Annotated[list[str], NoDecode] = Field(
        default_factory=list, alias="QUERYABLE_TABLES"
    )
    redacted_columns: Annotated[list[str], NoDecode] = Field(
        default_factory=list, alias="REDACTED_COLUMNS"
    )

    max_result_rows: int = Field(
        default=1000, ge=1, le=100_000, alias="MAX_RESULT_ROWS"
    )
    explanation_sample_rows: int = Field(
        default=20, ge=1, le=500, alias="EXPLANATION_SAMPLE_ROWS"
    )
    cache_max_bytes: int = Field(default=512_000, ge=0, alias="CACHE_MAX_BYTES")
    cache_ttl_seconds: int = Field(default=300, ge=0, alias="CACHE_TTL_SECONDS")
    schema_cache_ttl_seconds: int = Field(
        default=300, ge=0, alias="SCHEMA_CACHE_TTL_SECONDS"
    )
    # Semantic context (audit FEAT-3). Text columns with at most this many
    # distinct values have them listed in the prompt (0 disables).
    schema_sample_values: int = Field(
        default=10, ge=0, le=50, alias="SCHEMA_SAMPLE_VALUES"
    )
    # TOML file with a [glossary] and [[examples]] for the SQL prompt.
    semantic_context_file: Path | None = Field(
        default=None, alias="SEMANTIC_CONTEXT_FILE"
    )
    # Retries after the guard or the database rejects generated SQL, with
    # the error fed back to the model (audit FEAT-2). 0 disables.
    self_correction_attempts: int = Field(
        default=1, ge=0, le=3, alias="SELF_CORRECTION_ATTEMPTS"
    )

    # Daily LLM token budgets (audit FEAT-9), reset at 00:00 UTC. 0 means
    # unlimited. CLIENT_TOKEN_BUDGETS overrides the per-client default:
    # "client_id:tokens,...".
    client_daily_token_budget: int = Field(
        default=0, ge=0, alias="CLIENT_DAILY_TOKEN_BUDGET"
    )
    client_token_budgets: Annotated[list[str], NoDecode] = Field(
        default_factory=list, alias="CLIENT_TOKEN_BUDGETS"
    )
    global_daily_token_budget: int = Field(
        default=0, ge=0, alias="GLOBAL_DAILY_TOKEN_BUDGET"
    )

    # Pagination cursors (audit FEAT-4) are signed with this key. Unset: a
    # random key per process, so cursors don't survive a restart or work
    # across replicas.
    cursor_secret: SecretStr | None = Field(default=None, alias="CURSOR_SECRET")
    cursor_ttl_seconds: int = Field(
        default=900, ge=60, le=86_400, alias="CURSOR_TTL_SECONDS"
    )

    # Query audit log (audit FEAT-1): a separate, INSERT-only connection.
    # Unset disables the audit log.
    audit_database_url: str | None = Field(
        default=None, alias="AUDIT_DATABASE_URL", repr=False
    )
    audit_schema: str = Field(default="audit", alias="AUDIT_SCHEMA")

    # Per-client tables, redactions and row filters (audit FEAT-7); TOML.
    access_policy_file: Path | None = Field(default=None, alias="ACCESS_POLICY_FILE")

    # API hygiene (audit FEAT-6).
    # Interactive docs (/docs, /redoc, /openapi.json): None means on in
    # development only.
    docs_enabled: bool | None = Field(default=None, alias="DOCS_ENABLED")
    # Browser origins allowed to call the API (CORS). Empty: none.
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=list, alias="CORS_ORIGINS"
    )
    max_request_bytes: int = Field(
        default=65_536, ge=1_024, le=10_485_760, alias="MAX_REQUEST_BYTES"
    )
    # Strict-Transport-Security max-age; 0 sends no HSTS header.
    hsts_max_age: int = Field(default=0, ge=0, alias="HSTS_MAX_AGE")

    # EXPLAIN cost gate (audit FEAT-5, Postgres only). 0 disables a cap.
    max_query_cost: float = Field(default=0, ge=0, alias="MAX_QUERY_COST")
    max_query_rows_estimate: int = Field(
        default=0, ge=0, alias="MAX_QUERY_ROWS_ESTIMATE"
    )

    max_question_length: int = Field(
        default=500, ge=10, le=4000, alias="MAX_QUESTION_LENGTH"
    )

    llm_provider: str = Field(default="openai", alias="LLM_PROVIDER")
    openai_api_key: SecretStr | None = Field(default=None, alias="OPENAI_API_KEY")
    llm_sql_model: str = Field(default=DEFAULT_LLM_MODEL, alias="LLM_SQL_MODEL")
    llm_explain_model: str = Field(default=DEFAULT_LLM_MODEL, alias="LLM_EXPLAIN_MODEL")
    # The analysis planner (agent backlog PLAN-1).
    llm_plan_model: str = Field(default=DEFAULT_LLM_MODEL, alias="LLM_PLAN_MODEL")
    # The report narrator (agent backlog RPT-3).
    llm_narrate_model: str = Field(default=DEFAULT_LLM_MODEL, alias="LLM_NARRATE_MODEL")
    # SQL generation returns JSON with the query, the tables used and any
    # assumptions; 250 tokens (the old cap) cut off longer queries.
    llm_sql_max_tokens: int = Field(
        default=1000, ge=64, le=16_000, alias="LLM_SQL_MAX_TOKENS"
    )
    llm_explain_max_tokens: int = Field(
        default=400, ge=16, le=16_000, alias="LLM_EXPLAIN_MAX_TOKENS"
    )
    llm_plan_max_tokens: int = Field(
        default=1500, ge=256, le=16_000, alias="LLM_PLAN_MAX_TOKENS"
    )
    llm_narrate_max_tokens: int = Field(
        default=1500, ge=256, le=16_000, alias="LLM_NARRATE_MAX_TOKENS"
    )
    llm_timeout_seconds: float = Field(
        default=20.0, gt=0, le=300, alias="LLM_TIMEOUT_SECONDS"
    )
    llm_max_retries: int = Field(default=2, ge=0, le=10, alias="LLM_MAX_RETRIES")
    # USD per million tokens, by model name, as JSON; for the estimated cost
    # of analysis runs. A model that isn't listed has no cost.
    llm_prices: dict[str, ModelPrice] = Field(default_factory=dict, alias="LLM_PRICES")

    # Threads serving the synchronous request path (see docs/architecture.md).
    worker_threads: int = Field(default=40, ge=1, le=1000, alias="WORKER_THREADS")

    # Analysis runs (agent backlog, Phase 1). Off by default: the run routes
    # aren't mounted and the worker refuses to start (decision D-10).
    agent_enabled: bool = Field(default=False, alias="AGENT_ENABLED")
    # Run state, as a role that can only reach the agent schema (D-3).
    agent_database_url: str | None = Field(
        default=None, alias="AGENT_DATABASE_URL", repr=False
    )
    agent_schema: str = Field(default="agent", alias="AGENT_SCHEMA")
    # worker: a separate process leases queued runs (D-4). inline: the API
    # process runs them after responding (development and tests only).
    agent_execution: Literal["worker", "inline"] = Field(
        default="worker", alias="AGENT_EXECUTION"
    )
    agent_worker_concurrency: int = Field(
        default=4, ge=1, le=64, alias="AGENT_WORKER_CONCURRENCY"
    )
    # Touched on every worker poll, for a container health check.
    agent_worker_liveness_file: Path | None = Field(
        default=None, alias="AGENT_WORKER_LIVENESS_FILE"
    )
    agent_poll_interval_seconds: float = Field(
        default=1.0, gt=0, le=60, alias="AGENT_POLL_INTERVAL_SECONDS"
    )
    # A worker that stops renewing its lease for this long loses the run to
    # another worker, which resumes it from its last completed step.
    agent_lease_seconds: int = Field(
        default=60, ge=5, le=3600, alias="AGENT_LEASE_SECONDS"
    )
    # Lease expiries tolerated before a run is failed (worker_lost).
    agent_max_attempts: int = Field(default=3, ge=1, le=10, alias="AGENT_MAX_ATTEMPTS")
    # A run nobody has worked on for this long counts as stuck (the
    # aibi.agent.runs.stuck gauge).
    agent_stuck_seconds: int = Field(
        default=300, ge=10, le=86_400, alias="AGENT_STUCK_SECONDS"
    )
    # Tries after the first when the model or the database is unavailable,
    # on top of the provider's own (LLM_MAX_RETRIES), within the deadline.
    agent_max_retries: int = Field(default=3, ge=0, le=10, alias="AGENT_MAX_RETRIES")
    # The worker deletes runs that finished longer ago than this, with all
    # they stored. 0: keep them.
    agent_run_retention_days: int = Field(
        default=0, ge=0, le=3650, alias="AGENT_RUN_RETENTION_DAYS"
    )
    agent_max_objective_length: int = Field(
        default=1000, ge=10, le=8000, alias="AGENT_MAX_OBJECTIVE_LENGTH"
    )
    # Per-run budget (D-8). Server configuration only: nothing in a request
    # or a plan can raise these.
    agent_max_steps: int = Field(default=8, ge=1, le=50, alias="AGENT_MAX_STEPS")
    agent_max_ask_data_calls: int = Field(
        default=6, ge=1, le=50, alias="AGENT_MAX_ASK_DATA_CALLS"
    )
    agent_max_run_tokens: int = Field(
        default=60_000, ge=1_000, alias="AGENT_MAX_RUN_TOKENS"
    )
    agent_max_run_seconds: int = Field(
        default=300, ge=10, le=3600, alias="AGENT_MAX_RUN_SECONDS"
    )
    agent_max_active_runs_per_client: int = Field(
        default=2, ge=1, le=100, alias="AGENT_MAX_ACTIVE_RUNS_PER_CLIENT"
    )
    # Re-plans after a failed data step (PLAN-4).
    agent_max_replans: int = Field(default=2, ge=0, le=5, alias="AGENT_MAX_REPLANS")
    # Evidence kept per run, in bytes of JSON (EVD-1).
    agent_max_evidence_bytes: int = Field(
        default=2_000_000, ge=10_000, alias="AGENT_MAX_EVIDENCE_BYTES"
    )
    # Findings that rest on a cached answer older than this say so (VAL-2).
    agent_max_evidence_age_seconds: int = Field(
        default=3600, ge=0, alias="AGENT_MAX_EVIDENCE_AGE_SECONDS"
    )
    # Longest evidence summary shown to the planner (EVD-3).
    # A rendered report's size; tables shrink to fit it (RPT-4).
    agent_max_report_bytes: int = Field(
        default=200_000, ge=50_000, le=5_000_000, alias="AGENT_MAX_REPORT_BYTES"
    )
    agent_summary_max_chars: int = Field(
        default=2_000, ge=200, le=20_000, alias="AGENT_SUMMARY_MAX_CHARS"
    )
    # What plan validation assumes one ask_data step costs in tokens, to
    # refuse plans the run's token budget can't pay for (PLAN-3).
    agent_ask_data_token_estimate: int = Field(
        default=3_000, ge=100, alias="AGENT_ASK_DATA_TOKEN_ESTIMATE"
    )

    # A plan estimated to bring the run's tokens over this waits for an
    # approval (HITL-2, D-8). 0: no plan does.
    agent_approval_token_threshold: int = Field(
        default=0, ge=0, alias="AGENT_APPROVAL_TOKEN_THRESHOLD"
    )
    # How long a run waits for an answer or an approval before it is
    # cancelled.
    agent_input_ttl_seconds: int = Field(
        default=14_400, ge=60, le=604_800, alias="AGENT_INPUT_TTL_SECONDS"
    )

    # The MCP server (agent backlog MCP-1, D-12). Over HTTP it is mounted
    # at /mcp and authenticates each request like the API; over stdio it
    # acts as the client whose key MCP_API_KEY holds (the key, not its hash).
    mcp_enabled: bool = Field(default=False, alias="MCP_ENABLED")
    mcp_api_key: SecretStr | None = Field(default=None, alias="MCP_API_KEY")

    # SKIP_DOTENV=1 ignores a local .env, so the pre-push test hook sees the
    # same configuration as CI (which has no .env) instead of a developer's.
    # extra="ignore": .env is shared with docker compose (REDIS_PASSWORD),
    # uvicorn (FORWARDED_ALLOW_IPS) and OpenTelemetry (OTEL_EXPORTER_*), so
    # variables the app doesn't read must not stop it from starting.
    model_config = SettingsConfigDict(
        env_file=None if os.getenv("SKIP_DOTENV") else ".env",
        case_sensitive=False,
        extra="ignore",
    )

    @field_validator(
        "queryable_tables",
        "redacted_columns",
        "api_keys",
        "client_token_budgets",
        "cors_origins",
        mode="before",
    )
    @classmethod
    def _split_comma_separated(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("api_keys")
    @classmethod
    def _api_keys_well_formed(cls, value: list[str]) -> list[str]:
        from agentic_data_analyst.core.security import parse_api_key_entry

        client_ids = [parse_api_key_entry(entry)[0] for entry in value]
        duplicates = sorted({c for c in client_ids if client_ids.count(c) > 1})
        if duplicates:
            raise ValueError(f"API_KEYS has duplicate client ids: {duplicates}")
        return value

    @model_validator(mode="after")
    def _agent_has_a_store(self) -> "Settings":
        if self.agent_enabled and not self.agent_database_url:
            raise ValueError("AGENT_ENABLED needs AGENT_DATABASE_URL (run state)")
        return self

    @model_validator(mode="after")
    def _some_api_key_configured(self) -> "Settings":
        if not self.api_keys and not (self.api_key and self.api_key.get_secret_value()):
            raise ValueError("Configure API_KEYS (preferred) or API_KEY")
        return self

    @field_validator("env", mode="before")
    @classmethod
    def _normalise_env(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("log_level")
    @classmethod
    def _known_log_level(cls, value: str) -> str:
        level = value.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(
                "LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR or CRITICAL"
            )
        return level

    @property
    def effective_docs_enabled(self) -> bool:
        if self.docs_enabled is not None:
            return self.docs_enabled
        return self.env == "development"

    @field_validator("cors_origins")
    @classmethod
    def _origins_are_explicit(cls, value: list[str]) -> list[str]:
        bad = [
            o for o in value if o == "*" or not o.startswith(("http://", "https://"))
        ]
        if bad:
            raise ValueError(
                f"CORS_ORIGINS entries must be explicit http(s) origins, not {bad}"
            )
        return [o.rstrip("/") for o in value]

    @property
    def effective_log_format(self) -> Literal["json", "text"]:
        if self.log_format is not None:
            return self.log_format
        return "text" if self.env == "development" else "json"

    @field_validator("client_token_budgets")
    @classmethod
    def _budgets_well_formed(cls, value: list[str]) -> list[str]:
        for entry in value:
            client_id, sep, tokens = entry.partition(":")
            if not sep or not client_id.strip() or not tokens.strip().isdigit():
                raise ValueError(
                    "CLIENT_TOKEN_BUDGETS entries must be 'client_id:tokens': "
                    f"{entry!r}"
                )
        return value

    @property
    def token_budget_overrides(self) -> dict[str, int]:
        return {
            client_id.strip(): int(tokens)
            for client_id, _, tokens in (
                e.partition(":") for e in self.client_token_budgets
            )
        }

    @field_validator("queryable_schema", "audit_schema", "agent_schema")
    @classmethod
    def _schema_is_identifier(cls, value: str) -> str:
        # Interpolated into the connection's search_path option.
        if not _IDENTIFIER.match(value):
            raise ValueError("Schema names must be plain SQL identifiers")
        return value

    @field_validator("queryable_tables")
    @classmethod
    def _tables_are_identifiers(cls, value: list[str]) -> list[str]:
        bad = [t for t in value if not _IDENTIFIER.match(t)]
        if bad:
            raise ValueError(f"QUERYABLE_TABLES has invalid names: {bad}")
        return value

    @field_validator("redacted_columns")
    @classmethod
    def _redactions_are_identifiers(cls, value: list[str]) -> list[str]:
        bad = [
            entry
            for entry in value
            if not all(_IDENTIFIER.match(part) for part in entry.split("."))
            or entry.count(".") > 1
        ]
        if bad:
            raise ValueError(
                f"REDACTED_COLUMNS entries must be 'table.column' or 'column': {bad}"
            )
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """
    The process's settings, loaded on first use. ``get_settings.cache_clear()``
    reloads them (tests).
    """
    return Settings()
