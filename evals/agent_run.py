"""
Run the agent cases through the real run machinery and score them (agent
backlog EVAL-1, EVAL-2).

    python -m evals.agent_run --database-url URL [--provider replay|live]

Each case in evals/agent_cases.toml is an objective and an ``as_of``. It is
submitted as a run and executed inline: the planner, plan validation, the
tools, the result contract, evidence and re-planning all run for real
against the seeded shop. The case then checks the outcome: the run's
status, how many re-plans it took, the evidence it kept (the roles each
result has, and its rows against a reference query), whether it reported a
limitation, and its findings: the headline metric's identity (topic,
metric, segment) and value against a known answer, never any wording.

- ``replay`` (CI): the planner's answers come from the case's ``plans``
  (in order) and SQL generation's from its ``sql`` table, keyed by the
  normalised sub-question (its first line, so a contract retry's
  rephrased question finds the same list). Deterministic and free.
- ``live``: the configured provider plans and writes the SQL.

Run state goes to a throwaway SQLite store; the shop is (re)seeded like
evals/run.py does.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import redis
from ai_bi_analytics.agent import migrate
from ai_bi_analytics.agent.models import Evidence, Finding, Metric, Run
from ai_bi_analytics.agent.runner import RunnerDeps, RunRunner
from ai_bi_analytics.agent.store import NewRun, RunStore
from ai_bi_analytics.core.config import Settings
from ai_bi_analytics.db.session import build_engine
from ai_bi_analytics.services.cache import ResultCache
from ai_bi_analytics.services.llm_client import (
    ChatProvider,
    Completion,
    LLMClient,
    LLMUsage,
    ResponseFormat,
    build_provider,
)
from ai_bi_analytics.services.pipeline import QueryPipeline
from ai_bi_analytics.services.query_executor import QueryExecutor
from ai_bi_analytics.services.schema_loader import SchemaProvider
from ai_bi_analytics.services.semantic_context import SemanticContext
from ai_bi_analytics.services.sql_validator import SQLGuard
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from evals import dataset
from evals.facts import load_facts
from evals.run import CONTEXT, DEFAULT_SCHEMA, CountingProvider, eval_settings
from evals.scoring import normalise, rows_match

HERE = Path(__file__).resolve().parent
AGENT_CASES = HERE / "agent_cases.toml"
FACTS = HERE / "facts.toml"
EVAL_CLIENT = "eval"
_QUESTION = re.compile(r"<question>\n(.*?)\n</question>", re.DOTALL)


@dataclass(frozen=True)
class ExpectedEvidence:
    roles: tuple[str, ...]
    sql: str
    ordered: bool = False


@dataclass(frozen=True)
class ExpectedFinding:
    """
    A validated finding the run must have. ``sql`` returns one row with
    the known answer: ``segment`` and ``value`` name its columns.
    """

    topic: str
    metric: str
    sql: str
    value: str
    segment: str | None = None
    # A caveat code the finding must carry.
    caveat: str | None = None


@dataclass(frozen=True)
class AgentCase:
    id: str
    objective: str
    as_of: date
    status: str = "completed"
    replans: int = 0
    limitation: bool = False
    evidence: tuple[ExpectedEvidence, ...] = ()
    findings: tuple[ExpectedFinding, ...] = ()
    # Replay only.
    plans: tuple[str, ...] = ()
    sql: dict[str, tuple[str, ...]] = field(default_factory=dict)


def normalise_question(question: str) -> str:
    """The question's first line, lower-cased, whitespace collapsed."""
    first = question.strip().split("\n", 1)[0]
    return " ".join(first.lower().split())


def _reference_sql(raw: dict[str, Any], facts: dict[str, str]) -> str:
    if ("sql" in raw) == ("fact" in raw):
        raise ValueError("an expected result needs exactly one of `sql` and `fact`")
    return raw["sql"] if "sql" in raw else facts[raw["fact"]]


