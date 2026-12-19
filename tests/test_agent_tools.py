"""
The agent's tools (agent backlog TOOL-1 to TOOL-4, EVD-1, EVD-3): the
registry, the closed error set, the result contract, ``describe_scope``,
``ask_data`` and the evidence summaries, plus invariant I-1 (no tool,
planner or summary module can reach the database except through the
query pipeline).
"""

import ast
import contextlib
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from agentic_data_analyst.agent.models import Column, Evidence, Step, StepStatus
from agentic_data_analyst.agent.summary import summarise, summarise_failure
from agentic_data_analyst.agent.tools import (
    REPLANNABLE,
    AskData,
    DescribeScope,
    ToolContext,
    ToolError,
    ToolErrorCode,
    ToolRegistry,
    default_registry,
    tool_error,
)
from agentic_data_analyst.agent.tools.ask_data import AskDataInput, json_value, rephrase
from agentic_data_analyst.agent.tools.contract import (
    Expects,
    check_contract,
    column_types,
)
from agentic_data_analyst.core.errors import (
    AppError,
    QueryTimeoutError,
    RunStoppedError,
    UnsafeSQLError,
)
from agentic_data_analyst.schemas.query import QueryResponse
from agentic_data_analyst.services.pipeline import RunRecord
from agentic_data_analyst.services.semantic_context import SemanticContext
from pydantic import BaseModel, ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import OperationalError

ROOT = Path(__file__).resolve().parents[1] / "agentic_data_analyst" / "agent"
NOW = datetime(2026, 1, 1, tzinfo=UTC)

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class FakeScope:
    description: str = "Table products: name (text), revenue (number)"


@dataclass
class FakePipeline:
    """Answers each question with the next of ``results`` (rows or an error)."""

    results: list[Any] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    context: SemanticContext = field(
        default_factory=lambda: SemanticContext(glossary=(("revenue", "sales"),))
    )

    def scope(self, db, client_id):
        return FakeScope()

    def run(self, question, *, db, client_id, explain, record: RunRecord):
        self.questions.append(question)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        rows, truncated = result if isinstance(result, tuple) else (result, False)
        record.source = "cache"
        record.scope_fingerprint = "scope-fp"
        record.context_fingerprint = "context-fp"
        record.executed_at = NOW - timedelta(hours=1)
        record.sql_model = "model-x"
        return QueryResponse(
            sql="SELECT 1",
            result=rows,
            row_count=len(rows),
            truncated=truncated,
            explanation=None,
            assumptions=["Revenue is sales."],
        )


def make_ctx(settings, pipeline, **overrides) -> ToolContext:
    saved: list[Evidence] = []
    metrics: list[Any] = []
    checks: list[int] = []
    values: dict[str, Any] = {
        "cfg": settings,
        "client_id": "acme",
        "run_id": "run-1",
        "step_id": "s1",
        "as_of": date(2025, 12, 31),
        "deadline": NOW + timedelta(minutes=1),
        "clock": lambda: NOW,
        "sessions": contextlib.nullcontext,
        "pipeline": pipeline,
        "audit": None,
        "checkpoint": lambda: checks.append(1),
        "save_evidence": saved.append,
        "load_step": {}.__getitem__,
        "save_metrics": metrics.extend,
        "may_follow_up": False,
    }
    values.update(overrides)
    ctx = ToolContext(**values)
    ctx.saved = saved  # type: ignore[attr-defined]
    ctx.metrics = metrics  # type: ignore[attr-defined]
    ctx.checks = checks  # type: ignore[attr-defined]
    return ctx


MONTHLY = [
    {"month": "2025-07", "country": "Kenya", "revenue": Decimal("10.50")},
    {"month": "2025-07", "country": "Uganda", "revenue": Decimal("4")},
    {"month": "2025-08", "country": "Kenya", "revenue": Decimal("12")},
]
MONTHLY_EXPECTS = Expects(period="month", segment="country", measure="revenue")

# ---------------------------------------------------------------------------
# Registry and errors
# ---------------------------------------------------------------------------


def test_the_default_registry_has_the_read_only_tools():
    registry = default_registry()

    assert registry.names == ["describe_scope", "ask_data", "compute"]
    assert "ask_data" in registry and "forecast" not in registry
    catalogue = registry.catalogue()
    assert "ask_data: Answers one question" in catalogue
    assert '"question"' in catalogue and '"expects"' in catalogue
    assert "$ref" not in catalogue and "title" not in catalogue  # inlined
    assert '"period"' in catalogue


