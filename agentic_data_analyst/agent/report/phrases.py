"""
Findings in words, without a model (agent backlog RPT-4's template-only
report, and the statement every report shows under "Key findings").
"""

from collections.abc import Iterable, Sequence

from agentic_data_analyst.agent.models import Finding, Metric
from agentic_data_analyst.agent.report.format import (
    UNDEFINED,
    capitalised,
    label,
    measure_name,
    metric_text,
    period_name,
)
from agentic_data_analyst.agent.report.models import Span, Spans

MAX_UNDEFINED = 5

TOPICS = {
    "largest_decrease": "Largest decrease",
    "smallest_decrease": "Smallest decrease",
    "largest_increase": "Largest increase",
    "smallest_increase": "Smallest increase",
    "increase": "Increase",
    "decrease": "Decrease",
    "no_change": "No change",
    "highest": "Highest",
    "lowest": "Lowest",
    "largest_share": "Largest share",
    "total": "Total",
    "summary": "Summary",
    "undefined": "Could not be computed",
}

METRICS = {
    "total": "total",
    "share": "share",
    "value": "value",
    "abs_change": "change",
    "pct_change": "percentage change",
    "count": "number of values",
    "min": "lowest",
    "max": "highest",
    "mean": "mean",
    "median": "median",
}


def text(words: str) -> Span:
    return Span(text=words)


def data(value: str) -> Span:
    return Span(kind="data", text=value)


def value(metric: Metric, *, absolute: bool = False) -> Span:
    shown = metric_text(metric, absolute=absolute)
    return Span(kind="metric", text=shown, ref=metric.id)


def named(metric: Metric) -> str:
    """``percentage change in revenue``, ``total of revenue``."""
    joiner = "in" if metric.comparison_period else "of"
    return f"{METRICS[metric.name]} {joiner} {measure_name(metric.measure)}"


def plain(spans: Iterable[Span]) -> str:
    return "".join(s.text for s in spans)


def title(finding: Finding, metrics: Sequence[Metric]) -> Spans:
    name = text(TOPICS[finding.topic])
    rank = metrics[0].params.get("rank", 1)
    if rank == 1:
        return (name,)
    place = Span(kind="metric", text=str(rank), ref=metrics[0].id)
    return (name, text(" (rank "), place, text(")"))


def statement(finding: Finding, metrics: Sequence[Metric]) -> Spans:
    """One sentence; ``metrics`` are the finding's, headline first."""
    headline = metrics[0]
    if finding.topic == "undefined":
        return _undefined(metrics)
    if finding.topic == "summary":
        return _summary(metrics)
    if headline.comparison_period is not None:
        return _change(headline, metrics[1:])
    return _level(headline)


def _subject(metric: Metric) -> Spans:
    measure = data(capitalised(measure_name(metric.measure)))
    if metric.segment is None:
        return (measure,)
    return (measure, text(" for "), data(label(metric.segment)))


def _during(metric: Metric, word: str = "in") -> Spans:
    if metric.period is None:
        return ()
    return (text(f" {word} "), data(period_name(metric.period)))


def _change(headline: Metric, others: Sequence[Metric]) -> Spans:
    change = headline.value or 0
    spans: list[Span] = [*_subject(headline)]
    if change:
        spans += [
            text(" rose by " if change > 0 else " fell by "),
            value(headline, absolute=True),
        ]
    else:
        spans.append(text(" did not change"))
    levels = {m.period: m for m in others if m.name == "value"}
    for word, period in (
        (" from ", headline.comparison_period),
        (" to ", headline.period),
    ):
        spans += [text(word), data(period_name(str(period)))]
        if level := levels.get(period):
            spans += [text(" ("), value(level), text(")")]
    return (*spans, text("."))


def _level(metric: Metric) -> Spans:
    if metric.name == "share" and metric.denominator is not None:
        who = data(label(metric.segment)) if metric.segment else text("Everything")
        whole = data(measure_name(metric.denominator.label))
        spans = (who, text(" made up "), value(metric), text(" of "), whole)
        return (*spans, *_during(metric), text("."))
    verb = " totalled " if metric.name == "total" else " was "
    return (
        *_subject(metric),
        text(verb),
        value(metric),
        *_during(metric),
        text("."),
    )


def _summary(metrics: Sequence[Metric]) -> Spans:
    spans = [*_subject(metrics[0]), *_during(metrics[0], "over"), text(": ")]
    for i, metric in enumerate(metrics):
        spans += [text((", " if i else "") + METRICS[metric.name] + " "), value(metric)]
    return (*spans, text("."))


def _undefined(metrics: Sequence[Metric]) -> Spans:
    spans: list[Span] = []
    for metric in metrics[:MAX_UNDEFINED]:
        if spans:
            spans.append(text(" "))
        reason = UNDEFINED[metric.undefined] if metric.undefined else "unknown"
        if metric.name == "share":
            reason = reason.replace("starting value", "total")
        spans += [
            *_subject(metric),
            *_during(metric),
            text(f": no {METRICS[metric.name]}, because "),
            # Quoted from the metric: "zero" here is data, not our claim.
            data(reason),
            text("."),
        ]
    if len(metrics) > MAX_UNDEFINED:
        spans.append(text(" The same goes for others; see the tables."))
    return tuple(spans)