def _expected_evidence(raw: dict[str, Any], facts: dict[str, str]) -> ExpectedEvidence:
    return ExpectedEvidence(
        roles=tuple(sorted(raw.get("roles", ()))),
        sql=_reference_sql(raw, facts),
        ordered=raw.get("ordered", False),
    )


def _expected_finding(raw: dict[str, Any], facts: dict[str, str]) -> ExpectedFinding:
    return ExpectedFinding(
        topic=raw["topic"],
        metric=raw["metric"],
        sql=_reference_sql(raw, facts),
        value=raw["value"],
        segment=raw.get("segment"),
        caveat=raw.get("caveat"),
    )


def load_agent_cases(path: Path = AGENT_CASES, facts: Path = FACTS) -> list[AgentCase]:
    fact_sql = {fact_id: f.sql for fact_id, f in load_facts(facts).items()}
    data = tomllib.loads(path.read_text())
    cases = [
        AgentCase(
            id=item["id"],
            objective=item["objective"],
            as_of=date.fromisoformat(item["as_of"]),
            status=item.get("status", "completed"),
            replans=item.get("replans", 0),
            limitation=item.get("limitation", False),
            evidence=tuple(
                _expected_evidence(e, fact_sql) for e in item.get("evidence", ())
            ),
            findings=tuple(
                _expected_finding(f, fact_sql) for f in item.get("findings", ())
            ),
            plans=tuple(
                p if isinstance(p, str) else json.dumps(p)
                for p in item.get("plans", ())
            ),
            sql={
                normalise_question(q): tuple(answers)
                for q, answers in item.get("sql", {}).items()
            },
        )
        for item in data["cases"]
    ]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError(f"Duplicate case ids in {path}")
    return cases


class AgentReplayProvider:
    """
    Answers by task, from one case's recordings: the planner by order,
    SQL generation by normalised sub-question (in order, so a
    self-correction or contract retry gets the next answer).
    """

    name = "replay"

    def __init__(self, case: AgentCase) -> None:
        self._plans = list(case.plans)
        self._sql = {q: list(answers) for q, answers in case.sql.items()}

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        model: str,
        max_tokens: int,
        response_format: ResponseFormat | None = None,
    ) -> Completion:
        name = response_format.name if response_format else None
        if name == "analysis_plan":
            text_ = self._plans.pop(0) if self._plans else "no recorded plan"
            return Completion(text_, LLMUsage())
        match = _QUESTION.search(prompt)
        key = normalise_question(match.group(1)) if match else ""
        remaining = self._sql.get(key, [])
        sql = remaining.pop(0) if remaining else "SELECT 'no recorded answer'"
        answer = {"sql": sql, "tables_used": [], "assumptions": []}
        return Completion(json.dumps(answer), LLMUsage())

    def close(self) -> None:
        pass


@dataclass
class AgentCaseResult:
    id: str
    passed: bool
    reason: str
    status: str
    replans: int
    evidence: int
    findings: int
    llm_calls: int
    input_tokens: int
    output_tokens: int


def agent_settings(cfg: Settings, store_url: str) -> Settings:
    return cfg.model_copy(
        update={
            "agent_enabled": True,
            "agent_database_url": store_url,
            "agent_execution": "inline",
        }
    )


def _typed_rows(evidence: Evidence) -> list[tuple[Any, ...]]:
    """Evidence rows with exact numbers back as Decimals, for scoring."""
    numbers = {c.name for c in evidence.columns if c.type == "number"}
    return [
        tuple(
            Decimal(v) if name in numbers and isinstance(v, str) else v
            for name, v in row.items()
        )
        for row in evidence.rows
    ]


