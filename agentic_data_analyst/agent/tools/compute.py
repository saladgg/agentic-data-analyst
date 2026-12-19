"""
``compute``: exact arithmetic over an earlier step's result (agent backlog
CALC-1, CALC-2; decision D-5).

A closed set of operations, all on ``Decimal``. A plan names the step to
compute on and the periods; it can't supply numbers or formulas.

Rounding: sums, differences, minimums, maximums and medians are exact.
Percentages are rounded half-even to 4 decimals and means to 6, once, when
the metric is made. A value that can't be computed (nothing to divide by,
no data for a period) is a typed ``undefined``, never ``inf``, ``NaN`` or
zero.

It refuses inputs that would make a number silently wrong: truncated
evidence (``truncated_input``) and results without the roles an operation
needs (``invalid_input``). A missing period is a gap: it is never
interpolated, and the metrics it affects say so.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentic_data_analyst.agent.models import (
    ASK_DATA,
    COMPUTE,
    Caveat,
    Denominator,
    Evidence,
    Metric,
    PlanStep,
    Undefined,
    Unit,
)
from agentic_data_analyst.agent.periods import PeriodAxis, listed, parse_period
from agentic_data_analyst.agent.tools.base import (
    StepResult,
    ToolContext,
    ToolError,
    ToolErrorCode,
)

Op = Literal[
    "total", "share", "period_change", "series_change", "rank", "summary_stats"
]
RankBy = Literal["value", "abs_change", "pct_change"]

PERCENT_STEP = Decimal("0.0001")
MEAN_STEP = Decimal("0.000001")
# Enough digits for exact sums of any double or ordinary numeric column.
PRECISION = 700
MAX_METRICS = 1000
DEFAULT_TOP = 5
NO_SEGMENT = "(none)"

# The roles each operation needs from an ask_data step.
NEEDS: dict[str, tuple[str, ...]] = {
    "total": ("measure",),
    "share": ("segment", "measure"),
    "period_change": ("period", "measure"),
    "series_change": ("period", "measure"),
    "rank": ("segment", "measure"),
    "summary_stats": ("measure",),
}
# The optional inputs each operation uses. The planner's parser drops the
# others, and the input model refuses them.
OPTIONS: dict[str, tuple[str, ...]] = {
    "total": ("from_period", "to_period"),
    "share": ("from_period", "to_period"),
    "period_change": ("from_period", "to_period"),
    "series_change": ("from_period", "to_period"),
    "rank": ("by", "order", "top"),
    "summary_stats": ("from_period", "to_period"),
}
# What "rank" can order another compute step's metrics by: the metric each
# (operation, by) pair means.
RANKABLE: dict[tuple[str, str], str] = {
    ("total", "value"): "total",
    ("share", "value"): "share",
    ("period_change", "abs_change"): "abs_change",
    ("period_change", "pct_change"): "pct_change",
    ("series_change", "abs_change"): "abs_change",
    ("series_change", "pct_change"): "pct_change",
}


class ComputeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: Op
    input: str = Field(
        min_length=1,
        max_length=16,
        description="The id of the step whose result to compute on.",
    )
    from_period: str | None = Field(
        default=None,
        max_length=32,
        description=(
            'First period, e.g. "2025-07". Required for period_change; '
            "elsewhere it limits the range. Not for rank."
        ),
    )
    to_period: str | None = Field(
        default=None, max_length=32, description='Last period, e.g. "2025-12".'
    )
    by: RankBy | None = Field(default=None, description="rank: what to order by.")
    order: Literal["asc", "desc"] | None = Field(
        default=None,
        description="rank: asc puts the lowest (the largest decline) first.",
    )
    top: int | None = Field(
        default=None, ge=1, le=20, description="rank: how many to keep (default 5)."
    )

    @model_validator(mode="after")
    def _options_fit_the_operation(self) -> "ComputeInput":
        for name in ("from_period", "to_period", "by", "order", "top"):
            if getattr(self, name) is not None and name not in OPTIONS[self.op]:
                raise ValueError(f"{name} doesn't apply to {self.op}")
        if self.op == "rank" and (self.by is None or self.order is None):
            raise ValueError("rank needs by and order")
        if self.op == "period_change" and not (self.from_period and self.to_period):
            raise ValueError("period_change needs from_period and to_period")
        days = []
        for value in (self.from_period, self.to_period):
            if value is not None:
                try:
                    days.append(parse_period(value)[0])
                except ValueError:
                    raise ValueError(f"{value!r} isn't a period like 2025-07") from None
        if len(days) == 2 and days[0] > days[1]:
            raise ValueError("from_period must not be after to_period")
        return self


class CaveatOut(BaseModel):
    code: str
    message: str


class ComputeOutput(BaseModel):
    op: str
    input: str
    metric_ids: list[str]
    undefined: int
    caveats: list[CaveatOut]


def input_problem(args: ComputeInput, source: PlanStep) -> str | None:
    """
    Whether the operation accepts the source step's output, judged from the
    plan alone (the type check between steps, design doc §6.3).
    """
    if source.tool == COMPUTE:
        if args.op != "rank":
            return f"{args.op} needs an {ASK_DATA} step, and {source.id} is {COMPUTE}"
        if (source.input.get("op", ""), args.by or "") not in RANKABLE:
            return f"{source.input.get('op')} metrics can't be ranked by {args.by}"
        return None
    if source.tool != ASK_DATA:
        return f"{source.id} ({source.tool}) has no numbers to compute on"
    expects = source.input.get("expects") or {}
    missing = [role for role in NEEDS[args.op] if not expects.get(role)]
    if missing:
        return (
            f"{args.op} needs {source.id} to return a {' and a '.join(missing)}: "
            f"name them in its expects"
        )
    if args.op == "rank":
        return _rank_source_problem(args, source.id, bool(expects.get("period")))
    return None


def _rank_source_problem(
    args: ComputeInput, source_id: str, has_period: bool
) -> str | None:
    if has_period:
        return (
            f"{source_id} has several periods per segment: rank a total, share "
            "or period_change of it instead"
        )
    if args.by != "value":
        return f"{source_id} has no changes to rank: use by = value"
    return None


# ---------------------------------------------------------------------------
# The input result as numbers
# ---------------------------------------------------------------------------


def number(value: Any) -> Decimal | None:
    """A stored result value (number or decimal string); None if not finite."""
    if value is None:
        return None
    result = Decimal(str(value))
    return result if result.is_finite() else None


def segment_name(value: Any) -> str:
    return NO_SEGMENT if value is None else str(value)


def _invalid(message: str) -> ToolError:
    return ToolError(ToolErrorCode.INVALID_INPUT, message)


@dataclass
class Table:
    """
    One query result by segment and period. ``cells`` holds only values
    that exist; every segment in the result has an entry. Without a period
    role everything is at index 0.
    """

    evidence: Evidence
    measure: str
    axis: PeriodAxis | None = None
    low: int = 0
    high: int = 0
    cells: dict[str | None, dict[int, Decimal]] = field(default_factory=dict)
    caveats: list[Caveat] = field(default_factory=list)

    @property
    def span(self) -> str | None:
        return self.axis.span(self.low, self.high) if self.axis else None

    @property
    def is_empty(self) -> bool:
        return not any(self.cells.values())

    def values(self, segment: str | None) -> list[Decimal]:
        return list(self.cells[segment].values())

    def gaps(self, segment: str | None) -> list[Caveat]:
        """The range's periods this segment has no value for."""
        if self.axis is None:
            return []
        cells = self.cells[segment]
        missing = [i for i in range(self.low, self.high + 1) if i not in cells]
        caveat = gap_caveat(self.axis, segment, missing)
        return [caveat] if caveat else []

    def all_gaps(self) -> list[Caveat]:
        return [caveat for segment in self.cells for caveat in self.gaps(segment)]