def test_the_registry_refuses_tools_with_side_effects_and_duplicates():
    class Writer(DescribeScope):
        name = "writer"
        side_effects = "writes"

    with pytest.raises(ValueError, match="side effects"):
        ToolRegistry([Writer()])
    with pytest.raises(ValueError, match="already registered"):
        ToolRegistry([AskData(), AskData()])


@pytest.mark.parametrize("tool", default_registry().names)
def test_tool_contract(tool):
    """Every tool: typed models, a bounded timeout, no SQL input (I-1)."""
    instance = default_registry().get(tool)

    assert issubclass(instance.input_model, BaseModel)
    assert issubclass(instance.output_model, BaseModel)
    assert instance.side_effects == "none"
    assert 0 < instance.timeout_seconds <= 300
    assert instance.input_model.model_config.get("extra") == "forbid"
    fields = set(instance.input_model.model_fields)
    assert not fields & {"sql", "query", "statement"}
    with pytest.raises(ValidationError):
        instance.input_model.model_validate({"sql": "SELECT 1"})


def test_tool_error_maps_failures_to_the_closed_set():
    known = ToolError(ToolErrorCode.CONTRACT_MISMATCH, "shape")
    db_error = OperationalError("SELECT 1", {}, Exception("server closed"))

    assert tool_error(known) is known
    assert tool_error(QueryTimeoutError()).code is ToolErrorCode.QUERY_TIMEOUT
    assert tool_error(UnsafeSQLError("no")).code is ToolErrorCode.UNSAFE_SQL
    assert tool_error(db_error).code is ToolErrorCode.QUERY_FAILED
    assert tool_error(RedisConnectionError()).code is (
        ToolErrorCode.DEPENDENCY_UNAVAILABLE
    )
    assert tool_error(RuntimeError()) is None
    assert tool_error(RunStoppedError("cancelled", "stop")) is None

    class Odd(AppError):
        code = "not_a_tool_error"

    assert tool_error(Odd()) is None


def test_replannable_errors():
    assert ToolError(ToolErrorCode.QUERY_FAILED, "x").replannable
    assert not ToolError(ToolErrorCode.LLM_UNAVAILABLE, "x").replannable
    assert ToolErrorCode.BUDGET_EXCEEDED not in REPLANNABLE


def test_check_time(settings):
    ctx = make_ctx(settings, FakePipeline(), deadline=NOW)

    with pytest.raises(ToolError, match="ran out of time") as caught:
        ctx.check_time()
    assert caught.value.code is ToolErrorCode.QUERY_TIMEOUT


# ---------------------------------------------------------------------------
# The result contract
# ---------------------------------------------------------------------------


def test_contract_maps_columns_to_roles():
    check = check_contract(MONTHLY, truncated=False, expects=MONTHLY_EXPECTS)

    assert check.problem is None
    assert check.roles == {
        "period": "month",
        "measure": "revenue",
        "segment": "country",
    }


def test_no_expectations_or_no_rows_fit_any_contract():
    assert check_contract(MONTHLY, truncated=True, expects=Expects()).problem is None
    assert check_contract([], truncated=False, expects=MONTHLY_EXPECTS).roles == {}


def test_a_truncated_result_never_fits():
    check = check_contract(MONTHLY, truncated=True, expects=MONTHLY_EXPECTS)

    assert "cut off after 3 rows" in check.problem


@pytest.mark.parametrize(
    "rows, expects, problem",
    [
        (
            [{"country": "Kenya", "revenue": 1}],
            Expects(period="month", measure="revenue"),
            "no period column",
        ),
        (
            [{"month": "2025-07", "country": "Kenya"}],
            Expects(period="month", measure="revenue"),
            "no measure column: expected a column of numbers for the revenue",
        ),
        (
            [{"month": "2025-07", "revenue": 1}],
            Expects(segment="country", period="month"),
            "no segment column",
        ),
        (
            [{"month": "July", "revenue": 1}],
            Expects(period="month", measure="revenue"),
            "no period column",
        ),
        (
            [{"a": 1, "b": 2}],
            Expects(measure="revenue"),
            "several columns could be the measure (a, b)",
        ),
        (
            [{"revenue": 1}, {"revenue": 2}],
            Expects(measure="revenue"),
            "expected a single revenue value, got 2 rows",
        ),
        (
            [
                {"month": "2025-07", "country": "Kenya", "revenue": 1},
                {"month": "2025-07", "country": "Kenya", "revenue": 2},
            ],
            MONTHLY_EXPECTS,
            "more than one row per (month, country)",
        ),
    ],
)
def test_contract_problems(rows, expects, problem):
    assert problem in check_contract(rows, truncated=False, expects=expects).problem


