"""
Run the golden questions through the real query pipeline and score them.

    python -m evals.run --database-url URL [--provider replay|live]

- ``replay`` (CI): answers come from evals/replay.toml, so the run is
  deterministic and free. It checks the pipeline (guard, execution,
  self-correction) and the scoring, not a model.
- ``live`` (nightly, or locally): the configured provider
  (``LLM_PROVIDER``, ``OPENAI_API_KEY``, ``LLM_SQL_MODEL``) answers.

The database must be writable: the shop data is (re)seeded on every run,
in schema ``--schema`` on Postgres. Exits non-zero below
``--min-accuracy``.
"""

import argparse
import json
import os
import re
import sys
import time
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import redis
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.errors import AppError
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
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from evals import dataset
from evals.regression import percentile
from evals.scoring import rows_match

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "golden.toml"
REPLAY = HERE / "replay.toml"
CONTEXT = HERE / "context.toml"
DEFAULT_SCHEMA = "aibi_eval"
_QUESTION = re.compile(r"<question>\n(.*?)\n</question>", re.DOTALL)


@dataclass(frozen=True)
class Case:
    id: str
    question: str
    sql: str
    ordered: bool = False


def load_cases(path: Path = GOLDEN) -> list[Case]:
    data = tomllib.loads(path.read_text())
    cases = [Case(**item) for item in data["cases"]]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError(f"Duplicate case ids in {path}")
    return cases


class ReplayProvider:
    """Answers SQL generation from recorded answers, keyed by question."""

    name = "replay"

    def __init__(self, cases: list[Case], path: Path = REPLAY) -> None:
        answers = tomllib.loads(path.read_text())["answers"]
        self._answers = {c.question: list(answers.get(c.id, [])) for c in cases}

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        model: str,
        max_tokens: int,
        response_format: ResponseFormat | None = None,
    ) -> Completion:
        match = _QUESTION.search(prompt)
        remaining = self._answers.get(match.group(1) if match else "", [])
        sql = remaining.pop(0) if remaining else "SELECT 'no recorded answer'"
        answer = {"sql": sql, "tables_used": [], "assumptions": []}
        return Completion(json.dumps(answer), LLMUsage())

    def close(self) -> None:
        pass


@dataclass
class CountingProvider:
    """Counts calls and tokens per case around any provider."""

    inner: ChatProvider
    calls: int = 0
    usage: LLMUsage = field(default_factory=LLMUsage)

    @property
    def name(self) -> str:
        return self.inner.name

    def complete(self, **kwargs) -> Completion:
        completion = self.inner.complete(**kwargs)
        self.calls += 1
        self.usage += completion.usage
        return completion

    def close(self) -> None:
        self.inner.close()


@dataclass
class CaseResult:
    id: str
    passed: bool
    reason: str
    sql: str | None
    llm_calls: int
    input_tokens: int
    output_tokens: int
    # From question to checked rows, the model's time included.
    seconds: float


def eval_settings(
    database_url: str,
    schema: str,
    *,
    self_correction_attempts: int,
    semantic_context: bool,
) -> Settings:
    return Settings(
        _env_file=None,
        API_KEY="eval-harness-unused-key",
        DATABASE_URL=database_url,
        QUERYABLE_SCHEMA=schema,
        QUERYABLE_TABLES=",".join(dataset.TABLES),
        CACHE_TTL_SECONDS="0",
        SCHEMA_CACHE_TTL_SECONDS="3600",
        SELF_CORRECTION_ATTEMPTS=str(self_correction_attempts),
        SCHEMA_SAMPLE_VALUES="10" if semantic_context else "0",
        MAX_RESULT_ROWS="1000",
        OPENAI_API_KEY=os.environ.get("OPENAI_API_KEY") or None,
    )


def _rows(result) -> list[tuple]:
    return [tuple(row) for row in result]


