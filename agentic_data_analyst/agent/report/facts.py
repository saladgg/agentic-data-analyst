"""What a report is made from: a finished analysis, all of it stored."""

from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property

from agentic_data_analyst.agent.models import (
    Evidence,
    Finding,
    Metric,
    Plan,
    Run,
    Step,
)
from agentic_data_analyst.agent.report.models import Span
from agentic_data_analyst.agent.tools import StepResult


@dataclass(frozen=True)
class ReportFacts:
    run: Run
    plan: Plan
    # Completed steps in the order they ran, and what each produced.
    steps: Sequence[Step]
    results: dict[str, StepResult]
    # Validated (the run wouldn't be here otherwise).
    findings: Sequence[Finding]
    metrics: dict[str, Metric]

    @cached_property
    def evidence(self) -> list[Evidence]:
        found = (self.results[s.step_id].evidence for s in self.steps)
        return [e for e in found if e is not None]

    @cached_property
    def labels(self) -> dict[str, str]:
        """Evidence id to its short name in the report: E1, E2, ..."""
        return {e.id: f"E{i}" for i, e in enumerate(self.evidence, 1)}

    def reference(self, evidence_id: str) -> Span:
        return Span(kind="evidence", text=self.labels[evidence_id], ref=evidence_id)

    def metrics_of(self, finding: Finding) -> list[Metric]:
        return [self.metrics[i] for i in finding.metric_ids]