def test_a_single_value_fits_a_measure_alone():
    check = check_contract(
        [{"total": Decimal(5)}], truncated=False, expects=Expects(measure="revenue")
    )

    assert check.roles == {"measure": "total"}


def test_a_name_match_decides_between_candidates():
    rows = [{"month": "2025-07", "orders": 3, "revenue": Decimal(1)}]

    check = check_contract(
        rows, truncated=False, expects=Expects(period="month", measure="revenue")
    )

    assert check.roles == {"period": "month", "measure": "revenue"}


@pytest.mark.parametrize(
    "value, hint, fits",
    [
        (date(2025, 7, 1), "month", True),
        (datetime(2025, 7, 1, 12), "day", True),
        ("2025-07-01T00:00:00+00:00", "day", True),
        ("2025-Q3", "quarter", True),
        ("2025", "year", True),
        (2025, "year", True),
        (2025, "month", False),
        (True, "year", False),
        (None, "month", False),  # all null: no period
    ],
)
def test_period_values(value, hint, fits):
    rows = [{"p": value, "n": 1}]
    check = check_contract(
        rows, truncated=False, expects=Expects(period=hint, measure="n")
    )

    assert (check.problem is None) is fits


def test_column_types():
    rows = [
        {"n": 1, "t": "a", "d": date(2025, 1, 1), "b": True, "z": None, "m": 1},
        {"n": 2.5, "t": None, "d": None, "b": False, "z": None, "m": "x"},
    ]

    assert column_types(rows) == {
        "n": "number",
        "t": "text",
        "d": "date",
        "b": "boolean",
        "z": "null",
        "m": "text",  # mixed
    }
    assert column_types([]) == {}


# ---------------------------------------------------------------------------
# describe_scope
# ---------------------------------------------------------------------------


def test_describe_scope(settings):
    ctx = make_ctx(settings, FakePipeline())

    output = DescribeScope().run(DescribeScope.input_model(), ctx)

    assert output.description.startswith("Table products")
    assert output.glossary == "- revenue: sales"
    assert ctx.checks == [1]


def test_describe_scope_shows_only_the_clients_narrowed_scope(settings):
    """A narrowed client never sees hidden tables, columns or values."""
    from agentic_data_analyst.services.llm_client import LLMClient
    from agentic_data_analyst.services.pipeline import QueryPipeline

    from tests.fakes import FakeProvider
    from tests.test_access_policy import SCOPE, policy

    class Schema:
        def get(self, db):
            return SCOPE

    pipeline = QueryPipeline(
        cfg=settings,
        llm=LLMClient(FakeProvider(), settings),
        schema=Schema(),  # type: ignore[arg-type]
        guard=None,  # type: ignore[arg-type]
        executor=None,  # type: ignore[arg-type]
        cache=None,  # type: ignore[arg-type]
        access=policy(
            narrow={"tables": ["orders"], "redacted_columns": ["orders.region"]}
        ),
    )

    narrow = (
        DescribeScope()
        .run(
            DescribeScope.input_model(),
            make_ctx(settings, pipeline, client_id="narrow"),
        )
        .description
    )
    full = (
        DescribeScope()
        .run(
            DescribeScope.input_model(), make_ctx(settings, pipeline, client_id="other")
        )
        .description
    )

    assert "orders" in narrow and "Checkouts" in narrow
    for hidden in ("customers", "secrets", "Hidden", "email", "region", "'EU'"):
        assert hidden not in narrow, hidden
    assert "secrets" in full and "region" in full


# ---------------------------------------------------------------------------
# ask_data
# ---------------------------------------------------------------------------


def test_ask_data_stores_evidence_with_provenance(settings):
    pipeline = FakePipeline(results=[MONTHLY])
    ctx = make_ctx(settings, pipeline)
    args = AskDataInput(
        question="Revenue per country per month", expects=MONTHLY_EXPECTS
    )

    output = AskData().run(args, ctx)

    (evidence,) = ctx.saved
    assert output.evidence_id == evidence.id
    assert (output.contract_attempts, output.source) == (1, "cache")
    assert output.roles == {
        "period": "month",
        "measure": "revenue",
        "segment": "country",
    }
    assert [(c.name, c.type) for c in output.columns] == [
        ("month", "text"),
        ("country", "text"),
        ("revenue", "number"),
    ]
    assert evidence.rows[0] == {
        "month": "2025-07",
        "country": "Kenya",
        "revenue": "10.50",
    }
    assert (evidence.scope_fingerprint, evidence.context_fingerprint) == (
        "scope-fp",
        "context-fp",
    )
    assert evidence.sql_model == "model-x"
    assert evidence.executed_at == NOW - timedelta(hours=1)
    assert evidence.created_at == NOW
    assert evidence.assumptions == ("Revenue is sales.",)
    assert evidence.size_bytes > len("SELECT 1")
    assert (evidence.run_id, evidence.client_id, evidence.step_id) == (
        "run-1",
        "acme",
        "s1",
    )


