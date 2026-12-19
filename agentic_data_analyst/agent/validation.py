"""
The validation pass (agent backlog VAL-2; invariants I-6, I-9).

Between the last step and completion, code checks every finding against
the evidence it cites, with no model involved:

- ``evidence``: each cited result belongs to the run and isn't truncated.
- ``recompute``: each metric, computed again from the stored rows by a
  second, independent implementation (exact fractions instead of
  ``Decimal``, one metric at a time), comes out the same, and each ranking
  has the same place. Metrics no finding cites are checked too: reports
  show them in tables.
- ``denominator``: every percentage names a non-zero denominator.
- ``coverage``: the objective's period is there for every segment.
- ``comparison_period``: compared periods lie inside the objective's.
- ``freshness``: no cached answer is older than
  ``AGENT_MAX_EVIDENCE_AGE_SECONDS``.
- ``contradiction``: no two findings say the same measure went both ways.

The first three are critical: a failure means a number is wrong, and the
run fails (``validation_failed``) instead of completing. The others add a
caveat to the findings they affect.
"""

import statistics
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import Any, cast

from agentic_data_analyst.agent.models import (
    Caveat,
    Evidence,
    Finding,
    Metric,
    PlanPeriod,
    Unit,
)
from agentic_data_analyst.agent.periods import PeriodAxis, listed
from agentic_data_analyst.agent.tools.base import StepResult
from agentic_data_analyst.agent.tools.compute import gap_caveat

# Half a unit in the last place of the rounded values (compute.py).
PERCENT_TOLERANCE = Fraction(1, 20_000)
MEAN_TOLERANCE = Fraction(1, 2_000_000)
# Past this many periods, coverage isn't listed period by period.
MAX_COVERAGE_PERIODS = 1000

CRITICAL = ("evidence", "recompute", "denominator")
CHECKS = (
    *CRITICAL,
    "coverage",
    "comparison_period",
    "freshness",
    "contradiction",
)


@dataclass(frozen=True)
class Check:
    name: str
    # ok, caveat or failed.
    outcome: str
    details: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "check": self.name,
            "outcome": self.outcome,
            "details": list(self.details[:10]),
        }


@dataclass(frozen=True)
class Validation:
    findings: tuple[Finding, ...]
    checks: tuple[Check, ...]

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if c.outcome == "failed"]


# ---------------------------------------------------------------------------
# The second implementation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Row:
    segment: str | None
    index: int
    value: Fraction


class Reference:
    """
    Recomputes single metrics from one stored result. Deliberately not
    compute.py's code: it shares only the period axis.
    """

    def __init__(self, source: StepResult) -> None:
        evidence = cast(Evidence, source.evidence)
        self.evidence = evidence
        roles = evidence.roles
        period = roles.get("period")
        rows = [r for r in evidence.rows if period is None or r[period] is not None]
        self.axis = (
            PeriodAxis.for_values([r[period] for r in rows], source.period_hint)
            if period is not None
            else None
        )
        segment = roles.get("segment")
        self.segments: list[str | None] = []
        self.rows: list[_Row] = []
        for row in rows:
            who = None
            if segment is not None:
                who = "(none)" if row[segment] is None else str(row[segment])
            if who not in self.segments:
                self.segments.append(who)
            try:
                value = Fraction(str(row[roles["measure"]]))
            except (KeyError, ValueError):  # no measure, null, or not finite
                continue
            index = self.axis.index(row[cast(str, period)]) if self.axis else 0
            self.rows.append(_Row(who, index, value))

    def _pick(self, segment: str | None, period: str | None) -> list[Fraction]:
        """Values of one segment (None: all) in one period or range."""
        low: int | None = None
        high: int | None = None
        if period is not None and self.axis is not None:
            first, _, last = period.partition("/")
            low = self.axis.index(first)
            high = self.axis.index(last or first)
        return [
            r.value
            for r in self.rows
            if (segment is None or r.segment == segment)
            and (low is None or high is None or low <= r.index <= high)
        ]

    def value(self, metric: Metric) -> Fraction | None:
        """The metric's exact value; None where it has none."""
        values = self._pick(metric.segment, metric.period)
        match metric.name:
            case "count":
                return Fraction(len(values))
            case "share":
                return _percentage(values, self._pick(None, metric.period))
            case "abs_change" | "pct_change":
                if metric.comparison_period is None:
                    return None
                before = self._pick(metric.segment, metric.comparison_period)
                if len(values) != 1 or len(before) != 1:
                    return None
                change = values[0] - before[0]
                if metric.name == "abs_change":
                    return change
                return _percentage([change], before)
            case _:
                return _AGGREGATES[metric.name](values) if values else None


def _percentage(part: list[Fraction], whole: list[Fraction]) -> Fraction | None:
    denominator = sum(whole)
    if not part or denominator <= 0:
        return None
    return Fraction(sum(part) * 100) / denominator


