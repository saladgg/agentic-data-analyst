"""
Run the agent cases through the real run machinery and score them (agent
backlog EVAL-1 to EVAL-3).

    python -m evals.agent_run --database-url URL [--provider replay|live]

Each case in evals/agent_cases.toml is an objective and an ``as_of``. It is
submitted as a run and executed inline: the planner, plan validation, the
tools, the result contract, evidence and re-planning all run for real
against the seeded shop. The case then checks the outcome: the run's
status, how many re-plans it took, the evidence it kept (the roles each
result has, and its rows against a reference query), whether it reported a
limitation, and its findings: the headline metric's identity (topic,
metric, segment) and value against a known answer, never any wording.
Every completed run must also have a report whose prose has no number that
isn't a metric's. A run that waits for a person gets the case's ``answers``
or its next ``decision``; a case also fails if its run asks, or wants an
approval, where it shouldn't. With recorded answers, a case can say what the narrator's
checks must make of its ``narratives``, and name a golden Markdown report.

- ``replay`` (CI): the planner's answers come from the case's ``plans``
  (in order) and SQL generation's from its ``sql`` table, keyed by the
  normalised sub-question (its first line, so a contract retry's
  rephrased question finds the same list), and the narrator's from its
  ``narratives`` (in order). Deterministic and free.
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
import time
import tomllib
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import redis
from agentic_data_analyst.agent import migrate
from agentic_data_analyst.agent.models import (
    WAITING,
    Clarification,
    Evidence,
    Finding,
    Metric,
    Run,
    RunStatus,
)
from agentic_data_analyst.agent.report.checks import Vocabulary, coverage
from agentic_data_analyst.agent.report.models import Profile, Report
from agentic_data_analyst.agent.report.render import render_markdown
from agentic_data_analyst.agent.runner import RunnerDeps, RunRunner
from agentic_data_analyst.agent.store import NewRun, RunStore
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.db.session import build_engine
from agentic_data_analyst.services.cache import ResultCache
from agentic_data_analyst.services.llm_client import (
    ChatProvider,
    Completion,
    LLMClient,
    LLMUsage,
    ResponseFormat,
    build_provider,
)
from agentic_data_analyst.services.pipeline import QueryPipeline
from agentic_data_analyst.services.query_executor import QueryExecutor
from agentic_data_analyst.services.schema_loader import SchemaProvider
from agentic_data_analyst.services.semantic_context import SemanticContext
from agentic_data_analyst.services.sql_validator import SQLGuard
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from evals import dataset
from evals.facts import load_facts
from evals.regression import Thresholds, compare, percentile, regressions, share
from evals.run import (
    CONTEXT,
    DEFAULT_SCHEMA,
    REPLAY,
    CountingProvider,
    eval_settings,
    load_cases,
)
from evals.scoring import normalise, rows_match

HERE = Path(__file__).resolve().parent
AGENT_CASES = HERE / "agent_cases.toml"
FACTS = HERE / "facts.toml"
GOLDEN_REPORTS = HERE / "golden_reports"
# The shop's orders end here; none of the golden questions is relative to it.
GOLDEN_AS_OF = date(2025, 12, 31)
REPORT_VERSION = 1
EVAL_CLIENT = "eval"
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_TIME = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}")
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
class ExpectedReport:
    """What the recorded narratives must lead to (replay only)."""

    # Who wrote the prose in the end: model, or template after a fallback.
    narrative: str
    # Problem codes the checks must have found in rejected answers.
    rejected: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    # A file in evals/golden_reports.
    golden: str | None = None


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
    # What the run must ask about (metric, period, segment), and the answers
    # it gets. A live model may word or split its questions differently: it
    # gets the first answer to each question past the last one.
    asks: tuple[str, ...] = ()
    answers: tuple[str, ...] = ()
    # Whether the request asks to approve plans, the server's token
    # threshold, and the decision each approval gets, in order.
    plan_approval: bool = False
    approval_token_threshold: int = 0
    decisions: tuple[str, ...] = ()
    # A golden question asked as an objective: some evidence must have this
    # query's rows, however the run got there. The other expectations, but
    # the status, don't apply.
    answer: ExpectedEvidence | None = None
    # Replay only.
    report: ExpectedReport | None = None
    plans: tuple[str, ...] = ()
    narratives: tuple[str, ...] = ()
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


def _expected_report(raw: dict[str, Any] | None) -> ExpectedReport | None:
    if raw is None:
        return None
    return ExpectedReport(
        narrative=raw["narrative"],
        rejected=tuple(sorted(raw.get("rejected", ()))),
        warnings=tuple(sorted(raw.get("warnings", ()))),
        golden=raw.get("golden"),
    )


def _recorded(answers: Iterable[Any]) -> tuple[str, ...]:
    """Recorded model answers: TOML tables, or strings for unparsable ones."""
    return tuple(a if isinstance(a, str) else json.dumps(a) for a in answers)


def _with_bases(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cases with what they take over from the case they ``extend``."""
    whole: dict[str, dict[str, Any]] = {}
    resolved = []
    for item in items:
        base = whole[item["extends"]] if "extends" in item else {}
        resolved.append({**base, **item})
        whole[item["id"]] = resolved[-1]
    return resolved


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
            asks=tuple(item.get("asks", ())),
            answers=tuple(item.get("answers", ())),
            plan_approval=item.get("plan_approval", False),
            approval_token_threshold=item.get("approval_token_threshold", 0),
            decisions=tuple(item.get("decisions", ())),
            report=_expected_report(item.get("report")),
            plans=_recorded(item.get("plans", ())),
            narratives=_recorded(item.get("narratives", ())),
            sql={
                normalise_question(q): tuple(answers)
                for q, answers in item.get("sql", {}).items()
            },
        )
        for item in _with_bases(data["cases"])
    ]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError(f"Duplicate case ids in {path}")
    return cases