def gap_caveat(
    axis: PeriodAxis, segment: str | None, missing: list[int]
) -> Caveat | None:
    if not missing:
        return None
    who = "value" if segment is None else f"value for {segment}"
    periods = listed(axis.label(i) for i in missing)
    return Caveat("missing_periods", f"The data has no {who} in {periods}.")


def read_table(
    source: StepResult, from_period: str | None = None, to_period: str | None = None
) -> Table:
    """
    Raises:
        ToolError: truncated_input, or invalid_input when the rows can't be
            read as one value per segment and period.
    """
    evidence = cast(Evidence, source.evidence)
    if evidence.truncated:
        raise ToolError(
            ToolErrorCode.TRUNCATED_INPUT,
            f"{source.step_id}'s result was cut off after {evidence.row_count} rows, "
            "so anything computed from it would be wrong; aggregate in SQL so the "
            "whole answer fits.",
        )
    roles = evidence.roles
    table = Table(evidence, roles.get("measure", "value"))
    period, segment = roles.get("period"), roles.get("segment")
    rows = list(evidence.rows)
    if period is not None:
        kept = [row for row in rows if row[period] is not None]
        if len(kept) < len(rows):
            table.caveats.append(
                Caveat(
                    "rows_without_period",
                    f"{len(rows) - len(kept)} rows without a {period} were left out.",
                )
            )
        rows = kept
        try:
            table.axis = PeriodAxis.for_values(
                [row[period] for row in rows], source.period_hint
            )
        except ValueError as exc:
            raise _invalid(f"{source.step_id}'s {period} column: {exc}.") from exc
        _set_range(table, [row[period] for row in rows], from_period, to_period)
    elif from_period or to_period:
        # An empty result has no roles; there is nothing to filter.
        if rows:
            raise _invalid(f"{source.step_id} has no periods to choose from.")

    nulls = 0
    seen: set[tuple[str | None, int]] = set()
    for row in rows:
        key = segment_name(row[segment]) if segment is not None else None
        cells = table.cells.setdefault(key, {})
        index = table.axis.index(row[cast(str, period)]) if table.axis else 0
        if not table.low <= index <= table.high:
            continue
        if (key, index) in seen:
            raise _invalid(
                f"{source.step_id} has more than one row per segment and period; "
                "aggregate to one row each."
            )
        seen.add((key, index))
        value = number(row[table.measure])
        if value is None:
            nulls += 1
        else:
            cells[index] = value
    if nulls and table.axis is None:
        table.caveats.append(
            Caveat("missing_values", f"{nulls} rows have no {table.measure}.")
        )
    if not table.cells:
        table.cells[None] = {}
    return table