def _finding_problem(
    want: ExpectedFinding,
    findings: list[Finding],
    metrics: dict[str, Metric],
    session: Session,
) -> str | None:
    (row,) = session.execute(text(want.sql)).mappings()
    session.rollback()
    segment = row[want.segment] if want.segment else None
    value = normalise(row[want.value])
    where = f"{want.topic} {want.metric} for {segment or 'everything'}"
    for finding in findings:
        headline = metrics[finding.metric_ids[0]]
        if (finding.topic, headline.name, headline.segment) != (
            want.topic,
            want.metric,
            segment,
        ):
            continue
        if not finding.validated or normalise(headline.value) != value:
            return f"{where} is {headline.value}, expected {value}"
        if want.caveat and want.caveat not in {c.code for c in finding.caveats}:
            return f"{where} lacks the caveat {want.caveat}"
        return None
    return f"no finding: {where}"


def score(
    case: AgentCase,
    run: Run,
    evidence: list[Evidence],
    findings: list[Finding],
    metrics: dict[str, Metric],
    session: Session,
) -> str | None:
    """Why the run doesn't match the case; None when it does."""
    if run.status.value != case.status:
        detail = f" ({run.error_code}: {run.error_message})" if run.error_code else ""
        return f"status {run.status.value}{detail}, expected {case.status}"
    if run.replans != case.replans:
        return f"{run.replans} re-plans, expected {case.replans}"
    limitation = bool(run.plan and run.plan.limitation)
    if limitation != case.limitation:
        return f"limitation {limitation}, expected {case.limitation}"
    if len(evidence) != len(case.evidence):
        return f"{len(evidence)} evidence rows, expected {len(case.evidence)}"
    for i, (got, want) in enumerate(zip(evidence, case.evidence, strict=True), 1):
        if tuple(sorted(got.roles)) != want.roles:
            got_roles, want_roles = sorted(got.roles), list(want.roles)
            return f"evidence {i} has roles {got_roles}, expected {want_roles}"
        expected = [tuple(row) for row in session.execute(text(want.sql))]
        session.rollback()
        if not rows_match(expected, _typed_rows(got), ordered=want.ordered):
            return f"evidence {i} rows differ: {list(got.rows)[:3]!r}"
    for expected_finding in case.findings:
        problem = _finding_problem(expected_finding, findings, metrics, session)
        if problem:
            return problem
    return None


def _pipeline_builder(cfg: Settings, context: SemanticContext | None):
    schema = SchemaProvider(cfg)

    def build(llm: LLMClient) -> QueryPipeline:
        return QueryPipeline(
            cfg=cfg,
            llm=llm,
            schema=schema,
            guard=SQLGuard(cfg.max_result_rows),
            executor=QueryExecutor(cfg.max_result_rows),
            # Caching is off (CACHE_TTL_SECONDS=0): this client is never used.
            cache=ResultCache(redis.Redis(), cfg),
            context=context,
        )

    return build


def run_case(
    case: AgentCase,
    *,
    cfg: Settings,
    provider: ChatProvider,
    store: RunStore,
    sessions: sessionmaker[Session],
    context: SemanticContext | None,
) -> AgentCaseResult:
    counter = CountingProvider(provider)
    deps = RunnerDeps(
        cfg=cfg,
        store=store,
        session_factory=sessions,
        llm=LLMClient(counter, cfg),
        build_pipeline=_pipeline_builder(cfg, context),
    )
    runner = RunRunner(deps, owner="eval")
    created, _ = store.create_run(
        NewRun(EVAL_CLIENT, case.objective, case.as_of), max_active=1000
    )
    run = runner.execute(cast(Run, store.claim(runner.owner, run_id=created.id)))
    evidence = [
        store.get_evidence(EVAL_CLIENT, run.id, e.id)
        for e in store.list_evidence(EVAL_CLIENT, run.id)
    ]
    findings = store.list_findings(EVAL_CLIENT, run.id)
    metrics = {m.id: m for m in store.list_metrics(EVAL_CLIENT, run.id)}
    with sessions() as session:
        reason = score(case, run, evidence, findings, metrics, session)
    return AgentCaseResult(
        id=case.id,
        passed=reason is None,
        reason=reason or "ok",
        status=run.status.value,
        replans=run.replans,
        evidence=len(evidence),
        findings=len(findings),
        llm_calls=counter.calls,
        input_tokens=counter.usage.input_tokens,
        output_tokens=counter.usage.output_tokens,
    )