def golden_cases() -> list[AgentCase]:
    """evals/golden.toml's questions as objectives, with its recorded SQL."""
    recorded = tomllib.loads(REPLAY.read_text())["answers"]
    return [
        AgentCase(
            id=case.id,
            objective=case.question,
            as_of=GOLDEN_AS_OF,
            answer=ExpectedEvidence((), case.sql, case.ordered),
            plans=(_single_question(case.question),),
            sql={normalise_question(case.question): tuple(recorded.get(case.id, ()))},
        )
        for case in load_cases()
    ]


def _single_question(question: str) -> str:
    expects = {"period": None, "segment": None, "measure": None}
    step = {"id": "s1", "tool": "ask_data", "question": question, "depends_on": []}
    return json.dumps({"steps": [{**step, "expects": expects}]})


class AgentReplayProvider:
    """
    Answers by task, from one case's recordings: the planner and the
    narrator by order, SQL generation by normalised sub-question (in order, so a
    self-correction or contract retry gets the next answer).
    """

    name = "replay"

    def __init__(self, case: AgentCase) -> None:
        self._plans = list(case.plans)
        self._narratives = list(case.narratives)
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
        if name == "report_narrative":
            text_ = self._narratives.pop(0) if self._narratives else "none recorded"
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
    seconds: float
    # Who wrote the report's prose (None: no report), the share of its
    # numbers that are metrics', and what its checks said.
    narrative: str | None
    report_coverage: float | None
    report_warnings: int
    report_tokens: int
    # What the run asked about, and how many approvals it waited for.
    asked: list[str]
    approvals: int
    # How much of what the case expects was there, whatever failed first.
    evidence_expected: int
    evidence_matched: int
    findings_expected: int
    findings_matched: int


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


def _has_rows(want: ExpectedEvidence, got: Evidence, session: Session) -> bool:
    expected = [tuple(row) for row in session.execute(text(want.sql))]
    session.rollback()
    return rows_match(expected, _typed_rows(got), ordered=want.ordered)


def _evidence_matched(
    case: AgentCase, evidence: list[Evidence], session: Session
) -> int:
    """How many of the expected query results the run has, in any order."""
    return sum(
        any(
            tuple(sorted(got.roles)) == want.roles and _has_rows(want, got, session)
            for got in evidence
        )
        for want in case.evidence
    )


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
    if case.answer is not None:
        answered = any(_has_rows(case.answer, got, session) for got in evidence)
        return None if answered else "no evidence has the expected rows"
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
        if not _has_rows(want, got, session):
            return f"evidence {i} rows differ: {list(got.rows)[:3]!r}"
    for expected_finding in case.findings:
        problem = _finding_problem(expected_finding, findings, metrics, session)
        if problem:
            return problem
    return None


def normalise_report(markdown: str) -> str:
    """A rendered report without what differs between two identical runs."""
    ids: dict[str, str] = {}

    def stable(match: re.Match[str]) -> str:
        return ids.setdefault(match[0], f"<id-{len(ids) + 1}>")

    return _TIME.sub("<time>", _UUID.sub(stable, markdown))


def _coverage(report: Report) -> float:
    years = frozenset(re.findall(r"\b\d{4}\b", report.metadata.objective))
    words = Vocabulary(
        years=years | {str(report.metadata.as_of.year)},
        objective=report.metadata.objective,
    )
    resolved, total = coverage(report, words)
    return resolved / total if total else 1.0


