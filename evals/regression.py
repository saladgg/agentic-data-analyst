"""
The nightly agent evaluation's numbers over time (agent backlog EVAL-4): the
rates of one evaluation, the comparison with the single-question pipeline,
and the thresholds that fail a run.
"""

import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

THRESHOLDS = Path(__file__).resolve().parent / "thresholds.toml"


def share(part: float, whole: float) -> float | None:
    """None when there was nothing to get right."""
    return round(part / whole, 4) if whole else None


def percentile(values: Sequence[float], q: float) -> float | None:
    """The nearest-rank percentile: always one of the values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def compare(
    baseline: list[dict[str, Any]], agent: list[dict[str, Any]]
) -> dict[str, Any]:
    """
    The same golden questions, asked once through the pipeline and once as
    analysis runs. ``baseline`` is ``results`` of evals/run.py's report.
    """
    by_id = {r["id"]: r for r in baseline}
    pairs = [(by_id[r["id"]], r) for r in agent if r["id"] in by_id]

    def side(results: list[dict[str, Any]]) -> dict[str, Any]:
        tokens = sum(r["input_tokens"] + r["output_tokens"] for r in results)
        return {
            "accuracy": share(sum(r["passed"] for r in results), len(results)),
            "tokens_per_question": share(tokens, len(results)),
            "p50_seconds": percentile([r["seconds"] for r in results], 0.5),
        }

    return {
        "questions": len(pairs),
        "pipeline": side([p for p, _ in pairs]),
        "agent": side([a for _, a in pairs]),
        "only_pipeline": [p["id"] for p, a in pairs if p["passed"] and not a["passed"]],
        "only_agent": [p["id"] for p, a in pairs if a["passed"] and not p["passed"]],
    }


@dataclass(frozen=True)
class Thresholds:
    agent: dict[str, float]
    baseline: dict[str, float]

    @classmethod
    def load(cls, path: Path = THRESHOLDS) -> "Thresholds":
        return cls(**tomllib.loads(path.read_text()))


def regressions(
    limits: Thresholds, summary: dict[str, Any], comparison: dict[str, Any] | None
) -> list[str]:
    """Each threshold missed, in words. A number that is missing is missed."""
    missed = []
    for name, limit in limits.agent.items():
        bound, _, metric = name.partition("_")
        value = summary[metric]
        if value is None or (value < limit if bound == "min" else value > limit):
            missed.append(f"{metric} is {value}, {bound} {limit}")
    if comparison is not None:
        pipeline, agent = (comparison[k]["accuracy"] for k in ("pipeline", "agent"))
        allowed = limits.baseline["max_accuracy_drop"]
        if pipeline is None or agent is None:
            missed.append("no golden question was answered both ways")
        elif pipeline - agent > allowed:
            missed.append(
                f"accuracy on golden questions is {agent}, the pipeline's is "
                f"{pipeline}: more than {allowed} worse"
            )
    return missed
