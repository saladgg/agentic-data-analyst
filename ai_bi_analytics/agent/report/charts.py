"""
Vega-Lite charts from fixed templates (agent backlog RPT-2). Code picks
the form from the shape of the data: a line for a measure over time, bars
for a ranking, a share or a change per segment. No model writes or edits
a spec.

Values only ever go into ``data.values`` and plain-text titles. Field
names are fixed, so a column or segment name can't reach a Vega
expression. Each tooltip shows the same formatted text as the tables.
Every chart sits next to a table with its numbers.

The colours are a categorical palette checked for colour-blind separation
in this order, on white. Past eight series no more colours are made up:
the chart keeps the segments the findings name.
"""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from ai_bi_analytics.agent.models import Metric, Unit
from ai_bi_analytics.agent.report.facts import ReportFacts
from ai_bi_analytics.agent.report.format import (
    capitalised,
    label,
    measure_name,
    metric_text,
    number,
    period_name,
)
from ai_bi_analytics.agent.report.models import ChartBlock
from ai_bi_analytics.agent.report.phrases import named
from ai_bi_analytics.agent.report.tables import (
    metrics_title,
    ordered,
    segment_heading,
    series,
)
from ai_bi_analytics.agent.tools import StepResult

SCHEMA = "https://vega.github.io/schema/vega-lite/v6.json"
PALETTE = (
    "#257de0",
    "#f47230",
    "#00b894",
    "#f2a600",
    "#ee7fac",
    "#008a17",
    "#6a4ce2",
    "#ec4647",
)
INK, MUTED, GRID = "#191919", "#666666", "#e6e6e6"
MAX_SERIES = len(PALETTE)
MAX_POINTS = 400
MAX_BARS = 20

CONFIG: dict[str, Any] = {
    "background": "#ffffff",
    "font": "system-ui, sans-serif",
    "view": {"stroke": None},
    "title": {"anchor": "start", "color": INK, "fontSize": 14, "offset": 12},
    "axis": {
        "gridColor": GRID,
        "domainColor": GRID,
        "tickColor": GRID,
        "labelColor": MUTED,
        "titleColor": MUTED,
        "titleFontWeight": "normal",
        "labelLimit": 180,
    },
    "legend": {"labelColor": INK, "titleColor": MUTED, "titleFontWeight": "normal"},
}


def _spec(title: str, description: str, values: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "$schema": SCHEMA,
        "title": title,
        "description": description,
        "width": "container",
        "autosize": {"type": "fit-x", "contains": "padding"},
        "data": {"values": values},
        "config": CONFIG,
    }


def line_chart(result: StepResult, facts: ReportFacts) -> ChartBlock | None:
    """A measure over time, one line per segment; gaps stay gaps."""
    table = series(result)
    if table is None or table.axis is None or table.high == table.low:
        return None
    roles = table.evidence.roles
    segments, partial = _shown(ordered(table), facts)
    periods = range(table.low, table.high + 1)
    if not segments or len(segments) * len(periods) > MAX_POINTS:
        return None

    measure = measure_name(table.measure)
    segment_title = capitalised(measure_name(roles.get("segment", "segment")))
    names = [label(s) if s is not None else capitalised(measure) for s in segments]
    labels = [period_name(table.axis.label(i)) for i in periods]
    title = f"{capitalised(measure)} by {measure_name(roles['period'])}"
    if partial:
        title += f" ({segment_title.lower()} names in the findings only)"
    description = (
        f"Line chart of {measure} from {labels[0]} to {labels[-1]}"
        + (f" for {', '.join(names)}" if len(names) > 1 or segments[0] else "")
        + ". The table gives the values."
    )
    values = [
        {
            "period": period_name(table.axis.label(i)),
            "segment": name,
            # An explicit null breaks the line where the data has no value.
            "value": float(amount) if amount is not None else None,
            "label": number(amount) if amount is not None else "no value",
        }
        for segment, name in zip(segments, names, strict=True)
        for i in periods
        for amount in (table.cells[segment].get(i),)
    ]
    spec = _spec(title, description, values)
    spec["height"] = 280
    spec["mark"] = {
        "type": "line",
        "strokeWidth": 2,
        "strokeCap": "round",
        "strokeJoin": "round",
        "invalid": "break-paths-show-path-domains",
        "point": {"size": 64, "filled": True, "stroke": "#ffffff", "strokeWidth": 1},
    }
    spec["encoding"] = {
        "x": {
            "field": "period",
            "type": "ordinal",
            "sort": labels,
            "title": capitalised(measure_name(roles["period"])),
            "axis": {"labelAngle": 0, "labelOverlap": True},
        },
        "y": {
            "field": "value",
            "type": "quantitative",
            "title": capitalised(measure),
            "axis": {"tickCount": 5, "domain": False, "ticks": False},
        },
        "color": {
            "field": "segment",
            "type": "nominal",
            "title": segment_title,
            "scale": {"domain": names, "range": list(PALETTE[: len(names)])},
            "legend": {"orient": "top"} if len(names) > 1 else None,
        },
        "tooltip": [
            {"field": "segment", "type": "nominal", "title": segment_title},
            {"field": "period", "type": "nominal", "title": "Period"},
            {"field": "label", "type": "nominal", "title": capitalised(measure)},
        ],
    }
    return ChartBlock(title=title, description=description, spec=spec)


