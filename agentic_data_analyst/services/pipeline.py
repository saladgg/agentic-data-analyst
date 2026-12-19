"""
The NL → SQL → result pipeline (audit ARCH-1).

``QueryPipeline`` owns the orchestration that used to live in the route
handler: scope, cache lookup, SQL generation, the guard, execution and
explanation. Its collaborators are passed in (``api/deps.py`` assembles
them per request), so tests swap any of them through
``app.dependency_overrides`` instead of patching import paths.

Self-correction (audit FEAT-2): when the guard rejects the generated SQL,
or the database fails it with an error in the query itself (unknown
column, type mismatch, ...), the model gets the query and the error back
and up to SELF_CORRECTION_ATTEMPTS more tries. Timeouts, outages and the
database's read-only refusals are never retried.
"""

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from opentelemetry import trace
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.errors import (
    InvalidCursorError,
    QueryExecutionError,
    QueryTooExpensiveError,
    UnsafeSQLError,
)
from agentic_data_analyst.db.errors import translate_db_error
from agentic_data_analyst.schemas.query import QueryResponse
from agentic_data_analyst.services.access_policy import AccessPolicy
from agentic_data_analyst.services.budget import SpendBudget
from agentic_data_analyst.services.cache import ResultCache
from agentic_data_analyst.services.cursors import Cursor, CursorSigner
from agentic_data_analyst.services.llm_client import GeneratedSQL, LLMClient, LLMUsage
from agentic_data_analyst.services.nl_to_sql import PreviousAttempt
from agentic_data_analyst.services.query_executor import QueryExecutor, QueryResult
from agentic_data_analyst.services.schema_loader import QueryScope, SchemaProvider
from agentic_data_analyst.services.semantic_context import SemanticContext
from agentic_data_analyst.services.sql_validator import SQLGuard, apply_row_filters

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)


def question_log_fields(question: str, log_questions: bool) -> dict[str, object]:
    """
    Questions are user text and may contain personal or commercial details.
    Unless LOG_QUESTIONS is on, logs get a stable fingerprint (to spot
    repeats) and the length, not the text (audit OPS-2).
    """
    if log_questions:
        return {"question": question}
    return {
        "question_sha256": hashlib.sha256(question.encode()).hexdigest()[:16],
        "question_length": len(question),
    }


# Longest database error message fed back to the model.
MAX_ERROR_FEEDBACK = 300


def db_error_feedback(exc: DBAPIError) -> str:
    """
    The database's own message about the query (e.g. ``column "x" does
    not exist``), for the model only. Clients still get the generic,
    client-safe message (audit SEC-4).
    """
    diag = getattr(exc.orig, "diag", None)
    message = getattr(diag, "message_primary", None) or str(exc.orig)
    return " ".join(message.split())[:MAX_ERROR_FEEDBACK]


@dataclass(frozen=True)
class Answer:
    generated: GeneratedSQL
    sql: str
    base_sql: str
    result: QueryResult
    attempts: int


@dataclass
class RunRecord:
    """
    What one request did, filled in as the pipeline runs, so it is complete
    even when the request fails: the audit log (FEAT-1) and the spend
    budget (FEAT-9) read it.
    """

    source: str = "llm"  # llm, cache or page
    sql: str | None = None
    attempts: int = 0
    usage: LLMUsage = field(default_factory=LLMUsage)
    row_count: int | None = None
    truncated: bool | None = None
    # Provenance, for evidence (agent backlog EVD-1, EVD-2): what the
    # answer was computed against, when, and by which model.
    scope_fingerprint: str | None = None
    context_fingerprint: str | None = None
    executed_at: datetime | None = None
    sql_model: str | None = None


class CachedAnswer(BaseModel):
    """
    A cache entry: the response, the uncapped SQL for pagination, and when
    and by which model the result was computed. An entry without
    ``executed_at`` (an older version's) fails validation and is a miss:
    a cached result must say how old it is.
    """

    response: QueryResponse
    base_sql: str
    executed_at: datetime
    sql_model: str | None = None