def _set_range(
    table: Table, periods: list[Any], from_period: str | None, to_period: str | None
) -> None:
    axis = cast(PeriodAxis, table.axis)
    try:
        low = axis.index(from_period) if from_period else None
        high = axis.index(to_period) if to_period else None
    except ValueError as exc:
        raise _invalid(f"The requested period: {exc}.") from exc
    # Never empty: the contract only gives the period role to a column that
    # has periods. A single bound outside the data makes a one-period range.
    indexes = [axis.index(p) for p in periods]
    first, last = min(indexes), max(indexes)
    table.low = low if low is not None else min(first, last if high is None else high)
    table.high = high if high is not None else max(last, table.low)
    if table.high - table.low >= MAX_METRICS:
        raise _invalid(
            f"The data spans more than {MAX_METRICS} {axis.grain.name.lower()}s; "
            "give from_period and to_period, or ask for a coarser period."
        )


# ---------------------------------------------------------------------------
# The operations
# ---------------------------------------------------------------------------


@dataclass
class _Job:
    """One compute step: its arguments and the metrics made so far."""

    args: ComputeInput
    source: StepResult
    run_id: str
    client_id: str
    step_id: str
    as_of: date
    now: datetime
    may_follow_up: bool
    metrics: list[Metric] = field(default_factory=list)

    def add(self, name: str, result: Decimal | Undefined, **fields: Any) -> None:
        if len(self.metrics) >= MAX_METRICS:
            raise _invalid(
                f"That would make more than {MAX_METRICS} metrics; ask for fewer "
                "segments or periods."
            )
        known = isinstance(result, Decimal)
        caveats = dict.fromkeys(fields.pop("caveats", ()))
        self.metrics.append(
            Metric(
                id=f"{self.step_id}m{len(self.metrics) + 1}",
                run_id=self.run_id,
                client_id=self.client_id,
                step_id=self.step_id,
                op=self.args.op,
                name=name,
                value=cast(Decimal, result) if known else None,
                undefined=None if known else cast(Undefined, result),
                params=fields.pop("params", None)
                or self.args.model_dump(exclude={"op"}, exclude_none=True),
                created_at=self.now,
                caveats=tuple(caveats),
                **fields,
            )
        )

    def table(self) -> Table:
        table = read_table(self.source, self.args.from_period, self.args.to_period)
        first, last = self.args.from_period, self.args.to_period
        if (first or last) and table.is_empty:
            self.ask_for(f"{first or 'the start'} to {last or 'the end'}")
        return table

    def ask_for(self, periods: str) -> None:
        """Sends the run back, once, for periods the evidence lacks."""
        if self.may_follow_up:
            raise ToolError(
                ToolErrorCode.INSUFFICIENT_EVIDENCE,
                f"{self.source.step_id} has no data for {periods}. Ask for exactly "
                "that data, or plan without it if the data doesn't have it.",
            )