def test_ask_data_rephrases_once_when_the_shape_is_wrong(settings):
    duplicated = [*MONTHLY, MONTHLY[0]]
    pipeline = FakePipeline(results=[duplicated, MONTHLY])
    ctx = make_ctx(settings, pipeline)
    args = AskDataInput(
        question="Revenue per country per month", expects=MONTHLY_EXPECTS
    )

    output = AskData().run(args, ctx)

    assert output.contract_attempts == 2
    first, second = pipeline.questions
    assert first == "Revenue per country per month"
    assert second.startswith(first + "\n\nThe previous answer didn't fit: more than")
    assert output.question == second
    assert len(ctx.checks) == 2  # a checkpoint before each attempt


def test_ask_data_fails_with_contract_mismatch_after_the_rephrase(settings):
    pipeline = FakePipeline(results=[(MONTHLY, True), (MONTHLY, True)])
    ctx = make_ctx(settings, pipeline)
    args = AskDataInput(
        question="Revenue per country per month", expects=MONTHLY_EXPECTS
    )

    with pytest.raises(ToolError) as caught:
        AskData().run(args, ctx)

    assert caught.value.code is ToolErrorCode.CONTRACT_MISMATCH
    assert "cut off" in caught.value.message
    assert ctx.saved == []


def test_ask_data_maps_pipeline_errors(settings):
    ctx = make_ctx(settings, FakePipeline(results=[UnsafeSQLError("Unknown table.")]))

    with pytest.raises(ToolError) as caught:
        AskData().run(AskDataInput(question="Anything?"), ctx)

    assert caught.value.code is ToolErrorCode.UNSAFE_SQL
    assert caught.value.message == "Unknown table."


@pytest.mark.parametrize(
    "error", [RunStoppedError("cancelled", "stop"), RuntimeError("bug")]
)
def test_ask_data_reraises_stops_and_bugs(settings, error):
    ctx = make_ctx(settings, FakePipeline(results=[error]))

    with pytest.raises(type(error)):
        AskData().run(AskDataInput(question="Anything?"), ctx)


def test_ask_data_stops_past_its_deadline(settings):
    pipeline = FakePipeline(results=[MONTHLY])
    ctx = make_ctx(settings, pipeline, deadline=NOW)

    with pytest.raises(ToolError, match="ran out of time"):
        AskData().run(AskDataInput(question="Anything?"), ctx)
    assert pipeline.questions == []


def test_ask_data_takes_no_sql():
    with pytest.raises(ValidationError):
        AskDataInput.model_validate({"question": "Hi there", "sql": "SELECT 1"})
    with pytest.raises(ValidationError):
        AskDataInput.model_validate({"question": "x" * 501})
    with pytest.raises(ValidationError):
        AskDataInput.model_validate({"question": "Hi there", "expects": {"x": "y"}})


def test_json_value():
    uid = UUID(int=1)

    assert json_value(Decimal("1.10")) == "1.10"
    assert json_value(date(2025, 1, 2)) == "2025-01-02"
    assert json_value(time(3, 4)) == "03:04:00"
    assert json_value(b"\x01") == "01"
    assert json_value(uid) == str(uid)
    assert json_value(3) == 3


def test_rephrase():
    assert rephrase("Q?", "bad") == "Q?\n\nThe previous answer didn't fit: bad."


# ---------------------------------------------------------------------------
# Evidence summaries (EVD-3)
# ---------------------------------------------------------------------------


def evidence(rows, **overrides) -> Evidence:
    values: dict[str, Any] = {
        "id": "e1",
        "run_id": "r1",
        "client_id": "acme",
        "step_id": "s1",
        "question": "Revenue per month",
        "sql": "SELECT 1",
        "assumptions": (),
        "columns": (Column("month", "text"), Column("revenue", "number")),
        "rows": tuple(rows),
        "row_count": len(rows),
        "truncated": False,
        "source": "llm",
        "executed_at": NOW,
        "scope_fingerprint": "s",
        "context_fingerprint": "c",
        "sql_model": None,
        "size_bytes": 1,
        "created_at": NOW,
        "roles": {"period": "month", "measure": "revenue"},
    }
    values.update(overrides)
    return Evidence(**values)


