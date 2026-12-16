"""
The report as data (agent backlog RPT-1; decision D-6).

A ``Report`` is metadata plus sections of typed blocks. It is stored as
JSON and rendered on demand (agent/report/render), so every format shows
the same content.

Text is a list of ``Span``s rather than a string: a number from a metric
is its own span that names the metric, so nothing has to find numbers or
placeholders in prose later, and text from the data that happens to look
like a placeholder is only text.
"""

from collections.abc import Iterator
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# Bump when a stored report's structure or content rules change.
# 2: charts point at the findings' segments, and their values can be traced.
REPORT_VERSION = 2


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Profile(StrEnum):
    EXECUTIVE = "executive"
    ANALYST = "analyst"


class SectionKey(StrEnum):
    SUMMARY = "summary"
    SCOPE = "scope"
    FINDINGS = "findings"
    DATA = "data"
    INTERPRETATION = "interpretation"
    RECOMMENDATIONS = "recommendations"
    METHOD = "method"
    LIMITATIONS = "limitations"
    EVIDENCE = "evidence"


TITLES = {
    SectionKey.SUMMARY: "Summary",
    SectionKey.SCOPE: "Question and scope",
    SectionKey.FINDINGS: "Key findings",
    SectionKey.DATA: "Tables and charts",
    SectionKey.INTERPRETATION: "Interpretation",
    SectionKey.RECOMMENDATIONS: "Recommendations and next questions",
    SectionKey.METHOD: "Method",
    SectionKey.LIMITATIONS: "Assumptions and limitations",
    SectionKey.EVIDENCE: "Evidence",
}

# Which sections a reader gets, in order. Never the model's choice. Every
# profile's sections are a subset of the analyst's.
PROFILES: dict[Profile, tuple[SectionKey, ...]] = {
    Profile.EXECUTIVE: (
        SectionKey.SUMMARY,
        SectionKey.FINDINGS,
        SectionKey.RECOMMENDATIONS,
    ),
    Profile.ANALYST: tuple(SectionKey),
}


class Span(_Model):
    """
    ``text``: our words or the narrator's. ``data``: quoted from the run
    (a segment's name, a period, the objective). ``metric``: a formatted
    metric value, ``ref`` its id. ``evidence``: a reference to a query
    result, ``ref`` its id and ``text`` its label in this report (E1).
    """

    kind: Literal["text", "data", "metric", "evidence"] = "text"
    text: str
    ref: str | None = None


Spans = tuple[Span, ...]


class Paragraph(_Model):
    type: Literal["paragraph"] = "paragraph"
    spans: Spans


class BulletList(_Model):
    type: Literal["list"] = "list"
    title: str
    items: tuple[Spans, ...]


class FindingBlock(_Model):
    type: Literal["finding"] = "finding"
    id: str
    kind: str
    title: Spans
    statement: Spans
    # Verbatim, as validation recorded them.
    caveats: tuple[str, ...] = ()


class TableColumn(_Model):
    name: str
    numeric: bool = False


class Cell(_Model):
    text: str
    # The metric shown, when the cell is one.
    metric_id: str | None = None


class TableBlock(_Model):
    type: Literal["table"] = "table"
    title: str
    columns: tuple[TableColumn, ...]
    rows: tuple[tuple[Cell, ...], ...]
    evidence: Spans = ()
    note: str | None = None


class ChartBlock(_Model):
    """A Vega-Lite spec from a fixed template (agent/report/charts.py)."""

    type: Literal["chart"] = "chart"
    title: str
    description: str
    spec: dict[str, Any]


class CodeBlock(_Model):
    type: Literal["code"] = "code"
    title: Spans
    language: str
    code: str


Block = Annotated[
    Paragraph | BulletList | FindingBlock | TableBlock | ChartBlock | CodeBlock,
    Field(discriminator="type"),
]


class Section(_Model):
    key: SectionKey
    title: str
    blocks: tuple[Block, ...]


class EvidenceRef(_Model):
    label: str
    id: str


class ModelIds(_Model):
    plan: str
    sql: tuple[str, ...] = ()
    # None when no model wrote any of the report.
    narrate: str | None = None


class Freshness(_Model):
    """When the data behind the report was read."""

    oldest: datetime
    newest: datetime
    cached_results: int


class NarrativeInfo(_Model):
    """Who wrote the prose, and what its checks said (RPT-4)."""

    source: Literal["model", "template"]
    # Why there is no model prose: no_findings, rejected, llm_unavailable,
    # or the budget that ran out.
    fallback_reason: str | None = None
    attempts: int = 0
    # Problem codes of the rejected attempts.
    rejected: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0


class ReportMetadata(_Model):
    run_id: str
    client_id: str
    objective: str
    as_of: date
    generated_at: datetime
    profile: Profile
    report_version: int = REPORT_VERSION
    renderer_version: int
    models: ModelIds
    freshness: Freshness | None = None
    narrative: NarrativeInfo
    evidence: tuple[EvidenceRef, ...] = ()


class Report(_Model):
    metadata: ReportMetadata
    sections: tuple[Section, ...]

    def has(self, key: SectionKey) -> bool:
        return any(s.key is key for s in self.sections)

    def spans(self) -> Iterator[Span]:
        """Every span of prose in the report (tables aren't prose)."""
        for section in self.sections:
            for block in section.blocks:
                match block:
                    case Paragraph():
                        yield from block.spans
                    case BulletList():
                        for item in block.items:
                            yield from item
                    case FindingBlock():
                        yield from (*block.title, *block.statement)