def _shown(
    segments: list[str | None], facts: ReportFacts
) -> tuple[list[str | None], bool]:
    """The segments to draw, and whether some were left out."""
    if len(segments) <= MAX_SERIES:
        return segments, False
    named = {f.segment for f in facts.findings if f.segment is not None}
    shown = [s for s in segments if s is None or s in named]
    return shown[:MAX_SERIES], True


def bar_chart(metrics: Sequence[Metric], facts: ReportFacts) -> ChartBlock | None:
    """One step's total, share or change per segment, sorted by value."""
    if metrics[0].op not in {"total", "share", "period_change", "rank"}:
        return None
    for name in ("pct_change", "abs_change", "share", "total", "value"):
        bars = [
            m
            for m in metrics
            if m.name == name and m.segment is not None and m.value is not None
        ]
        if bars:
            break
    if len(bars) < 2:
        return None

    total = len(bars)
    bars = sorted(bars, key=lambda m: (-abs(_exact(m)), m.segment or ""))[:MAX_BARS]
    bars.sort(key=lambda m: (-_exact(m), m.segment or ""))
    first = bars[0]
    heading = segment_heading(metrics, facts)
    what = named(first)
    if first.name in ("total", "value"):
        what = measure_name(first.measure)
    title = (
        metrics_title(metrics)
        if first.op != "rank"
        else f"{capitalised(what)} by {heading.lower()}"
    )
    if total > MAX_BARS:
        title += f" ({MAX_BARS} of {total}, largest first)"
    description = (
        f"Bar chart of {what} by {heading.lower()}, from "
        f"{label(first.segment)} ({metric_text(first)}) to "
        f"{label(bars[-1].segment)} ({metric_text(bars[-1])})."
    )
    values = [
        {
            "segment": label(m.segment),
            "value": float(_exact(m)),
            "label": metric_text(m),
        }
        for m in bars
    ]
    unit = ", %" if first.unit is Unit.PERCENT else ""
    x = {
        "field": "value",
        "type": "quantitative",
        "title": capitalised(what) + unit,
        # Room for the labels at the ends of the bars.
        "scale": {"padding": 56},
        "axis": {"tickCount": 5, "domain": False, "ticks": False},
    }
    y = {
        "field": "segment",
        "type": "nominal",
        "sort": [v["segment"] for v in values],
        "title": heading,
        "axis": {"domain": False, "ticks": False, "labelPadding": 8},
    }
    tooltip = [
        {"field": "segment", "type": "nominal", "title": heading},
        {"field": "label", "type": "nominal", "title": capitalised(what)},
    ]

    def tip(test: str, align: str, offset: int) -> dict[str, Any]:
        return {
            "transform": [{"filter": test}],
            "mark": {"type": "text", "align": align, "dx": offset, "color": INK},
            "encoding": {"x": x, "y": y, "text": {"field": "label"}},
        }

    spec = _spec(title, description, values)
    spec["height"] = {"step": 30}
    spec["layer"] = [
        {
            "mark": {
                "type": "bar",
                "size": 18,
                "cornerRadiusEnd": 4,
                "color": PALETTE[0],
            },
            "encoding": {"x": x, "y": y, "tooltip": tooltip},
        },
        tip("datum.value >= 0", "left", 6),
        tip("datum.value < 0", "right", -6),
    ]
    return ChartBlock(title=title, description=description, spec=spec)


def _exact(metric: Metric) -> Decimal:
    return metric.value if metric.value is not None else Decimal(0)