_AGGREGATES: dict[str, Callable[[list[Fraction]], Fraction]] = {
    "total": lambda values: Fraction(sum(values)),
    "value": lambda values: Fraction(sum(values)),
    "min": min,
    "max": max,
    "mean": statistics.mean,
    "median": statistics.median,
}


def _tolerance(metric: Metric) -> Fraction:
    if metric.unit is Unit.PERCENT:
        return PERCENT_TOLERANCE
    return MEAN_TOLERANCE if metric.name == "mean" else Fraction(0)


def _agrees(metric: Metric, expected: Fraction | None) -> bool:
    if metric.value is None or expected is None:
        return metric.value is None and expected is None
    return abs(Fraction(metric.value) - expected) <= _tolerance(metric)


# ---------------------------------------------------------------------------
# The pass
# ---------------------------------------------------------------------------


@dataclass
class _Pass:
    findings: list[Finding]
    metrics: Mapping[str, Metric]
    references: Mapping[str, Reference]
    problems: dict[str, list[str]] = field(
        default_factory=lambda: {name: [] for name in CHECKS}
    )
    # Findings with a critical problem.
    failed: set[str] = field(default_factory=set)

    def fail(self, check: str, finding: Finding, problem: str) -> None:
        self.problems[check].append(f"{finding.id}: {problem}")
        self.failed.add(finding.id)

    def caveat(self, check: str, position: int, caveat: Caveat) -> None:
        finding = self.findings[position]
        self.problems[check].append(f"{finding.id}: {caveat.message}")
        if caveat not in finding.caveats:
            self.findings[position] = replace(
                finding, caveats=(*finding.caveats, caveat)
            )

    def metrics_of(self, finding: Finding) -> list[Metric]:
        return [self.metrics[i] for i in finding.metric_ids]


def validate_findings(
    findings: Sequence[Finding],
    metrics: Sequence[Metric],
    sources: Iterable[StepResult],
    *,
    period: PlanPeriod | None,
    as_of: date,
    now: datetime,
    max_evidence_age: timedelta,
) -> Validation:
    """
    Args:
        metrics: Every metric of the run (rankings are checked against the
            ones they ranked).
        sources: The run's completed ask_data steps.
        period: What the plan says the objective covers.
    """
    references = {r.evidence.id: r for r in map(Reference, sources)}
    state = _Pass(list(findings), {m.id: m for m in metrics}, references)
    for finding in findings:
        if _check_evidence(state, finding):
            _check_numbers(state, finding)
    _check_uncited(state)
    for position, finding in enumerate(findings):
        if finding.id in state.failed:
            continue
        if period is not None:
            _check_coverage(state, position, period, as_of)
            _check_comparison(state, position, period)
        _check_freshness(state, position, now, max_evidence_age)
    _check_contradictions(state)
    checks = []
    for name in CHECKS:
        problems = tuple(state.problems[name])
        bad = "failed" if name in CRITICAL else "caveat"
        checks.append(Check(name, bad if problems else "ok", problems))
    return Validation(
        tuple(replace(f, validated=f.id not in state.failed) for f in state.findings),
        tuple(checks),
    )


def _check_evidence(state: _Pass, finding: Finding) -> bool:
    """Whether the finding's evidence can be relied on at all."""
    for evidence_id in finding.evidence_ids:
        reference = state.references.get(evidence_id)
        if reference is None:
            state.fail("evidence", finding, f"{evidence_id} isn't this run's")
        elif reference.evidence.truncated:
            state.fail("evidence", finding, f"{evidence_id} is truncated")
    return finding.id not in state.failed


def _check_numbers(state: _Pass, finding: Finding) -> None:
    for metric in state.metrics_of(finding):
        for check, problem in _number_problems(state, metric):
            state.fail(check, finding, problem)


def _check_uncited(state: _Pass) -> None:
    """The metrics no finding cites; their evidence may be unknown too."""
    cited = {i for f in state.findings for i in f.metric_ids}
    reported = {e for f in state.findings for e in f.evidence_ids}
    for metric in state.metrics.values():
        evidence_id = metric.evidence_ids[0]
        if metric.id in cited:
            continue
        if evidence_id in state.references:
            for check, problem in _number_problems(state, metric):
                state.problems[check].append(problem)
        elif evidence_id not in reported:
            reported.add(evidence_id)  # once is enough
            state.problems["evidence"].append(f"{evidence_id} isn't this run's")


