"""
Builds a report from a finished analysis (agent backlog RPT-1, RPT-4).

Everything but the prose comes from stored facts: findings in fixed
phrases, tables, charts, the method and the evidence list. The narrator's
text, when there is any, fills the summary, interpretation and
recommendations; otherwise fixed phrases do. The same facts and narration
always build the same report.

A run builds the ``analyst`` profile, which has every section. Other
profiles are views of it (``for_profile``), so making one later needs no
model and no query.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agentic_data_analyst.agent.models import (
    ASK_DATA,
    COMPUTE,
    Caveat,
    Evidence,
    Finding,
    FindingKind,
    Metric,
    Step,
)
from agentic_data_analyst.agent.report.charts import bar_chart, line_chart
from agentic_data_analyst.agent.report.checks import CAUSAL_WARNING, check_complete
from agentic_data_analyst.agent.report.facts import ReportFacts
from agentic_data_analyst.agent.report.format import label, measure_name
from agentic_data_analyst.agent.report.models import (
    PROFILES,
    TITLES,
    Block,
    BulletList,
    CodeBlock,
    EvidenceRef,
    FindingBlock,
    Freshness,
    ModelIds,
    NarrativeInfo,
    Paragraph,
    Profile,
    Report,
    ReportMetadata,
    Section,
    SectionKey,
    Spans,
)
from agentic_data_analyst.agent.report.narrator import Narration, resolve
from agentic_data_analyst.agent.report.phrases import data, statement, text, title
from agentic_data_analyst.agent.report.render import RENDERER_VERSION, render_html
from agentic_data_analyst.agent.report.tables import evidence_table, metrics_table
from agentic_data_analyst.services.llm_client import LLMUsage

MAX_TEXT = 1200
MAX_FINDINGS = 30
MAX_SUMMARY_FINDINGS = 3
MAX_CAVEATS = 10
MAX_CAVEAT_LENGTH = 400
MAX_SQL = 4000

STEPS = {
    "total": "added up",
    "share": "computed each segment's share of",
    "period_change": "computed the change between periods in",
    "series_change": "computed the change from each period to the next in",
    "rank": "ranked",
    "summary_stats": "summarised",
}
FALLBACKS = {
    "no_findings": "the run computed nothing to interpret",
    "rejected": "the model's text didn't pass the report's checks",
    "llm_unavailable": "the language model was unavailable",
    "budget_exhausted": "the run had used its token budget",
    "deadline_exceeded": "the run was out of time",
}
WARNINGS = {
    CAUSAL_WARNING: (
        "Some wording suggests a cause. The analysis only shows what changed, "
        "not why; read it as association."
    )
}


@dataclass(frozen=True)
class _Limits:
    """How much of the data a report shows; the next step down when too big."""

    rows: int
    charts: bool = True
    sql: bool = True


SIZES = (_Limits(50), _Limits(15), _Limits(5, charts=False, sql=False))


def build_report(
    facts: ReportFacts,
    narration: Narration,
    *,
    models: ModelIds,
    usage: LLMUsage,
    now: datetime,
    max_bytes: int,
) -> Report:
    """The analyst report, with tables cut until it renders within ``max_bytes``."""
    for limits in SIZES:
        report = _Builder(facts, narration, limits).build(models, usage, now)
        if len(render_html(report).encode()) <= max_bytes:
            break
    # The smallest size is bounded by the caps above, so it is always used.
    check_complete(report)
    return report


def for_profile(report: Report, profile: Profile, now: datetime) -> Report:
    """Another profile's view of an analyst report."""
    sections = {s.key: s for s in report.sections}
    metadata = report.metadata.model_copy(
        update={
            "profile": profile,
            "generated_at": now,
            "renderer_version": RENDERER_VERSION,
        }
    )
    view = Report(
        metadata=metadata, sections=tuple(sections[k] for k in PROFILES[profile])
    )
    check_complete(view)
    return view


def _bounded(value: str, limit: int = MAX_TEXT) -> str:
    return label(value, limit)


def _says(words: str) -> Paragraph:
    return Paragraph(spans=(text(words),))