class QueryPipeline:
    def __init__(
        self,
        *,
        cfg: Settings,
        llm: LLMClient,
        schema: SchemaProvider,
        guard: SQLGuard,
        executor: QueryExecutor,
        cache: ResultCache,
        context: SemanticContext | None = None,
        budget: SpendBudget | None = None,
        cursors: CursorSigner | None = None,
        access: AccessPolicy | None = None,
    ) -> None:
        self._cfg = cfg
        self.context = context or SemanticContext()
        self.llm = llm
        self.schema = schema
        self.guard = guard
        self.executor = executor
        self.cache = cache
        self.budget = budget
        self.cursors = cursors
        self.access = access

    def scope(self, db: Session, client_id: str) -> QueryScope:
        """The client's query scope (audit FEAT-7): the global one, narrowed."""
        with tracer.start_as_current_span("query.scope"):
            scope = self.schema.get(db)
            if self.access is not None:
                scope = self.access.scope_for(client_id, scope)
        return scope

    def run(
        self,
        question: str,
        *,
        db: Session,
        client_id: str,
        explain: bool = True,
        limit: int | None = None,
        record: RunRecord | None = None,
    ) -> QueryResponse:
        """
        Answers a question. Typed errors (``AppError``) and database/Redis
        failures propagate; ``main.py`` maps them to client-safe responses
        (audit SEC-4).

        Each stage is a span (audit OPS-2); FastAPI's request span is the
        parent, and SQLAlchemy, Redis and LLM spans nest under the stages.

        Args:
            limit: Page size (default MAX_RESULT_ROWS). When more rows
                exist, the response carries a ``next_cursor``.
            record: Filled in with what the request did (for auditing).
        """
        record = record if record is not None else RunRecord()
        try:
            return self._run(question, db, client_id, explain, limit, record)
        finally:
            if self.budget is not None:
                self.budget.record(
                    client_id, record.usage.input_tokens + record.usage.output_tokens
                )

    def _run(
        self,
        question: str,
        db: Session,
        client_id: str,
        explain: bool,
        limit: int | None,
        record: RunRecord,
    ) -> QueryResponse:
        client = {"client_id": client_id}
        page_size = limit or self._cfg.max_result_rows
        scope = self.scope(db, client_id)
        record.scope_fingerprint = scope.fingerprint
        record.context_fingerprint = self.context.fingerprint

        with tracer.start_as_current_span("query.cache_lookup") as span:
            cache_key = self.cache.key(
                question, scope.fingerprint, self.context.fingerprint, str(page_size)
            )
            cached = self._cached_answer(cache_key)
            span.set_attribute("aibi.cache.hit", cached is not None)
        if cached is not None:
            metrics.queries.add(1, {**client, "source": "cache"})
            record.source = "cache"
            record.executed_at, record.sql_model = cached.executed_at, cached.sql_model
            response = self._complete_cached(
                cached, question, cache_key, explain, client_id, record
            )
            record.sql, record.row_count = response.sql, response.row_count
            record.truncated = response.truncated
            return response.model_copy(
                update={
                    "source": "cache",
                    "executed_at": cached.executed_at,
                    "next_cursor": self._next_cursor(
                        cached.base_sql,
                        response.truncated,
                        0,
                        page_size,
                        scope,
                        client_id,
                    ),
                }
            )

        if self.budget is not None:
            self.budget.check(client_id)
        answer = self._answer(question, scope, db, page_size, record)
        generated, sql, result = answer.generated, answer.sql, answer.result
        metrics.query_rows.record(len(result.rows))
        if result.truncated:
            metrics.query_truncations.add(1)

        explanation: str | None = None
        if explain:
            with tracer.start_as_current_span("query.explain"):
                explained = self.llm.explain(question, sql, result)
            explanation = explained.text
            record.usage += explained.usage

        logger.info(
            "Query executed",
            extra={
                **client,
                **question_log_fields(question, self._cfg.log_questions),
                "sql": sql,
                "tables_used": list(generated.tables_used),
                "row_count": len(result.rows),
                "truncated": result.truncated,
                "attempts": answer.attempts,
                "llm_input_tokens": record.usage.input_tokens,
                "llm_output_tokens": record.usage.output_tokens,
            },
        )
        metrics.queries.add(1, {**client, "source": "llm"})

        response = QueryResponse(
            sql=sql,
            result=result.rows,
            row_count=len(result.rows),
            truncated=result.truncated,
            explanation=explanation,
            assumptions=list(generated.assumptions),
            source="llm",
            executed_at=record.executed_at,
        )
        # Cached without a cursor: cursors are per client and expire.
        self.cache.set(
            cache_key,
            CachedAnswer(
                response=response.model_copy(update={"source": None}),
                base_sql=answer.base_sql,
                executed_at=record.executed_at,
                sql_model=record.sql_model,
            ).model_dump(mode="json"),
        )
        return response.model_copy(
            update={
                "next_cursor": self._next_cursor(
                    answer.base_sql,
                    result.truncated,
                    page_size,
                    page_size,
                    scope,
                    client_id,
                )
            }
        )

    def page(
        self,
        token: str,
        *,
        db: Session,
        client_id: str,
        record: RunRecord | None = None,
    ) -> QueryResponse:
        """
        The next page of an earlier answer (audit FEAT-4). No LLM call: the
        cursor carries the validated SQL, which is re-checked against the
        current scope and run with the next LIMIT/OFFSET.

        Raises:
            InvalidCursorError: bad, expired, foreign or stale cursor.
        """
        record = record if record is not None else RunRecord()
        record.source = "page"
        cursor = self._signer.parse(token, client_id)
        scope = self.scope(db, client_id)
        record.scope_fingerprint = scope.fingerprint
        if cursor.scope_fingerprint != scope.fingerprint:
            raise InvalidCursorError(
                "The data's schema changed since this cursor was issued. "
                "Ask the question again."
            )
        with tracer.start_as_current_span("query.validate"):
            sql = apply_row_filters(
                self.guard.page(
                    cursor.sql, scope, limit=cursor.limit, offset=cursor.offset
                ),
                scope.row_filters,
            )
        record.sql = sql
        with tracer.start_as_current_span("query.execute") as span:
            result = self.executor.run(db, sql, max_rows=cursor.limit)
            span.set_attribute("aibi.query.rows", len(result.rows))
        record.row_count, record.truncated = len(result.rows), result.truncated
        record.executed_at = datetime.now(UTC)
        metrics.queries.add(1, {"client_id": client_id, "source": "page"})
        return QueryResponse(
            sql=sql,
            result=result.rows,
            row_count=len(result.rows),
            truncated=result.truncated,
            explanation=None,
            source="page",
            executed_at=record.executed_at,
            next_cursor=self._next_cursor(
                cursor.sql,
                result.truncated,
                cursor.offset + cursor.limit,
                cursor.limit,
                scope,
                client_id,
            ),
        )

    @property
    def _signer(self) -> CursorSigner:
        if self.cursors is None:
            raise InvalidCursorError("Pagination is not enabled.")
        return self.cursors

    def _next_cursor(
        self,
        base_sql: str,
        truncated: bool,
        next_offset: int,
        limit: int,
        scope: QueryScope,
        client_id: str,
    ) -> str | None:
        """A cursor for the rows after ``next_offset``, if there are any."""
        if not truncated or self.cursors is None:
            return None
        return self.cursors.mint(
            Cursor(
                client_id=client_id,
                sql=base_sql,
                offset=next_offset,
                limit=limit,
                scope_fingerprint=scope.fingerprint,
            )
        )

    def _answer(
        self,
        question: str,
        scope: QueryScope,
        db: Session,
        page_size: int,
        record: RunRecord,
    ) -> Answer:
        """Generate, guard and run, retrying with feedback on a bad query."""
        max_attempts = 1 + self._cfg.self_correction_attempts
        previous: PreviousAttempt | None = None
        for attempt in range(1, max_attempts + 1):
            record.attempts = attempt
            with tracer.start_as_current_span("query.generate_sql") as span:
                span.set_attribute("aibi.attempt", attempt)
                generated = self.llm.generate_sql(
                    question,
                    scope.description,
                    context=self.context,
                    previous=previous,
                )
            record.usage += generated.usage
            try:
                with tracer.start_as_current_span("query.validate"):
                    # Execute the guard's canonical SQL, never the raw model
                    # output. The model saw exactly `scope`; the guard
                    # enforces the same scope.
                    checked = self.guard.check(generated.sql, scope, max_rows=page_size)
                    base_sql = self.guard.check(generated.sql, scope, max_rows=None)
                    # The client's row filters go on last, over the checked
                    # SQL; what runs (and is returned) is the filtered form.
                    sql = apply_row_filters(checked, scope.row_filters)
                record.sql = sql
                with tracer.start_as_current_span("query.execute") as span:
                    result = self.executor.run(db, sql, max_rows=page_size)
                    span.set_attribute("aibi.query.rows", len(result.rows))
                    span.set_attribute("aibi.query.truncated", result.truncated)
            except (UnsafeSQLError, QueryTooExpensiveError) as exc:
                error = exc.public_message
                failure: Exception = exc
            except DBAPIError as exc:
                if not isinstance(translate_db_error(exc), QueryExecutionError):
                    raise  # timeouts, outages, read-only refusals
                # No rollback needed: on Postgres the executor already
                # rolled back its READ ONLY transaction.
                error = db_error_feedback(exc)
                failure = exc
            else:
                if attempt > 1:
                    metrics.query_corrections.add(1, {"outcome": "fixed"})
                record.row_count, record.truncated = len(result.rows), result.truncated
                record.executed_at = datetime.now(UTC)
                record.sql_model = self._cfg.llm_sql_model
                return Answer(generated, sql, base_sql, result, attempt)

            logger.info(
                "Generated SQL failed (attempt %d of %d)",
                attempt,
                max_attempts,
                extra={"sql": generated.sql, "error": error},
            )
            if attempt == max_attempts:
                if attempt > 1:
                    metrics.query_corrections.add(1, {"outcome": "failed"})
                raise failure
            previous = PreviousAttempt(sql=generated.sql, error=error)
        raise AssertionError("unreachable")  # pragma: no cover

    def _cached_answer(self, key: str) -> CachedAnswer | None:
        data = self.cache.get(key)
        if data is None:
            return None
        try:
            return CachedAnswer.model_validate(data)
        except ValidationError:
            # e.g. written by an older version with a different shape.
            logger.warning("Ignoring cache entry with an unexpected shape")
            return None

    def _complete_cached(
        self,
        cached: CachedAnswer,
        question: str,
        key: str,
        explain: bool,
        client_id: str,
        record: RunRecord,
    ) -> QueryResponse:
        """
        A cached answer may have been stored without an explanation (an
        ``explain: false`` request). Explaining it now costs one LLM call
        instead of two, and the cache entry is upgraded for next time.
        """
        response = cached.response
        if not explain:
            return response.model_copy(update={"explanation": None})
        if response.explanation is not None:
            return response
        if self.budget is not None:
            self.budget.check(client_id)
        result = QueryResult(rows=response.result, truncated=response.truncated)
        with tracer.start_as_current_span("query.explain"):
            explained = self.llm.explain(question, response.sql, result)
        record.usage += explained.usage
        completed = response.model_copy(update={"explanation": explained.text})
        self.cache.set(
            key,
            cached.model_copy(update={"response": completed}).model_dump(mode="json"),
        )
        return completed