def percent(part: Decimal, whole: Decimal) -> Decimal | Undefined:
    if whole == 0:
        return Undefined.ZERO_DENOMINATOR
    if whole < 0:
        # A percentage of a negative number reads backwards.
        return Undefined.NEGATIVE_DENOMINATOR
    return (part * 100 / whole).quantize(PERCENT_STEP, ROUND_HALF_EVEN)


def _common(table: Table) -> dict[str, Any]:
    return {"measure": table.measure, "evidence_ids": (table.evidence.id,)}


def _total(job: _Job) -> None:
    table = job.table()

    def add(segment: str | None, values: list[Decimal], gaps: list[Caveat]) -> None:
        job.add(
            "total",
            sum(values, Decimal(0)) if values else Undefined.NO_VALUES,
            unit=Unit.MEASURE,
            segment=segment,
            period=table.span,
            caveats=[*table.caveats, *gaps],
            **_common(table),
        )

    for segment in table.cells:
        if segment is not None:
            add(segment, table.values(segment), table.gaps(segment))
    everything = [v for s in table.cells for v in table.values(s)]
    add(None, everything, table.all_gaps())


def _share(job: _Job) -> None:
    table = job.table()
    everything = [v for s in table.cells for v in table.values(s)]
    whole = sum(everything, Decimal(0))
    denominator = Denominator(
        f"{table.measure} of all {len(table.cells)} segments returned", whole
    )
    caveats = [*table.caveats, *table.all_gaps()]
    if any(v < 0 for v in everything):
        caveats.append(
            Caveat("negative_values", "Some values are negative, so shares mislead.")
        )
    for segment in table.cells:
        values = table.values(segment)
        job.add(
            "share",
            percent(sum(values, Decimal(0)), whole) if values else Undefined.NO_VALUES,
            unit=Unit.PERCENT,
            segment=segment,
            period=table.span,
            denominator=denominator,
            caveats=caveats,
            **_common(table),
        )


def _add_change(
    job: _Job,
    table: Table,
    segment: str | None,
    low: int,
    high: int,
    gaps: list[Caveat],
) -> None:
    """The absolute and percentage change from period ``low`` to ``high``."""
    axis = cast(PeriodAxis, table.axis)
    before, after = table.cells[segment].get(low), table.cells[segment].get(high)
    caveats = [*table.caveats, *gaps]
    for index in (low, high):
        if axis.is_partial(index, job.as_of):
            caveats.append(
                Caveat(
                    "partial_period",
                    f"{axis.label(index)} isn't complete as of {job.as_of}.",
                )
            )
    common = {
        "segment": segment,
        "period": axis.label(high),
        "comparison_period": axis.label(low),
        "caveats": caveats,
        **_common(table),
    }
    change: Decimal | Undefined = Undefined.MISSING_VALUE
    relative: Decimal | Undefined = Undefined.MISSING_VALUE
    denominator = None
    if before is not None and after is not None:
        change = after - before
        relative = percent(change, before)
        denominator = Denominator(f"{table.measure} in {axis.label(low)}", before)
    job.add("abs_change", change, unit=Unit.MEASURE, **common)
    job.add(
        "pct_change", relative, unit=Unit.PERCENT, denominator=denominator, **common
    )


