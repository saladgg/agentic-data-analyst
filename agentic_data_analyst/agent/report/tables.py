"""
Tables straight from evidence and metrics (agent backlog RPT-2). Row
order never depends on the order the database happened to return: segments
are sorted by name and periods by time, except in a result shown as it is.
"""

from collections.abc import Sequence
from decimal import Decimal

from agentic_data_analyst.agent.models import Evidence, Metric
from agentic_data_analyst.agent.periods import PeriodAxis
from agentic_data_analyst.agent.report.facts import ReportFacts
from agentic_data_analyst.agent.report.format import (
    MISSING,
    capitalised,
    cell,
    label,
    measure_name,
    metric_text,
    number,
    period_name,
)
from agentic_data_analyst.agent.report.models import Cell, TableBlock, TableColumn
from agentic_data_analyst.agent.report.phrases import METRICS
from agentic_data_analyst.agent.tools import StepResult, ToolError
from agentic_data_analyst.agent.tools.compute import Table, read_table, segment_name

MAX_PIVOT_SEGMENTS = 8
MAX_PIVOT_PERIODS = 60

OPERATIONS = {
    "total": "Total {measure}",
    "share": "Share of {measure}",
    "period_change": "Change in {measure}",
    "series_change": "Change in {measure} from one period to the next",
    "summary_stats": "Summary of {measure}",
}


def series(result: StepResult) -> Table | None:
    """The result by segment and period, if that is what it is."""
    evidence = result.evidence
    if evidence is None or not {"period", "measure"} <= evidence.roles.keys():
        return None
    try:
        table = read_table(result)
    except ToolError:  # truncated, or several rows per segment and period
        return None
    return table if table.axis is not None and not table.is_empty else None


def ordered(table: Table) -> list[str | None]:
    return sorted(table.cells, key=lambda s: s or "")


def evidence_table(result: StepResult, facts: ReportFacts, limit: int) -> TableBlock:
    """A step's result: periods down and segments across, or as it came."""
    evidence = result.evidence
    assert evidence is not None  # noqa: S101 - callers pass ask_data results
    table = series(result)
    if table is not None and table.axis is not None:
        fits = (
            len(table.cells) <= MAX_PIVOT_SEGMENTS
            and table.high - table.low < MAX_PIVOT_PERIODS
        )
        if fits:
            return _pivot(table, table.axis, facts, limit)
    return _as_is(evidence, facts, limit)


def _pivot(
    table: Table, axis: PeriodAxis, facts: ReportFacts, limit: int
) -> TableBlock:
    roles = table.evidence.roles
    measure = capitalised(measure_name(table.measure))
    segments = ordered(table)
    by = [measure_name(roles[r]) for r in ("segment", "period") if r in roles]
    rows = [
        (
            Cell(text=period_name(axis.label(i))),
            *(_amount(table.cells[s].get(i)) for s in segments),
        )
        for i in range(table.low, table.high + 1)
    ]
    return TableBlock(
        title=f"{measure} by {' and '.join(by)}",
        columns=(
            TableColumn(name=capitalised(by[-1])),
            *(
                TableColumn(name=label(s) if s is not None else measure, numeric=True)
                for s in segments
            ),
        ),
        rows=tuple(rows[:limit]),
        evidence=(facts.reference(table.evidence.id),),
        note=_cut(len(rows), limit),
    )


def _amount(amount: Decimal | None) -> Cell:
    return Cell(text=MISSING if amount is None else number(amount))


def _as_is(evidence: Evidence, facts: ReportFacts, limit: int) -> TableBlock:
    period = evidence.roles.get("period")
    columns = evidence.columns
    rows = tuple(
        tuple(
            Cell(
                text=period_name(str(row[c.name]))
                if c.name == period and row[c.name] is not None
                else cell(row[c.name], column=c.name, numeric=c.type == "number")
            )
            for c in columns
        )
        for row in evidence.rows[:limit]
    )
    note = _cut(len(evidence.rows), limit)
    if evidence.truncated:
        note = "The query matched more rows than it may return; this is the first part."
    return TableBlock(
        title=label(evidence.question, 160),
        columns=tuple(
            TableColumn(
                name=capitalised(measure_name(c.name)), numeric=c.type == "number"
            )
            for c in columns
        ),
        rows=rows,
        evidence=(facts.reference(evidence.id),),
        note=note,
    )


def _cut(total: int, limit: int) -> str | None:
    if total <= limit:
        return None
    return f"The first {limit} of {total} rows; the rest is in the stored evidence."


def segment_heading(metrics: Sequence[Metric], facts: ReportFacts) -> str:
    evidence = {e.id: e for e in facts.evidence}[metrics[0].evidence_ids[0]]
    return capitalised(measure_name(evidence.roles.get("segment", "segment")))


def metrics_title(metrics: Sequence[Metric]) -> str:
    first = metrics[0]
    name = OPERATIONS[first.op].format(measure=measure_name(first.measure))
    if first.op == "period_change":
        change = next(m for m in metrics if m.comparison_period)
        start = period_name(str(change.comparison_period))
        return f"{name}, {start} to {period_name(str(change.period))}"
    periods = {m.period for m in metrics}
    if len(periods) == 1 and first.period:
        return f"{name}, {period_name(first.period)}"
    return name


def metrics_table(
    metrics: Sequence[Metric], facts: ReportFacts, limit: int
) -> TableBlock:
    """One compute step's metrics: a row per segment (and period)."""
    across = metrics[0].op == "period_change"
    periods = {m.period for m in metrics}
    per_period = not across and len(periods) > 1

    columns: dict[str, None] = {}
    rows: dict[tuple[str, str], dict[str, Cell]] = {}
    for metric in metrics:
        name = capitalised(METRICS[metric.name])
        if across and metric.name == "value" and metric.period:
            name = period_name(metric.period)
        columns[name] = None
        key = (
            "" if metric.segment is None else segment_name(metric.segment),
            (metric.period or "") if per_period else "",
        )
        rows.setdefault(key, {})[name] = Cell(
            text=metric_text(metric), metric_id=metric.id
        )
    # Segments by name, then the figures over all of them.
    keys = sorted(rows, key=lambda k: (k[0] == "", k))
    heads = [TableColumn(name=segment_heading(metrics, facts))]
    if per_period:
        heads.append(TableColumn(name="Period"))
    body = []
    for key in keys[:limit]:
        lead = [Cell(text=label(key[0]) or "All")]
        if per_period:
            lead.append(Cell(text=period_name(key[1])))
        body.append(
            (*lead, *(rows[key].get(name, Cell(text=MISSING)) for name in columns))
        )
    used = dict.fromkeys(e for m in metrics for e in m.evidence_ids)
    return TableBlock(
        title=metrics_title(metrics),
        columns=(*heads, *(TableColumn(name=name, numeric=True) for name in columns)),
        rows=tuple(body),
        evidence=tuple(facts.reference(e) for e in used),
        note=_cut(len(keys), limit),
    )