def run_case(
    pipeline: QueryPipeline,
    counter: CountingProvider,
    session: Session,
    case: Case,
) -> CaseResult:
    expected = _rows(session.execute(text(case.sql)))
    session.rollback()
    counter.calls, counter.usage = 0, LLMUsage()
    sql: str | None = None
    started = time.perf_counter()
    try:
        response = pipeline.run(
            case.question, db=session, client_id="eval", explain=False
        )
    except AppError as exc:
        reason = f"{exc.code}: {exc.public_message}"
        passed = False
    except DBAPIError as exc:
        reason = f"database error: {str(exc.orig).splitlines()[0]}"
        passed = False
    else:
        sql = response.sql
        actual = [tuple(row.values()) for row in response.result]
        passed = rows_match(expected, actual, ordered=case.ordered)
        reason = "ok" if passed else f"wrong result: {actual[:5]!r}"
    finally:
        seconds = time.perf_counter() - started
        session.rollback()
    return CaseResult(
        id=case.id,
        passed=passed,
        reason=reason,
        sql=sql,
        llm_calls=counter.calls,
        input_tokens=counter.usage.input_tokens,
        output_tokens=counter.usage.output_tokens,
        seconds=round(seconds, 3),
    )


def run(
    database_url: str,
    *,
    provider: str = "replay",
    schema: str = DEFAULT_SCHEMA,
    self_correction_attempts: int = 1,
    semantic_context: bool = True,
    case_ids: list[str] | None = None,
) -> list[CaseResult]:
    cases = load_cases()
    if case_ids:
        cases = [c for c in cases if c.id in case_ids]
    is_postgres = make_url(database_url).get_backend_name() == "postgresql"
    seed_schema = schema if is_postgres else None

    seed_engine = create_engine(database_url)
    try:
        dataset.seed(seed_engine, seed_schema)
    finally:
        seed_engine.dispose()

    cfg = eval_settings(
        database_url,
        schema,
        self_correction_attempts=self_correction_attempts,
        semantic_context=semantic_context,
    )
    inner = ReplayProvider(cases) if provider == "replay" else build_provider(cfg)
    counter = CountingProvider(inner)
    engine = build_engine(cfg)
    pipeline = QueryPipeline(
        cfg=cfg,
        llm=LLMClient(counter, cfg),
        schema=SchemaProvider(cfg),
        guard=SQLGuard(cfg.max_result_rows),
        executor=QueryExecutor(cfg.max_result_rows),
        # Caching is off (CACHE_TTL_SECONDS=0): this client is never used.
        cache=ResultCache(redis.Redis(), cfg),
        context=SemanticContext.load(CONTEXT) if semantic_context else None,
    )
    try:
        with Session(engine) as session:
            return [run_case(pipeline, counter, session, case) for case in cases]
    finally:
        counter.close()
        engine.dispose()


def summarise(results: list[CaseResult]) -> dict[str, object]:
    passed = sum(r.passed for r in results)
    return {
        "cases": len(results),
        "passed": passed,
        "accuracy": round(passed / len(results), 4) if results else 0.0,
        "llm_calls": sum(r.llm_calls for r in results),
        "input_tokens": sum(r.input_tokens for r in results),
        "output_tokens": sum(r.output_tokens for r in results),
        "p50_seconds": percentile([r.seconds for r in results], 0.5),
        "p95_seconds": percentile([r.seconds for r in results], 0.95),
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
    parser.add_argument(
        "--self-correction-attempts",
        type=int,
        default=1,
        help="0 measures the pipeline without self-correction (FEAT-2).",
    )
    parser.add_argument(
        "--no-semantic-context",
        action="store_true",
        help="Measure without sample values and the glossary (FEAT-3).",
    )
    parser.add_argument("--case", action="append", dest="cases", help="Run one case.")
    parser.add_argument("--report", type=Path, help="Write a JSON report here.")
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or EVAL_DATABASE_URL is required")

    results = run(
        args.database_url,
        provider=args.provider,
        schema=args.schema,
        self_correction_attempts=args.self_correction_attempts,
        semantic_context=not args.no_semantic_context,
        case_ids=args.cases,
    )
    summary = summarise(results)
    for r in results:
        mark = "PASS" if r.passed else "FAIL"
        print(f"{mark}  {r.id:<28} calls={r.llm_calls}  {r.reason}")  # noqa: T201
    print(  # noqa: T201
        f"\naccuracy {summary['passed']}/{summary['cases']} "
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