def _period_change(job: _Job) -> None:
    table = job.table()
    if table.axis is None:  # an empty result, and no follow-up left
        for name, unit in (("abs_change", Unit.MEASURE), ("pct_change", Unit.PERCENT)):
            job.add(
                name,
                Undefined.NO_VALUES,
                unit=unit,
                period=job.args.to_period,
                comparison_period=job.args.from_period,
                **_common(table),
            )
        return
    axis, low, high = table.axis, table.low, table.high
    if low == high:
        raise _invalid(f"Both periods are {axis.label(low)}; compare two.")
    absent = [
        axis.label(i)
        for i in (low, high)
        if not any(i in cells for cells in table.cells.values())
    ]
    if absent:
        job.ask_for(" and ".join(absent))
    for segment, cells in table.cells.items():
        for index in (low, high):
            job.add(
                "value",
                cells.get(index, Undefined.MISSING_VALUE),
                unit=Unit.MEASURE,
                segment=segment,
                period=axis.label(index),
                caveats=table.caveats,
                **_common(table),
            )
        _add_change(job, table, segment, low, high, table.gaps(segment))


def _series_change(job: _Job) -> None:
    table = job.table()
    if table.axis is None or table.low == table.high:
        job.add(
            "abs_change",
            Undefined.NO_VALUES,
            unit=Unit.MEASURE,
            period=table.span,
            caveats=[Caveat("single_period", "There are no two periods to compare.")],
            **_common(table),
        )
        return
    for segment in table.cells:
        gaps = table.gaps(segment)
        for index in range(table.low + 1, table.high + 1):
            _add_change(job, table, segment, index - 1, index, gaps)


def _summary_stats(job: _Job) -> None:
    table = job.table()
    groups: list[tuple[str | None, list[Decimal], list[Caveat]]]
    if table.axis is not None:
        groups = [(s, table.values(s), table.gaps(s)) for s in table.cells]
    else:
        groups = [(None, [v for s in table.cells for v in table.values(s)], [])]
    for segment, values, gaps in groups:
        stats: dict[str, Decimal | Undefined] = {"count": Decimal(len(values))}
        for name, function in _STATS.items():
            stats[name] = function(sorted(values)) if values else Undefined.NO_VALUES
        for name, result in stats.items():
            job.add(
                name,
                result,
                unit=Unit.COUNT if name == "count" else Unit.MEASURE,
                segment=segment,
                period=table.span,
                caveats=[*table.caveats, *gaps],
                **_common(table),
            )


def _median(values: list[Decimal]) -> Decimal:
    middle = len(values) // 2
    if len(values) % 2:
        return values[middle]
    return (values[middle - 1] + values[middle]) / 2


_STATS: dict[str, Callable[[list[Decimal]], Decimal]] = {
    "min": lambda values: values[0],
    "max": lambda values: values[-1],
    "mean": lambda values: (sum(values, Decimal(0)) / len(values)).quantize(
        MEAN_STEP, ROUND_HALF_EVEN
    ),
    "median": _median,
}


@dataclass(frozen=True)
class _Candidate:
    value: Decimal | None
    segment: str | None
    fields: dict[str, Any]


def _rank(job: _Job) -> None:
    """
    Orders candidates by value. Equal values share a rank (1, 1, 3), and a
    tie at the cut-off keeps everyone in it.
    """
    args = job.args
    if job.source.tool == COMPUTE:
        name, candidates = _metric_candidates(job)
    else:
        name, candidates = "value", _row_candidates(job)
    ranked = sorted(
        (c for c in candidates if c.value is not None),
        key=lambda c: cast(Decimal, c.value),
        reverse=args.order == "desc",
    )
    unranked = [c for c in candidates if c.value is None]
    caveats = []
    if unranked:
        names = listed(dict.fromkeys(c.segment or "the total" for c in unranked))
        caveats.append(Caveat("not_ranked", f"Without a value to rank: {names}."))
    if not ranked:
        first = candidates[0]
        job.add(name, Undefined.NO_VALUES, **_with_caveats(first, caveats))
        return
    top = args.top or DEFAULT_TOP
    position = 0
    for count, candidate in enumerate(ranked, 1):
        if count == 1 or candidate.value != ranked[count - 2].value:
            position = count
        if position > top:
            break
        ties = sum(c.value == candidate.value for c in ranked)
        extra = (
            [Caveat("tie", f"{ties} are tied at rank {position}.")] if ties > 1 else []
        )
        job.add(
            name,
            cast(Decimal, candidate.value),
            params={
                **args.model_dump(exclude={"op"}, exclude_none=True),
                "rank": position,
                "ranked": len(ranked),
            },
            **_with_caveats(candidate, [*caveats, *extra]),
        )


