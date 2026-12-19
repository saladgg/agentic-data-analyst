"""
In-memory OpenTelemetry exporters shared by every test that reads spans
or metrics. OpenTelemetry allows one global provider per process, so it is
installed once, on first import, whichever test module gets there first.
"""

from collections import defaultdict

from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.telemetry import flush_telemetry, setup_telemetry
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from tests.conftest import engine as test_engine

SPANS = InMemorySpanExporter()
READER = InMemoryMetricReader()


def make_settings(**env) -> Settings:
    return Settings(
        _env_file=None, **{"API_KEY": "k", "DATABASE_URL": "sqlite://", **env}
    )


def install_telemetry() -> bool:
    return setup_telemetry(
        make_settings(OTEL_ENABLED="true"),
        test_engine,
        span_exporter=SPANS,
        metric_reader=READER,
    )


install_telemetry()


def finished_spans():
    flush_telemetry()
    return SPANS.get_finished_spans()


def metric_points() -> dict[str, list[tuple[dict, float]]]:
    points: dict[str, list[tuple[dict, float]]] = defaultdict(list)
    data = READER.get_metrics_data()
    for resource_metrics in data.resource_metrics if data else []:
        for scope in resource_metrics.scope_metrics:
            for metric in scope.metrics:
                for point in metric.data.data_points:
                    # Counters have a value; histograms count observations.
                    value = getattr(point, "value", None)
                    if value is None:
                        value = getattr(point, "count")  # noqa: B009
                    points[metric.name].append((dict(point.attributes or {}), value))
    return points


def metric_total(name: str, **attrs) -> float:
    return sum(
        value
        for point_attrs, value in metric_points().get(name, [])
        if all(point_attrs.get(k) == v for k, v in attrs.items())
    )
