"""
Request and response schemas for natural-language querying.
"""

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from agentic_data_analyst.core.config import get_settings

MIN_QUESTION_LENGTH = 3

# C0 controls (except tab/newline/CR) and DEL: never meaningful in a
# question, and a common way to smuggle content past log or prompt review.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_user_text(
    value: str, field: str, max_length: int, *, min_length: int = MIN_QUESTION_LENGTH
) -> str:
    """
    Removes control characters and checks the length of text that goes
    into an LLM prompt (audit SEC-6). Shared by questions, objectives and
    answers.
    """
    value = _CONTROL_CHARS.sub("", value).strip()
    if len(value) < min_length:
        raise ValueError(f"{field} must be at least {min_length} characters")
    if len(value) > max_length:
        raise ValueError(f"{field} must be at most {max_length} characters")
    return value


class QueryRequest(BaseModel):
    """
    Input payload containing the user's natural-language question.

    The question is bounded (audit SEC-6): it goes into an LLM prompt, so
    an unbounded one is a cost-amplification vector.
    """

    question: str = Field(
        description=(
            "Natural-language business question. Control characters are "
            "removed; length is limited by MAX_QUESTION_LENGTH."
        ),
        examples=["What are the top 3 products by revenue?"],
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Page size (at most MAX_RESULT_ROWS, the default). When more rows "
            "exist the response has a next_cursor; POST it to /api/query/next."
        ),
    )
    explain: bool = Field(
        default=True,
        description=(
            "Ask the LLM to explain the result. false skips that second LLM "
            "call (faster, cheaper) and returns explanation: null."
        ),
    )

    @field_validator("question")
    @classmethod
    def clean_question(cls, value: str) -> str:
        return clean_user_text(value, "question", get_settings().max_question_length)

    @field_validator("limit")
    @classmethod
    def limit_within_cap(cls, value: int | None) -> int | None:
        cap = get_settings().max_result_rows
        if value is not None and value > cap:
            raise ValueError(f"limit must be at most {cap} (MAX_RESULT_ROWS)")
        return value


MAX_CURSOR_LENGTH = 16_384


class PageRequest(BaseModel):
    """The next page of an earlier answer."""

    cursor: str = Field(
        min_length=1,
        max_length=MAX_CURSOR_LENGTH,
        description="next_cursor from a previous response.",
    )


class QueryResponse(BaseModel):
    """
    Structured response returned to the client.

    Attributes:
        sql (str): The executed SQL (the guard's canonical form).
        result (list[dict]): Query result rows, at most MAX_RESULT_ROWS.
        row_count (int): Number of rows in ``result``.
        truncated (bool): More rows exist than were returned (see
            next_cursor).
        explanation (str | None): AI-generated explanation; null when the
            request set ``explain: false``.
        assumptions (list[str]): How the model interpreted ambiguous parts
            of the question; empty when nothing was ambiguous.
        next_cursor (str | None): Fetches the next page (POST it to
            /api/query/next); null on the last page. Valid for
            CURSOR_TTL_SECONDS, for the client it was issued to.
        source (str | None): Where the rows came from: ``llm`` (generated
            and run now), ``cache`` (an earlier identical answer) or
            ``page`` (a cursor).
        executed_at (datetime | None): When the query that produced the
            rows ran; for a cached answer, when it originally ran.
    """

    sql: str
    result: list[dict]
    row_count: int
    truncated: bool
    explanation: str | None
    assumptions: list[str] = Field(default_factory=list)
    next_cursor: str | None = None
    source: Literal["llm", "cache", "page"] | None = None
    executed_at: datetime | None = None