def _number_problems(state: _Pass, metric: Metric) -> list[tuple[str, str]]:
    """(check, problem) for everything wrong with one metric."""
    problems = []
    expected = state.references[metric.evidence_ids[0]].value(metric)
    if not _agrees(metric, expected):
        problems.append(("recompute", f"{metric.id} doesn't match its evidence"))
    elif metric.op == "rank" and metric.value is not None:
        if not _rank_holds(state, metric, cast(Fraction, expected)):
            problems.append(("recompute", f"{metric.id} has the wrong rank"))
    if metric.unit is Unit.PERCENT and metric.value is not None:
        denominator = metric.denominator
        if denominator is None or not denominator.value or not denominator.label:
            problems.append(("denominator", f"{metric.id} has no denominator"))
    return problems


def _rank_holds(state: _Pass, metric: Metric, own: Fraction) -> bool:
    """Whether as many competitors beat the metric as its rank says."""
    sign = 1 if metric.params["order"] == "desc" else -1
    leads = [
        sign * (value - own)
        for value in _competitors(state, metric)
        if value is not None
    ]
    # Values that only differ past the last kept decimal may count as tied.
    best = 1 + sum(lead > 2 * _tolerance(metric) for lead in leads)
    worst = 1 + sum(lead > 0 for lead in leads)
    return best <= metric.params["rank"] <= worst


def _competitors(state: _Pass, metric: Metric) -> list[Fraction | None]:
    """Everything the ranking chose from, recomputed."""
    if metric.source_metric_id is None:
        reference = state.references[metric.evidence_ids[0]]
        return [
            reference.value(replace(metric, segment=segment))
            for segment in reference.segments
        ]
    return [
        state.references[m.evidence_ids[0]].value(m)
        for m in state.metrics.values()
        if m.step_id == metric.params["input"]
        and m.name == metric.name
        and (m.segment is None) == (metric.segment is None)
    ]


def _check_coverage(
    state: _Pass, position: int, period: PlanPeriod, as_of: date
) -> None:
    finding = state.findings[position]
    for evidence_id in finding.evidence_ids:
        reference = state.references[evidence_id]
        axis = reference.axis
        if axis is None:
            continue
        low = axis.index_of(period.start)
        high = axis.index_of(min(period.end, as_of))
        if high - low >= MAX_COVERAGE_PERIODS:
            continue
        for segment in reference.segments:
            # A share depends on every segment; other numbers on their own.
            shares = state.metrics[finding.metric_ids[0]].name == "share"
            if not shares and finding.segment not in (None, segment):
                continue
            present = {r.index for r in reference.rows if r.segment == segment}
            missing = [i for i in range(low, high + 1) if i not in present]
            caveat = gap_caveat(axis, segment, missing)
            if caveat is not None:
                state.caveat("coverage", position, caveat)


def _check_comparison(state: _Pass, position: int, period: PlanPeriod) -> None:
    finding = state.findings[position]
    outside: dict[str, None] = {}
    for metric in state.metrics_of(finding):
        axis = state.references[metric.evidence_ids[0]].axis
        if axis is None or metric.comparison_period is None:
            continue
        low, high = axis.index_of(period.start), axis.index_of(period.end)
        for label in (metric.comparison_period, metric.period):
            if not low <= axis.index(label) <= high:
                outside[cast(str, label)] = None
    if outside:
        state.caveat(
            "comparison_period",
            position,
            Caveat(
                "outside_period",
                f"Compares {listed(outside)}, outside the period asked about "
                f"({period.start} to {period.end}).",
            ),
        )


def _check_freshness(
    state: _Pass, position: int, now: datetime, max_age: timedelta
) -> None:
    for evidence_id in state.findings[position].evidence_ids:
        evidence = state.references[evidence_id].evidence
        if evidence.source == "cache" and now - evidence.executed_at > max_age:
            state.caveat(
                "freshness",
                position,
                Caveat(
                    "stale_evidence",
                    "Based on a cached answer from "
                    f"{evidence.executed_at:%Y-%m-%d %H:%M} UTC.",
                ),
            )


def _check_contradictions(state: _Pass) -> None:
    """Two findings with the same change in opposite directions."""
    directions: dict[tuple[Any, ...], dict[bool, list[int]]] = {}
    for position, finding in enumerate(state.findings):
        for metric in state.metrics_of(finding):
            if metric.comparison_period is None or not metric.value:
                continue
            key = (
                metric.measure.lower(),
                metric.segment,
                metric.comparison_period,
                metric.period,
            )
            seen = directions.setdefault(key, {True: [], False: []})
            seen[metric.value > 0].append(position)
    for (measure, segment, before, after), seen in directions.items():
        if not (seen[True] and seen[False]):
            continue
        who = f" for {segment}" if segment else ""
        caveat = Caveat(
            "validation_conflict",
            f"Results disagree on whether {measure}{who} rose or fell from "
            f"{before} to {after}.",
        )
        for position in dict.fromkeys([*seen[True], *seen[False]]):
            state.caveat("contradiction", position, caveat)
