"""
``ask_data``: one natural-language question through the governed query
pipeline (agent backlog TOOL-3, TOOL-4, EVD-1; decision D-2).

It takes a question, never SQL (invariant I-1): the SQL guard, the
client's scope and row filters, the cost gate, the daily budget and the
audit log apply exactly as they do for ``/api/v1/query``. The result must
fit the step's expected roles (``contract.py``); if it doesn't, the
question is asked once more with the problem spelled out, then the step
fails with ``contract_mismatch`` and the planner can try another way.

A result that fits is stored as evidence, with the SQL that ran and where
it came from; the step's output points at it.
"""

import json
import uuid
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field

from agentic_data_analyst.agent.models import Column, Evidence
from agentic_data_analyst.agent.tools.base import (
    ToolContext,
    ToolError,
    ToolErrorCode,
    tool_error,
)
from agentic_data_analyst.agent.tools.contract import (
    Expects,
    check_contract,
    column_types,
)
from agentic_data_analyst.core.errors import RunStoppedError
from agentic_data_analyst.schemas.query import QueryResponse
from agentic_data_analyst.services.audit import audited
from agentic_data_analyst.services.pipeline import RunRecord

MAX_QUESTION_LENGTH = 500
CONTRACT_ATTEMPTS = 2


class AskDataInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(
        min_length=3,
        max_length=MAX_QUESTION_LENGTH,
        description="One question, answerable with one query, in plain language.",
    )
    expects: Expects = Field(
        default_factory=Expects,
        description="The column roles later steps rely on.",
    )


class ColumnOut(BaseModel):
    name: str
    type: str


class AskDataOutput(BaseModel):
    evidence_id: str
    question: str
    sql: str
    row_count: int
    truncated: bool
    columns: list[ColumnOut]
    roles: dict[str, str]
    assumptions: list[str]
    source: str
    executed_at: datetime
    contract_attempts: int


def json_value(value: Any) -> Any:
    """A result value as JSON: exact decimals as strings, dates as ISO."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date | datetime | time):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def rephrase(question: str, problem: str) -> str:
    """The question again, with why the last answer didn't fit."""
    return f"{question}\n\nThe previous answer didn't fit: {problem}."


class AskData:
    name = "ask_data"
    description = (
        "Answers one question about the data with one SQL query, written and "
        "checked by the query service. Ask for aggregated results (totals per "
        "month, per segment), not raw rows. Name the roles later steps need in "
        "`expects`: `period` (its granularity, e.g. month), `segment` (e.g. "
        "country) and `measure` (e.g. revenue); the result is checked for them."
    )
    input_model = AskDataInput
    output_model = AskDataOutput
    side_effects = "none"
    timeout_seconds = 120.0

    def run(self, args: BaseModel, ctx: ToolContext) -> AskDataOutput:
        params = cast(AskDataInput, args)
        question = params.question
        attempt = 0
        while True:
            attempt += 1
            ctx.checkpoint()
            ctx.check_time()
            response, record = self._query(question, ctx)
            check = check_contract(
                response.result, truncated=response.truncated, expects=params.expects
            )
            if check.problem is None:
                break
            if attempt == CONTRACT_ATTEMPTS:
                raise ToolError(
                    ToolErrorCode.CONTRACT_MISMATCH,
                    f"The answer didn't have the expected shape: {check.problem}.",
                )
            question = rephrase(params.question, check.problem)

        evidence = self._evidence(question, response, record, check.roles, ctx)
        ctx.save_evidence(evidence)
        return AskDataOutput(
            evidence_id=evidence.id,
            question=question,
            sql=evidence.sql,
            row_count=evidence.row_count,
            truncated=evidence.truncated,
            columns=[ColumnOut(name=c.name, type=c.type) for c in evidence.columns],
            roles=check.roles,
            assumptions=list(evidence.assumptions),
            source=evidence.source,
            executed_at=evidence.executed_at,
            contract_attempts=attempt,
        )

    @staticmethod
    def _query(question: str, ctx: ToolContext) -> tuple[QueryResponse, RunRecord]:
        record = RunRecord()
        try:
            with (
                ctx.sessions() as db,
                audited(
                    ctx.audit,
                    ctx.cfg,
                    client_id=ctx.client_id,
                    endpoint="agent",
                    question=question,
                    record=record,
                ),
            ):
                response = ctx.pipeline.run(
                    question,
                    db=db,
                    client_id=ctx.client_id,
                    explain=False,
                    record=record,
                )
        except RunStoppedError:
            raise
        except Exception as exc:
            error = tool_error(exc)
            if error is None:
                raise
            raise error from exc
        return response, record

    @staticmethod
    def _evidence(
        question: str,
        response: QueryResponse,
        record: RunRecord,
        roles: dict[str, str],
        ctx: ToolContext,
    ) -> Evidence:
        types = column_types(response.result)
        rows = tuple(
            {name: json_value(value) for name, value in row.items()}
            for row in response.result
        )
        size = len(json.dumps(rows, separators=(",", ":"))) + len(response.sql)
        now = ctx.clock()
        return Evidence(
            id=str(uuid.uuid4()),
            run_id=ctx.run_id,
            client_id=ctx.client_id,
            step_id=ctx.step_id,
            question=question,
            sql=response.sql,
            assumptions=tuple(response.assumptions),
            columns=tuple(Column(name, kind) for name, kind in types.items()),
            rows=rows,
            row_count=response.row_count,
            truncated=response.truncated,
            source=record.source,
            executed_at=record.executed_at or datetime.now(UTC),
            scope_fingerprint=record.scope_fingerprint or "",
            context_fingerprint=record.context_fingerprint or "",
            sql_model=record.sql_model,
            size_bytes=size,
            created_at=now,
            roles=roles,
        )