def score_report(
    want: ExpectedReport | None, report: Report | None, *, update: bool = False
) -> str | None:
    """Why the report isn't right; None when it is. ``want``: replay only."""
    if report is None:
        return "a completed run has no report"
    if (covered := _coverage(report)) < 1:
        return f"only {covered:.0%} of the report's numbers come from metrics"
    if want is None:
        return None
    info = report.metadata.narrative
    got = (info.source, tuple(sorted(info.rejected)), tuple(sorted(info.warnings)))
    expected = (want.narrative, want.rejected, want.warnings)
    if got != expected:
        return f"narrative (source, rejected, warnings) {got}, expected {expected}"
    if want.golden is None:
        return None
    path = GOLDEN_REPORTS / want.golden
    rendered = normalise_report(render_markdown(report))
    if update:
        path.write_text(rendered)
    return None if path.read_text() == rendered else f"report differs from {path.name}"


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


def _oversight_problem(case: AgentCase, asked: list[str], approvals: int) -> str | None:
    """Asked or waited where it shouldn't have, or didn't where it should."""
    if sorted(asked) != sorted(case.asks):
        return f"asked about {asked}, expected {list(case.asks)}"
    if approvals != len(case.decisions):
        return f"{approvals} approvals, expected {len(case.decisions)}"
    return None


def _reply(case: AgentCase, store: RunStore, run: Run) -> Run:
    """Does what the person would; returns the run in its next state."""
    if run.status is RunStatus.NEEDS_INPUT:
        asked = cast(Clarification, store.get_clarification(EVAL_CLIENT, run.id))
        count = len(asked.questions)
        answers = [*case.answers, *case.answers[:1] * count][:count]
        if not answers:
            return store.request_cancel(EVAL_CLIENT, run.id)
        return store.answer(EVAL_CLIENT, run.id, answers, by="eval")
    approvals = store.list_approvals(EVAL_CLIENT, run.id)
    if len(approvals) > len(case.decisions):
        return store.request_cancel(EVAL_CLIENT, run.id)
    decided, _ = store.decide(
        EVAL_CLIENT,
        run.id,
        approvals[-1].id,
        approve=case.decisions[len(approvals) - 1] == "approve",
        by="eval",
    )
    return decided


def run_case(
    case: AgentCase,
    *,
    cfg: Settings,
    provider: ChatProvider,
    store: RunStore,
    sessions: sessionmaker[Session],
    context: SemanticContext | None,
    replay: bool = True,
    update_golden: bool = False,
) -> AgentCaseResult:
    cfg = cfg.model_copy(
        update={"agent_approval_token_threshold": case.approval_token_threshold}
    )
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
        NewRun(
            EVAL_CLIENT,
            case.objective,
            case.as_of,
            plan_approval=case.plan_approval,
        ),
        max_active=1000,
    )
    started = time.perf_counter()
    run = runner.execute(cast(Run, store.claim(runner.owner, run_id=created.id)))
    while run.status in WAITING:
        run = _reply(case, store, run)
        if not run.is_terminal:
            claimed = cast(Run, store.claim(runner.owner, run_id=run.id))
            run = runner.execute(claimed)
    seconds = time.perf_counter() - started
    clarification = store.get_clarification(EVAL_CLIENT, run.id)
    asked = [q.about.value for q in clarification.questions] if clarification else []
    approvals = len(store.list_approvals(EVAL_CLIENT, run.id))
    evidence = [
        store.get_evidence(EVAL_CLIENT, run.id, e.id)
        for e in store.list_evidence(EVAL_CLIENT, run.id)
    ]
    findings = store.list_findings(EVAL_CLIENT, run.id)
    metrics = {m.id: m for m in store.list_metrics(EVAL_CLIENT, run.id)}
    with sessions() as session:
        reason = _oversight_problem(case, asked, approvals) or score(
            case, run, evidence, findings, metrics, session
        )
        evidence_matched = _evidence_matched(case, evidence, session)
        findings_matched = sum(
            _finding_problem(want, findings, metrics, session) is None
            for want in case.findings
        )
    report = None
    if run.status is RunStatus.COMPLETED:
        report = store.get_report(EVAL_CLIENT, run.id, Profile.ANALYST)
        want = case.report if replay else None
        reason = reason or score_report(want, report, update=update_golden)
    info = report.metadata.narrative if report else None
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
        seconds=round(seconds, 3),
        narrative=info.source if info else None,
        report_coverage=_coverage(report) if report else None,
        report_warnings=len(info.warnings) if info else 0,
        report_tokens=info.input_tokens + info.output_tokens if info else 0,
        asked=asked,
        approvals=approvals,
        evidence_expected=len(case.evidence),
        evidence_matched=evidence_matched,
        findings_expected=len(case.findings),
        findings_matched=findings_matched,
    )