def run(
    database_url: str,
    *,
    provider: str = "replay",
    schema: str = DEFAULT_SCHEMA,
    case_ids: list[str] | None = None,
    cases_path: Path = AGENT_CASES,
) -> list[AgentCaseResult]:
    cases = load_agent_cases(cases_path)
    if case_ids:
        cases = [c for c in cases if c.id in case_ids]
    is_postgres = make_url(database_url).get_backend_name() == "postgresql"
    seed_engine = create_engine(database_url)
    try:
        dataset.seed(seed_engine, schema if is_postgres else None)
    finally:
        seed_engine.dispose()

    base = eval_settings(
        database_url, schema, self_correction_attempts=1, semantic_context=True
    )
    context = SemanticContext.load(CONTEXT)
    live = build_provider(base) if provider == "live" else None
    with tempfile.TemporaryDirectory() as tmp:
        store_url = f"sqlite:///{Path(tmp) / 'runs.db'}"
        cfg = agent_settings(base, store_url)
        store_engine = create_engine(store_url)
        engine = build_engine(cfg)
        try:
            migrate.upgrade(store_engine, None)
            store = RunStore(store_engine, None, lease_seconds=cfg.agent_lease_seconds)
            sessions = sessionmaker(bind=engine)
            return [
                run_case(
                    case,
                    cfg=cfg,
                    provider=live or AgentReplayProvider(case),
                    store=store,
                    sessions=sessions,
                    context=context,
                )
                for case in cases
            ]
        finally:
            if live is not None:
                live.close()
            engine.dispose()
            store_engine.dispose()


def summarise(results: list[AgentCaseResult]) -> dict[str, object]:
    passed = sum(r.passed for r in results)
    return {
        "cases": len(results),
        "passed": passed,
        "accuracy": round(passed / len(results), 4) if results else 0.0,
        "llm_calls": sum(r.llm_calls for r in results),
        "input_tokens": sum(r.input_tokens for r in results),
        "output_tokens": sum(r.output_tokens for r in results),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--database-url",
        default=os.environ.get("EVAL_DATABASE_URL"),
        help="Writable database (default: $EVAL_DATABASE_URL).",
    )
    parser.add_argument("--provider", choices=["replay", "live"], default="replay")
    parser.add_argument("--schema", default=DEFAULT_SCHEMA)
    parser.add_argument("--min-accuracy", type=float, default=1.0)
    parser.add_argument("--case", action="append", dest="cases", help="Run one case.")
    parser.add_argument("--cases-file", type=Path, default=AGENT_CASES)
    parser.add_argument("--report", type=Path, help="Write a JSON report here.")
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or EVAL_DATABASE_URL is required")

    results = run(
        args.database_url,
        provider=args.provider,
        schema=args.schema,
        case_ids=args.cases,
        cases_path=args.cases_file,
    )
    summary = summarise(results)
    for r in results:
        mark = "PASS" if r.passed else "FAIL"
        print(  # noqa: T201
            f"{mark}  {r.id:<32} calls={r.llm_calls}  replans={r.replans}  {r.reason}"
        )
    print(  # noqa: T201
        f"\nagent accuracy {summary['passed']}/{summary['cases']} "
        f"({summary['accuracy']:.0%}), {summary['llm_calls']} LLM calls, "
        f"{summary['input_tokens']} in / {summary['output_tokens']} out tokens"
    )
    if args.report:
        args.report.write_text(
            json.dumps(
                {"summary": summary, "results": [asdict(r) for r in results]},
                indent=2,
            )
        )
    if summary["accuracy"] < args.min_accuracy:  # type: ignore[operator]
        print(f"below --min-accuracy {args.min_accuracy}")  # noqa: T201
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
