"""
Bounded, deterministic summaries of evidence and metrics for the planner
(agent backlog EVD-3).

The model never sees a whole result: it sees the question, the columns
and their roles, the row count, whether the result was cut off, the first
and last few rows, and each numeric column's min, max and sum, computed
exactly. Everything is evidence, so it goes inside an ``untrusted_block``
(invariant I-8), capped at ``AGENT_SUMMARY_MAX_CHARS``.
"""

import json
from decimal import Decimal, InvalidOperation
from typing import Any

from agentic_data_analyst.agent.models import COMPUTE, Evidence, Metric, Step
from agentic_data_analyst.services.prompting import untrusted_block

DEFAULT_EDGE_ROWS = 3
_ELLIPSIS = "\n…(summary cut)"


def _number(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _stats(evidence: Evidence) -> list[str]:
    lines = []
    for column in evidence.columns:
        if column.type != "number":
            continue
        values = [
            n
            for row in evidence.rows
            if (n := _number(row.get(column.name))) is not None
        ]
        if values:
            lines.append(
                f"  {column.name}: min {min(values)}, max {max(values)}, "
                f"sum {sum(values, Decimal(0))}"
            )
    return lines


def _rows_text(rows: tuple[dict[str, Any], ...], edge: int) -> list[str]:
    if edge <= 0 or not rows:
        return []
    if len(rows) <= 2 * edge:
        shown = list(rows)
        gap = 0
    else:
        shown = [*rows[:edge], *rows[-edge:]]
        gap = len(rows) - 2 * edge
    lines = ["rows:"]
    for i, row in enumerate(shown):
        if gap and i == edge:
            lines.append(f"  … {gap} more rows …")
        lines.append("  " + json.dumps(row, separators=(",", ":"), default=str))
    return lines


def _text(evidence: Evidence, edge: int) -> str:
    columns = ", ".join(f"{c.name} ({c.type})" for c in evidence.columns)
    roles = ", ".join(f"{role}={col}" for role, col in evidence.roles.items())
    lines = [
        f"step {evidence.step_id}: {evidence.question}",
        f"columns: {columns or '(none)'}",
    ]
    if roles:
        lines.append(f"roles: {roles}")
    lines.append(
        f"row_count: {evidence.row_count}"
        + (" (truncated: more rows exist)" if evidence.truncated else "")
    )
    stats = _stats(evidence)
    if stats:
        lines += ["numeric columns:", *stats]
    lines += _rows_text(evidence.rows, edge)
    return "\n".join(lines)


def summarise(
    evidence: Evidence, *, max_chars: int, edge_rows: int = DEFAULT_EDGE_ROWS
) -> str:
    """One evidence row as a tagged block of at most ``max_chars`` of text."""
    for edge in range(edge_rows, -1, -1):
        text = _text(evidence, edge)
        if len(text) <= max_chars:
            break
    else:
        text = text[: max_chars - len(_ELLIPSIS)] + _ELLIPSIS
    return untrusted_block("evidence", text)


def summarise_failure(step: Step, *, max_chars: int) -> str:
    """A failed step, for a re-plan: what it asked and why it failed."""
    text = (
        f"step {step.step_id} ({step.tool}) failed: {step.error_code}: "
        f"{step.error_message}"
    )
    if question := step.input.get("question"):
        text += f"\nquestion: {question}"
    elif step.tool == COMPUTE:
        text += f"\ninput: {json.dumps(step.input, separators=(',', ':'))}"
    return untrusted_block("failed_step", text[:max_chars])


def summarise_metrics(
    step: Step, metrics: tuple[Metric, ...], *, max_chars: int
) -> str:
    """A completed compute step, for a re-plan: what it made, first few shown."""
    lines = [
        f"step {step.step_id} (compute): "
        + json.dumps(step.input, separators=(",", ":")),
        f"metrics: {len(metrics)}",
    ]
    for metric in metrics[: 2 * DEFAULT_EDGE_ROWS]:
        value = metric.undefined if metric.value is None else f"{metric.value:f}"
        where = ", ".join(p for p in (metric.segment, metric.period) if p)
        lines.append(f"  {metric.name} ({where or 'overall'}): {value}")
    return untrusted_block("evidence", "\n".join(lines)[:max_chars])
