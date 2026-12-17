"""
The one error shape every endpoint returns (audit SEC-4, FEAT-6), and its
OpenAPI declarations.
"""

from typing import Any

from pydantic import BaseModel, Field


class ErrorResponse(BaseModel):
    detail: str = Field(description="A client-safe message.")
    code: str = Field(
        description=(
            "Stable error code, e.g. unauthorized, rate_limited, "
            "budget_exceeded, invalid_request, unsafe_sql, query_failed, "
            "query_too_expensive, invalid_cursor, llm_unavailable, "
            "dependency_unavailable, query_timeout, request_too_large, "
            "run_not_found, run_not_cancellable, too_many_active_runs, "
            "idempotency_conflict, evidence_not_found, report_not_found, "
            "approval_not_found, run_not_waiting, invalid_answers."
        )
    )
    request_id: str = Field(description="Matches the X-Request-ID header and the logs.")


class ValidationErrorResponse(ErrorResponse):
    errors: list[dict[str, Any]] = Field(
        description="One entry per invalid field: loc, msg, type."
    )


def _error(description: str, model: type[BaseModel] = ErrorResponse) -> dict:
    return {"model": model, "description": description}


QUERY_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: _error("Missing or unknown API key (unauthorized)."),
    413: _error("Request body too large (request_too_large)."),
    422: _error(
        "Invalid request (invalid_request, with `errors`), or the query was "
        "rejected, failed, too expensive, or the cursor is invalid.",
        ValidationErrorResponse,
    ),
    429: _error(
        "Rate limit (rate_limited) or daily token budget (budget_exceeded) "
        "reached; see Retry-After."
    ),
    502: _error("The LLM provider failed (llm_unavailable)."),
    503: _error("Postgres or Redis is unavailable (dependency_unavailable)."),
    504: _error("The query timed out (query_timeout)."),
}


RUN_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: _error("Missing or unknown API key (unauthorized)."),
    404: _error(
        "No such run for this client (run_not_found), or no such evidence "
        "(evidence_not_found), report (report_not_found) or approval "
        "(approval_not_found) in it."
    ),
    409: _error(
        "The run has already finished (run_not_cancellable), hasn't yet "
        "(run_not_finished, when deleting), or isn't waiting for this answer "
        "or decision (run_not_waiting)."
    ),
    413: _error("Request body too large (request_too_large)."),
    422: _error(
        "Invalid request (invalid_request, with `errors`), an "
        "Idempotency-Key reused for a different request (idempotency_conflict), "
        "or answers that don't match the run's questions (invalid_answers).",
        ValidationErrorResponse,
    ),
    429: _error(
        "Rate limit (rate_limited), daily token budget (budget_exceeded) or "
        "too many unfinished runs (too_many_active_runs)."
    ),
    503: _error("Postgres or Redis is unavailable (dependency_unavailable)."),
}