def _with_caveats(candidate: _Candidate, more: Iterable[Caveat]) -> dict[str, Any]:
    own = candidate.fields["caveats"]
    return {
        **candidate.fields,
        "segment": candidate.segment,
        "caveats": [*own, *more],
    }


def _metric_candidates(job: _Job) -> tuple[str, list[_Candidate]]:
    metrics = job.source.metrics
    name = RANKABLE.get((metrics[0].op, cast(str, job.args.by)))
    if name is None:
        raise _invalid(
            f"{job.source.step_id}'s metrics can't be ranked by {job.args.by}."
        )
    chosen = [m for m in metrics if m.name == name]
    # The overall total isn't one of the segments being ranked.
    segments = [m for m in chosen if m.segment is not None]
    # An undefined series has no pct_change: rank what there is.
    return name, [
        _Candidate(
            m.value,
            m.segment,
            {
                "unit": m.unit,
                "measure": m.measure,
                "evidence_ids": m.evidence_ids,
                "period": m.period,
                "comparison_period": m.comparison_period,
                "denominator": m.denominator,
                "source_metric_id": m.id,
                "caveats": m.caveats,
            },
        )
        for m in segments or chosen or metrics
    ]


def _row_candidates(job: _Job) -> list[_Candidate]:
    table = read_table(job.source)
    if problem := _rank_source_problem(
        job.args, job.source.step_id, table.axis is not None
    ):
        raise _invalid(f"{problem}.")
    return [
        _Candidate(
            cells.get(0),
            segment,
            {"unit": Unit.MEASURE, "caveats": table.caveats, **_common(table)},
        )
        for segment, cells in table.cells.items()
    ]


_OPERATIONS: dict[str, Callable[[_Job], None]] = {
    "total": _total,
    "share": _share,
    "period_change": _period_change,
    "series_change": _series_change,
    "rank": _rank,
    "summary_stats": _summary_stats,
}


class Compute:
    name = COMPUTE
    description = (
        "Exact arithmetic on an earlier step's result; use it for every number "
        "the analysis needs beyond what a query returns. `op` is one of: total "
        "(sum per segment and overall), share (each segment's percentage of "
        "the total), period_change (absolute and percentage change per segment "
        "from from_period to to_period), series_change (the same between "
        "consecutive periods), rank (the top segments of an earlier total, "
        "share, period_change or series_change, or of a result with one row "
        "per segment) and summary_stats (count, min, max, mean, median). "
        "total and share add values up: only for measures that can be added "
        "(revenue, orders), not averages or rates."
    )
    input_model = ComputeInput
    output_model = ComputeOutput
    side_effects = "none"
    timeout_seconds = 30.0

    def run(self, args: BaseModel, ctx: ToolContext) -> ComputeOutput:
        params = cast(ComputeInput, args)
        ctx.checkpoint()
        ctx.check_time()
        source = ctx.load_step(params.input)
        if source.evidence is None and not source.metrics:
            raise _invalid(f"{params.input} has no numbers to compute on.")
        if source.metrics and params.op != "rank":
            raise _invalid(f"{params.op} needs a query result, not metrics.")
        if source.evidence is not None and source.evidence.rows:
            missing = [r for r in NEEDS[params.op] if r not in source.evidence.roles]
            if missing:
                raise _invalid(f"{params.input} has no {' or '.join(missing)} column.")
        job = _Job(
            args=params,
            source=source,
            run_id=ctx.run_id,
            client_id=ctx.client_id,
            step_id=ctx.step_id,
            as_of=ctx.as_of,
            now=ctx.clock(),
            may_follow_up=ctx.may_follow_up,
        )
        with localcontext(prec=PRECISION):
            _OPERATIONS[params.op](job)
        metrics = tuple(job.metrics)
        ctx.save_metrics(metrics)
        caveats = dict.fromkeys(c for m in metrics for c in m.caveats)
        return ComputeOutput(
            op=params.op,
            input=params.input,
            metric_ids=[m.id for m in metrics],
            undefined=sum(m.undefined is not None for m in metrics),
            caveats=[CaveatOut(**c.to_json()) for c in list(caveats)[:20]],
        )