def run(
    database_url: str,
    *,
    provider: str = "replay",
    schema: str = DEFAULT_SCHEMA,
    case_ids: list[str] | None = None,
    cases_path: Path = AGENT_CASES,
    update_golden: bool = False,
    golden_questions: bool = False,
) -> list[AgentCaseResult]:
    cases = golden_cases() if golden_questions else load_agent_cases(cases_path)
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
                    replay=live is None,
                    update_golden=update_golden,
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
    seconds = [r.seconds for r in results]
    tokens = sum(r.input_tokens + r.output_tokens for r in results)
    return {
        "cases": len(results),
        "passed": passed,
        "accuracy": round(passed / len(results), 4) if results else 0.0,
        "llm_calls": sum(r.llm_calls for r in results),
        "input_tokens": sum(r.input_tokens for r in results),
        "output_tokens": sum(r.output_tokens for r in results),
        "report_coverage": min(
            (r.report_coverage for r in results if r.report_coverage is not None),
            default=None,
        ),
        "report_warnings": sum(r.report_warnings for r in results),
        "report_tokens": sum(r.report_tokens for r in results),
        "model_narratives": sum(r.narrative == "model" for r in results),
        # What evals/thresholds.toml puts limits on.
        "task_success": share(passed, len(results)),
        "finding_correctness": share(
            sum(r.findings_matched for r in results),
            sum(r.findings_expected for r in results),
        ),
        "evidence_coverage": share(
            sum(r.evidence_matched for r in results),
            sum(r.evidence_expected for r in results),
        ),
        "replan_rate": share(sum(r.replans for r in results), len(results)),
        "tokens_per_run": share(tokens, len(results)),
        "p50_seconds": percentile(seconds, 0.5),
        "p95_seconds": percentile(seconds, 0.95),
    }


def build_report(
    results: list[AgentCaseResult],
    summary: dict[str, object],
    *,
    provider: str,
    comparison: dict[str, Any] | None,
    missed: list[str],
) -> dict[str, object]:
    """
    The JSON report. ``version`` goes up when a field changes its meaning or
    goes away, so reports of different nights can be compared.
    """
    models = {
        name: Settings.model_fields[f"llm_{name}_model"].get_default()
        for name in ("plan", "sql", "narrate")
    }
    configured = {name: os.environ.get(f"LLM_{name.upper()}_MODEL") for name in models}
    return {
        "version": REPORT_VERSION,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": os.environ.get("GITHUB_SHA"),
        "provider": provider,
        "models": {name: configured[name] or models[name] for name in models},
        "summary": summary,
        "baseline": comparison,
        "regressions": missed,
        "results": [asdict(r) for r in results],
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
    parser.add_argument(
        "--baseline",
        type=Path,
        help="evals.run's report: also ask its golden questions as analysis runs, "
        "and compare.",
    )
    parser.add_argument(
        "--thresholds",
        type=Path,
        help="Fail on these limits (evals/thresholds.toml) instead of --min-accuracy.",
    )
    parser.add_argument(
        "--update-golden",
        action="store_true",
        help="Rewrite evals/golden_reports from this run (replay only); review the "
        "diff.",
    )
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or EVAL_DATABASE_URL is required")

    results = run(
        args.database_url,
        provider=args.provider,
        schema=args.schema,
        case_ids=args.cases,
        cases_path=args.cases_file,
        update_golden=args.update_golden and args.provider == "replay",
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
        f"{summary['input_tokens']} in / {summary['output_tokens']} out tokens; "
        f"{summary['model_narratives']} reports written by the model, "
        f"{summary['report_warnings']} warnings"
    )
    comparison = None
    if args.baseline:
        golden = run(
            args.database_url,
            provider=args.provider,
            schema=args.schema,
            golden_questions=True,
        )
        comparison = compare(
            json.loads(args.baseline.read_text())["results"],
            [asdict(r) for r in golden],
        )
        for r in golden:
            if not r.passed:
                print(f"FAIL  golden {r.id:<25} {r.reason}")  # noqa: T201
        print(f"golden questions: {json.dumps(comparison)}")  # noqa: T201
    limits = Thresholds.load(args.thresholds) if args.thresholds else None
    missed = regressions(limits, summary, comparison) if limits else []
    if args.report:
        report = build_report(
            results,
            summary,
            provider=args.provider,
            comparison=comparison,
            missed=missed,
        )
        args.report.write_text(json.dumps(report, indent=2))
    if limits:
        for problem in missed:
            print(f"REGRESSION  {problem}")  # noqa: T201
        return 1 if missed else 0
    if summary["accuracy"] < args.min_accuracy:  # type: ignore[operator]
        print(f"below --min-accuracy {args.min_accuracy}")  # noqa: T201
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