def _messages(caveats: Iterable[Caveat]) -> tuple[str, ...]:
    """Distinct caveats word for word, the first few."""
    distinct = list(dict.fromkeys(c.message for c in caveats))
    shown = [_bounded(m, MAX_CAVEAT_LENGTH) for m in distinct[:MAX_CAVEATS]]
    if len(distinct) > MAX_CAVEATS:
        shown.append(f"And {len(distinct) - MAX_CAVEATS} more of the same kind.")
    return tuple(shown)


def _caveat_list(caveats: Iterable[Caveat]) -> list[Block]:
    messages = _messages(caveats)
    if not messages:
        return []
    return [BulletList(title="Keep in mind", items=tuple((data(m),) for m in messages))]


class _Builder:
    def __init__(
        self, facts: ReportFacts, narration: Narration, limits: _Limits
    ) -> None:
        self.facts = facts
        self.narration = narration
        self.narrative = narration.narrative
        self.limits = limits
        self.findings = list(facts.findings)[:MAX_FINDINGS]
        self.main = [f for f in self.findings if f.kind is not FindingKind.LIMITATION]

    def build(self, models: ModelIds, usage: LLMUsage, now: datetime) -> Report:
        facts, narration = self.facts, self.narration
        parts = {
            SectionKey.SUMMARY: self._summary,
            SectionKey.SCOPE: self._scope,
            SectionKey.FINDINGS: self._key_findings,
            SectionKey.DATA: self._data,
            SectionKey.INTERPRETATION: self._interpretation,
            SectionKey.RECOMMENDATIONS: self._recommendations,
            SectionKey.METHOD: self._method,
            SectionKey.LIMITATIONS: self._limitations,
            SectionKey.EVIDENCE: self._evidence,
        }
        metadata = ReportMetadata(
            run_id=facts.run.id,
            client_id=facts.run.client_id,
            objective=_bounded(facts.run.objective),
            as_of=facts.run.as_of,
            generated_at=now,
            profile=Profile.ANALYST,
            renderer_version=RENDERER_VERSION,
            models=models,
            freshness=_freshness(facts.evidence),
            narrative=NarrativeInfo(
                source="model" if self.narrative else "template",
                fallback_reason=narration.fallback_reason,
                attempts=narration.attempts,
                rejected=narration.rejected,
                warnings=narration.warnings,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
            ),
            evidence=tuple(
                EvidenceRef(label=name, id=evidence_id)
                for evidence_id, name in facts.labels.items()
            ),
        )
        return Report(
            metadata=metadata,
            sections=tuple(
                Section(key=key, title=TITLES[key], blocks=tuple(parts[key]()))
                for key in PROFILES[Profile.ANALYST]
            ),
        )

    # -- sections ------------------------------------------------------

    def _statement(self, finding: Finding) -> Spans:
        return statement(finding, self.facts.metrics_of(finding))

    def _prose(self, paragraphs: Sequence[str]) -> list[Block]:
        return [Paragraph(spans=resolve(p, self.facts)) for p in paragraphs]

    def _summary(self) -> list[Block]:
        blocks: list[Block] = []
        if self.narrative is not None:
            blocks += self._prose(self.narrative.summary)
        else:
            shown = self.main[:MAX_SUMMARY_FINDINGS]
            blocks += [Paragraph(spans=self._statement(f)) for f in shown]
        if limitation := self.facts.plan.limitation:
            words = "The data can't answer all of this: " if blocks else ""
            blocks.append(
                Paragraph(spans=(text(words), data(_bounded(limitation))))
                if words
                else Paragraph(spans=(data(_bounded(limitation)),))
            )
        if not blocks and self.facts.evidence:
            blocks.append(
                _says(
                    "The run gathered data but no figure could be computed from it. "
                    "The data itself is in the analyst report."
                )
            )
        if not blocks:
            blocks.append(_says("The run gathered no data."))
        shown = self.main if self.narrative else self.main[:MAX_SUMMARY_FINDINGS]
        return blocks + _caveat_list(c for f in shown for c in f.caveats)

    def _scope(self) -> list[Block]:
        # The objective itself heads the report.
        run, plan = self.facts.run, self.facts.plan
        blocks: list[Block] = []
        if plan.objective_restated:
            restated = data(_bounded(plan.objective_restated))
            blocks.append(Paragraph(spans=(text("Read as: "), restated)))
        period = [text("As of: "), data(str(run.as_of))]
        if plan.period is not None:
            covers = f"{plan.period.start} to {plan.period.end}"
            period += [text(". Period: "), data(covers)]
        blocks.append(Paragraph(spans=(*period, text("."))))
        if self.facts.evidence:
            questions = tuple(
                (
                    data(_bounded(e.question)),
                    text(" ("),
                    self.facts.reference(e.id),
                    text(")"),
                )
                for e in self.facts.evidence
            )
            blocks.append(BulletList(title="Questions asked", items=questions))
        return blocks

    def _key_findings(self) -> list[Block]:
        if not self.findings:
            return [_says("No findings: nothing was computed.")]
        blocks: list[Block] = [self._finding(f) for f in self.findings]
        if len(self.facts.findings) > MAX_FINDINGS:
            blocks.append(_says("There are more findings than a report shows."))
        return blocks

    def _finding(self, finding: Finding) -> FindingBlock:
        sources: list = []
        for evidence_id in finding.evidence_ids:
            sources += [
                text(", " if sources else " ("),
                self.facts.reference(evidence_id),
            ]
        return FindingBlock(
            id=finding.id,
            kind=finding.kind.value,
            title=title(finding, self.facts.metrics_of(finding)),
            statement=(*self._statement(finding), *sources, text(")")),
            caveats=_messages(finding.caveats),
        )

    def _data(self) -> list[Block]:
        blocks: list[Block] = []
        computed = [s for s in self.facts.steps if s.tool == COMPUTE]
        for step in self.facts.steps:
            result = self.facts.results[step.step_id]
            chart = None
            if result.evidence is not None and result.evidence.columns:
                chart = line_chart(result, self.facts)
                table = evidence_table(result, self.facts, self.limits.rows)
            elif result.metrics and result.metrics[0].op != "rank":
                chart = bar_chart(result.metrics, self.facts)
                table = metrics_table(result.metrics, self.facts, self.limits.rows)
            else:
                continue
            if chart is None and result.evidence is not None:
                chart = self._ranking_of(step, computed)
            if chart is not None and self.limits.charts:
                blocks.append(chart)
            blocks.append(table)
        return blocks or [_says("There is no data to show.")]

    def _ranking_of(self, step: Step, computed: list[Step]) -> Any:
        """The chart of a ranking made directly on this step's rows."""
        for other in computed:
            ranked = self.facts.results[other.step_id].metrics
            if (
                ranked
                and ranked[0].op == "rank"
                and other.input["input"] == step.step_id
            ):
                return bar_chart(ranked, self.facts)
        return None

    def _interpretation(self) -> list[Block]:
        if self.narrative is not None:
            return self._prose(self.narrative.interpretation)
        reason = FALLBACKS[self.narration.fallback_reason or "no_findings"]
        return [_says(f"None: {reason}. The findings stand as stated above.")]

    def _recommendations(self) -> list[Block]:
        blocks: list[Block] = []
        if self.narrative is not None:
            items = tuple(
                (
                    *resolve(r.text, self.facts),
                    text(" (based on "),
                    data(", ".join(dict.fromkeys(r.finding_ids))),
                    text(")"),
                )
                for r in self.narrative.recommendations
            )
            if items:
                blocks.append(BulletList(title="Recommendations", items=items))
            questions = tuple(
                resolve(q, self.facts) for q in self.narrative.next_questions
            )
        else:
            questions = tuple(
                _follow_up(self.facts.metrics_of(f)[0])
                for f in self.main[:MAX_SUMMARY_FINDINGS]
                if self.facts.metrics_of(f)[0].comparison_period
            )
        if not blocks:
            blocks.append(_says("No recommendation follows from the findings alone."))
        if questions:
            blocks.append(BulletList(title="Next questions", items=questions))
        return blocks

    def _method(self) -> list[Block]:
        items = [self._step(step) for step in self.facts.steps]
        blocks: list[Block] = []
        if items:
            blocks.append(BulletList(title="Steps", items=tuple(items)))
        if self.facts.run.replans:
            blocks.append(
                _says(
                    "The plan was revised during the run because a step failed; the "
                    "run's plan history says why."
                )
            )
        blocks.append(
            _says(
                "Figures are computed by code with exact decimal arithmetic, and each "
                "one was computed again from the stored rows by a separate "
                "implementation before this report was built. They are rounded only "
                "for display."
            )
        )
        return blocks

    def _step(self, step: Step) -> Spans:
        name = data(step.step_id)
        evidence = self.facts.results[step.step_id].evidence
        if step.tool == ASK_DATA and evidence is not None:
            rows = data(f"{evidence.row_count:,}")
            words = text(": queried the database for ")
            reference = self.facts.reference(evidence.id)
            return (name, words, reference, text(", rows returned: "), rows)
        if step.tool == COMPUTE:
            words = text(f": {STEPS[step.input['op']]} ")
            return (name, words, data(str(step.input["input"])))
        return (name, text(": read which tables this client may query"))

    def _limitations(self) -> list[Block]:
        plan = self.facts.plan
        blocks: list[Block] = []
        assumptions = dict.fromkeys(
            _bounded(a, MAX_CAVEAT_LENGTH)
            for a in (
                *plan.assumptions,
                *(a for e in self.facts.evidence for a in e.assumptions),
            )
        )
        if assumptions:
            items = tuple((data(a),) for a in list(assumptions)[:20])
            blocks.append(BulletList(title="Assumptions", items=items))
        if plan.limitation:
            limitation = data(_bounded(plan.limitation))
            blocks.append(Paragraph(spans=(text("Not answered: "), limitation)))
        blocks += [_says(WARNINGS[w]) for w in self.narration.warnings if w in WARNINGS]
        blocks += _caveat_list(c for f in self.facts.findings for c in f.caveats)
        blocks.append(
            _says(
                "Findings describe what the data shows, not why it happened. Units "
                "are those of the source columns; no currency is assumed."
            )
        )
        return blocks

    def _evidence(self) -> list[Block]:
        blocks: list[Block] = []
        for evidence in self.facts.evidence:
            sql = _bounded_sql(evidence.sql) if self.limits.sql else "(left out: size)"
            origin = "cache" if evidence.source == "cache" else "database"
            blocks += [
                CodeBlock(
                    title=(
                        self.facts.reference(evidence.id),
                        text(": "),
                        data(_bounded(evidence.question)),
                    ),
                    language="sql",
                    code=sql,
                ),
                Paragraph(
                    spans=(
                        text("Read "),
                        data(f"{evidence.executed_at:%Y-%m-%d %H:%M} UTC"),
                        text(f" from the {origin}. Rows: "),
                        data(f"{evidence.row_count:,}"),
                        text(" (cut off)" if evidence.truncated else ""),
                        text(". Evidence id: "),
                        data(evidence.id),
                        text("."),
                    )
                ),
            ]
        return blocks or [_says("No query was run.")]


def _bounded_sql(sql: str) -> str:
    return sql if len(sql) <= MAX_SQL else sql[:MAX_SQL] + "\n-- (cut)"


def _follow_up(metric: Metric) -> Spans:
    """A next question that needs no model: where is the change?"""
    spans: list = [text("Where is the change in "), data(measure_name(metric.measure))]
    if metric.segment is not None:
        spans += [text(" for "), data(label(metric.segment))]
    return (*spans, text(" concentrated when broken down further?"))


def _freshness(evidence: Sequence[Evidence]) -> Freshness | None:
    if not evidence:
        return None
    times = [e.executed_at for e in evidence]
    return Freshness(
        oldest=min(times),
        newest=max(times),
        cached_results=sum(e.source == "cache" for e in evidence),
    )
