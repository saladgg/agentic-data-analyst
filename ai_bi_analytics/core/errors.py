"""
Typed application errors (audit SEC-4).

Each error carries the HTTP status and a message that is safe to show a
client. Internal details (database hosts, SQL errors, provider responses)
go to the server log with the request id and never into the response
body.
"""

from fastapi import status


class AppError(Exception):
    """Base class: an expected failure with a client-safe message."""

    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    code: str = "internal_error"
    default_message: str = "Internal server error."

    def __init__(
        self, message: str | None = None, *, headers: dict[str, str] | None = None
    ) -> None:
        self.public_message = message or self.default_message
        # Extra response headers, e.g. Retry-After.
        self.headers = headers or {}
        super().__init__(self.public_message)


class UnsafeSQLError(AppError, ValueError):
    """Generated SQL was rejected by the guard or the database's policy."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "unsafe_sql"
    default_message = "The generated query was rejected."


class QueryExecutionError(AppError):
    """The generated SQL was valid and safe but failed when executed."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "query_failed"
    default_message = (
        "The generated query could not be executed. Try rephrasing the question."
    )


class QueryTooExpensiveError(AppError):
    """The planner's estimate is over the configured cost or row cap."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "query_too_expensive"
    default_message = (
        "The query is estimated to be too expensive to run. Try a narrower question."
    )


class QueryTimeoutError(AppError):
    status_code = status.HTTP_504_GATEWAY_TIMEOUT
    code = "query_timeout"
    default_message = "The query took too long and was cancelled."


class LLMUnavailableError(AppError):
    status_code = status.HTTP_502_BAD_GATEWAY
    code = "llm_unavailable"
    default_message = "The language model is unavailable. Try again shortly."

    def __init__(self, message: str | None = None, *, retryable: bool = False) -> None:
        """``retryable``: the cause may pass by itself (an outage, a rate limit)."""
        super().__init__(message)
        self.retryable = retryable


class DependencyUnavailableError(AppError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "dependency_unavailable"
    default_message = "A backing service is unavailable. Try again shortly."


class BudgetExceededError(AppError):
    """A daily token budget is used up (audit FEAT-9)."""

    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    code = "budget_exceeded"
    default_message = "The daily LLM budget is used up. Try again tomorrow."


class InvalidCursorError(AppError):
    """A pagination cursor is malformed, tampered with, expired or stale."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "invalid_cursor"
    default_message = "The cursor is invalid or has expired. Ask the question again."


class RunNotFoundError(AppError):
    """No such run for this client (another client's run is not found either)."""

    status_code = status.HTTP_404_NOT_FOUND
    code = "run_not_found"
    default_message = "No such run."


class EvidenceNotFoundError(AppError):
    """No such evidence in this run."""

    status_code = status.HTTP_404_NOT_FOUND
    code = "evidence_not_found"
    default_message = "No such evidence in this run."


class ReportNotFoundError(AppError):
    """The run has no such report: unfinished, failed, or not generated."""

    status_code = status.HTTP_404_NOT_FOUND
    code = "report_not_found"
    default_message = (
        "This run has no such report. Reports exist once a run has completed; "
        "POST generates another profile."
    )


class RunNotCancellableError(AppError):
    status_code = status.HTTP_409_CONFLICT
    code = "run_not_cancellable"
    default_message = "The run has already finished."


class RunNotFinishedError(AppError):
    status_code = status.HTTP_409_CONFLICT
    code = "run_not_finished"
    default_message = "The run hasn't finished. Cancel it first."


class RunNotWaitingError(AppError):
    """An answer or a decision that the run isn't, or is no longer, waiting for."""

    status_code = status.HTTP_409_CONFLICT
    code = "run_not_waiting"
    default_message = (
        "The run isn't waiting for this. It may have been answered already, "
        "cancelled, or left waiting too long."
    )


class ApprovalNotFoundError(AppError):
    """No such approval in this run."""

    status_code = status.HTTP_404_NOT_FOUND
    code = "approval_not_found"
    default_message = "No such approval in this run."


class InvalidAnswersError(AppError):
    """The answers don't match the questions the run asked."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "invalid_answers"
    default_message = "Answer each question once, in the order asked."


class TooManyActiveRunsError(AppError):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    code = "too_many_active_runs"
    default_message = (
        "Too many analyses are unfinished for this client. Wait for one to "
        "finish, or answer or cancel one that is waiting."
    )


class IdempotencyConflictError(AppError):
    """An Idempotency-Key was reused with a different request body."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "idempotency_conflict"
    default_message = "This Idempotency-Key was used for a different request."


class RunStoppedError(AppError):
    """
    Raised inside a run to stop it before its next LLM call or step: the
    run was cancelled, or used up its budget or time. The runner turns it
    into the run's terminal state; clients see that state, not this error.
    """

    status_code = status.HTTP_409_CONFLICT
    code = "run_stopped"
    default_message = "The run was stopped."

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
