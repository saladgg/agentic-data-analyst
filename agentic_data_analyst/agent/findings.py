"""
Findings from metrics (agent backlog VAL-1; decision D-5).

Code decides what the numbers show: the largest decline, the largest
share, a total. A model later only phrases it. Each completed ``compute``
step yields a bounded number of findings, and each finding lists its
metrics, headline first.

A step whose metrics another step ranked doesn't repeat them: the ranking
is the finding, with the ranked segment's other metrics behind it.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from agentic_data_analyst.agent.models import Finding, FindingKind, Metric

MAX_FINDINGS_PER_STEP = 20
MAX_METRICS_PER_FINDING = 20
CHANGES = ("pct_change", "abs_change")


@dataclass(frozen=True)
class _Draft:
    kind: FindingKind
    topic: str
    metrics: tuple[Metric, ...]


def assemble(metrics: Sequence[Metric], *, now: datetime) -> list[Finding]:
    """
    The run's findings in step order, with what couldn't be computed last.
    ``metrics`` is every metric the run has.
    """
    by_step: dict[str, list[Metric]] = {}
    for metric in metrics:
        by_step.setdefault(metric.step_id, []).append(metric)
    ranked = {
        step[0].params.get("input") for step in by_step.values() if step[0].op == "rank"
    }
    drafts: list[_Draft] = []
    limitations: list[_Draft] = []
    for step_id, step in by_step.items():
        found: list[_Draft] = []
        if step[0].op == "rank":
            source = by_step.get(str(step[0].params.get("input")), [])
            found = [_ranking(m, source) for m in step if m.value is not None]
        elif step_id not in ranked:
            found = _unranked(step)
        drafts += found[:MAX_FINDINGS_PER_STEP]
        undefined = tuple(m for m in step if m.value is None)
        if undefined:
            limitations.append(_Draft(FindingKind.LIMITATION, "undefined", undefined))
    drafts += limitations
    return [_finding(f"f{i}", draft, now) for i, draft in enumerate(drafts, 1)]


def _finding(finding_id: str, draft: _Draft, now: datetime) -> Finding:
    metrics = draft.metrics[:MAX_METRICS_PER_FINDING]
    headline = metrics[0]
    segments = {m.segment for m in metrics}
    return Finding(
        id=finding_id,
        run_id=headline.run_id,
        client_id=headline.client_id,
        kind=draft.kind,
        topic=draft.topic,
        measure=headline.measure,
        segment=headline.segment if len(segments) == 1 else None,
        metric_ids=tuple(m.id for m in metrics),
        evidence_ids=tuple(dict.fromkeys(e for m in metrics for e in m.evidence_ids)),
        caveats=tuple(dict.fromkeys(c for m in metrics for c in m.caveats)),
        created_at=now,
    )


def _change(metric: Metric, *, lowest: bool) -> tuple[FindingKind, str]:
    """What the lowest or highest of some changes is."""
    value = metric.value or Decimal(0)
    if lowest:
        if value < 0:
            return FindingKind.ANOMALY, "largest_decrease"
        return FindingKind.COMPARISON, "smallest_increase"
    if value > 0:
        return FindingKind.COMPARISON, "largest_increase"
    return FindingKind.COMPARISON, "smallest_decrease"


def _ranking(metric: Metric, source: Iterable[Metric]) -> _Draft:
    lowest = metric.params["order"] == "asc"
    if metric.name in CHANGES:
        kind, topic = _change(metric, lowest=lowest)
        if metric.params["rank"] > 1:
            kind = FindingKind.COMPARISON
    else:
        kind, topic = FindingKind.COMPARISON, "lowest" if lowest else "highest"
    return _Draft(kind, topic, (metric, *_behind(metric, source)))


def _behind(metric: Metric, source: Iterable[Metric]) -> list[Metric]:
    """The other metrics of the same segment and periods: from, to, change."""
    periods = {metric.period, metric.comparison_period}
    return [
        m
        for m in source
        if m.segment == metric.segment
        and m.name != metric.name
        and m.period in periods
        and m.comparison_period in (None, metric.comparison_period)
    ]


def _unranked(step: list[Metric]) -> list[_Draft]:
    defined = [m for m in step if m.value is not None]
    match step[0].op:
        case "period_change" | "series_change":
            return _extreme_changes(defined)
        case "share":
            top = max(defined, key=_value, default=None)
            return (
                [_Draft(FindingKind.COMPARISON, "largest_share", (top,))] if top else []
            )
        case "total":
            return [
                _Draft(FindingKind.OBSERVATION, "total", (m,))
                for m in defined
                if m.segment is None
            ]
        case _:
            groups: dict[str | None, list[Metric]] = {}
            for metric in defined:
                groups.setdefault(metric.segment, []).append(metric)
            return [
                _Draft(FindingKind.OBSERVATION, "summary", tuple(group))
                for group in groups.values()
                # Only a count of 0: nothing to summarise.
                if len(group) > 1
            ]


def _value(metric: Metric) -> Decimal:
    return metric.value or Decimal(0)


def _extreme_changes(defined: list[Metric]) -> list[_Draft]:
    """The lowest and the highest change; one finding when there is only one."""
    changes: list[Metric] = []
    for name in CHANGES:  # percentages, or differences when none is defined
        changes = changes or [m for m in defined if m.name == name]
    if not changes:
        return []
    low, high = min(changes, key=_value), max(changes, key=_value)
    if len(changes) == 1:
        topic = "increase" if _value(low) > 0 else "decrease"
        topic = topic if _value(low) else "no_change"
        return [_Draft(FindingKind.COMPARISON, topic, (low, *_behind(low, defined)))]
    return [
        _Draft(*_change(m, lowest=lowest), (m, *_behind(m, defined)))
        for m, lowest in ((low, True), (high, False))
    ]