MONTH_ROWS = [{"month": f"2025-{m:02}", "revenue": f"{m}.10"} for m in range(1, 13)]


def test_summary_shows_edges_and_exact_totals():
    text = summarise(evidence(MONTH_ROWS), max_chars=2000)

    assert text.startswith("<evidence>") and text.endswith("</evidence>")
    assert "step s1: Revenue per month" in text
    assert "roles: period=month, measure=revenue" in text
    assert "revenue: min 1.10, max 12.10, sum 79.20" in text  # exact
    assert "2025-01" in text and "2025-12" in text
    assert "… 6 more rows …" in text and "2025-06" not in text


def test_summary_shrinks_to_fit():
    full = summarise(evidence(MONTH_ROWS), max_chars=2000)
    small = summarise(evidence(MONTH_ROWS), max_chars=250)
    tiny = summarise(evidence(MONTH_ROWS), max_chars=60)

    assert len(small) < len(full) and "rows:" not in small
    assert "sum 79.20" in small  # the totals stay; the rows go first
    assert "(summary cut)" in tiny
    assert len(tiny) <= 60 + len("<evidence>\n\n</evidence>")


def test_summary_of_odd_results():
    rows = [{"month": None, "revenue": None}, {"month": "x", "revenue": "n/a"}]
    text = summarise(
        evidence(rows, columns=(), roles={}, truncated=True, row_count=1000),
        max_chars=2000,
    )

    assert "columns: (none)" in text and "roles:" not in text
    assert "row_count: 1000 (truncated: more rows exist)" in text
    assert "numeric columns" not in text
    assert "numeric columns" not in summarise(
        evidence(rows, columns=(Column("revenue", "number"),)), max_chars=2000
    )
    assert "rows:" not in summarise(evidence([]), max_chars=2000)


def test_failure_summary():
    step = Step(
        run_id="r1",
        step_id="s2",
        position=0,
        tool="ask_data",
        input={"question": "Revenue by region?"},
        status=StepStatus.FAILED,
        started_at=NOW,
        error_code="query_failed",
        error_message="Column region does not exist.",
    )

    text = summarise_failure(step, max_chars=2000)

    assert text.startswith("<failed_step>")
    assert "step s2 (ask_data) failed: query_failed: Column region" in text
    assert "question: Revenue by region?" in text
    scope = Step(**{**step.__dict__, "input": {}, "tool": "describe_scope"})
    assert "question:" not in summarise_failure(scope, max_chars=2000)
    computed = Step(
        **{**step.__dict__, "input": {"op": "total", "input": "s1"}, "tool": "compute"}
    )
    assert 'input: {"op":"total","input":"s1"}' in summarise_failure(
        computed, max_chars=2000
    )


# ---------------------------------------------------------------------------
# Invariant I-1: data access only through the query pipeline
# ---------------------------------------------------------------------------

FORBIDDEN_MODULES = (
    "sqlalchemy",
    "psycopg",
    "psycopg2",
    "agentic_data_analyst.services.query_executor",
    "agentic_data_analyst.services.sql_validator",
    "agentic_data_analyst.db",
)


def _agent_modules() -> list[Path]:
    return [
        *sorted((ROOT / "tools").glob("*.py")),
        ROOT / "findings.py",
        ROOT / "periods.py",
        ROOT / "planner.py",
        ROOT / "validation.py",
        ROOT / "summary.py",
    ]


MCP = ROOT.parent / "mcp_server"


@pytest.mark.parametrize(
    "path",
    [*_agent_modules(), *sorted(MCP.glob("*.py"))],
    ids=lambda p: f"{p.parent.name}/{p.name}",
)
def test_tools_and_planner_cannot_reach_the_database(path):
    """Invariant I-1, for the agent's tools and planner and the MCP server."""
    tree = ast.parse(path.read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr not in {"execute", "exec_driver_sql"}, path.name
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id != "text", path.name

    bad = {
        name
        for name in imported
        for forbidden in FORBIDDEN_MODULES
        if name == forbidden or name.startswith(forbidden + ".")
    }
    # These may name the session type and translate driver errors; the
    # MCP server also builds the engine's sessions (its stdio process).
    allowed = (
        {"sqlalchemy.exc", "sqlalchemy.orm", "agentic_data_analyst.db.errors"}
        if path.name == "base.py" or path.parent == MCP
        else set()
    )
    if path.name == "__main__.py":
        allowed.add("agentic_data_analyst.db.session")
    assert bad <= allowed, f"{path.name} imports {sorted(bad - allowed)}"
