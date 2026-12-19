"""
Controls: the query audit log (audit FEAT-1), pagination (FEAT-4), the
EXPLAIN cost gate (FEAT-5) and daily token budgets (FEAT-9).
"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from agentic_data_analyst.api.deps import get_audit_log, get_cursor_signer
from agentic_data_analyst.core.errors import (
    BudgetExceededError,
    InvalidCursorError,
    QueryTooExpensiveError,
)
from agentic_data_analyst.core.startup_checks import (
    UnsafeConfigurationError,
    check_operational_settings,
)
from agentic_data_analyst.resources import build_cursor_signer
from agentic_data_analyst.services.audit import (
    AuditLog,
    audit_table,
    build_audit_log,
    outcome_code,
)
from agentic_data_analyst.services.budget import KEY_TTL_SECONDS, SpendBudget
from agentic_data_analyst.services.cursors import Cursor, CursorSigner
from agentic_data_analyst.services.query_executor import (
    CostLimits,
    QueryExecutor,
    execute_query,
)
from agentic_data_analyst.services.schema_loader import QueryScope
from agentic_data_analyst.services.sql_validator import SQLGuard
from pydantic import SecretStr, ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError

from tests.metric_helpers import metric_total
from tests.test_query_scope import make_settings


def redis_down(*_args, **_kwargs):
    raise RedisConnectionError("redis.internal unreachable")


# ---------------------------------------------------------------------------
# Daily token budgets (FEAT-9)
# ---------------------------------------------------------------------------


class Clock:
    def __init__(self, when=datetime(2026, 12, 1, 23, 59, 0, tzinfo=UTC)):
        self.now = when

    def __call__(self):
        return self.now


@pytest.fixture()
def budgets(settings, monkeypatch):
    monkeypatch.setattr(settings, "client_daily_token_budget", 100)
    monkeypatch.setattr(settings, "global_daily_token_budget", 1000)
    return settings


def test_budget_disabled_by_default(fake_redis, settings):
    budget = SpendBudget(fake_redis, settings)

    budget.record("a", 10**9)
    budget.check("a")

    assert fake_redis.keys("spend:*") == []


def test_client_budget_refuses_with_retry_after_to_midnight(fake_redis, budgets):
    budget = SpendBudget(fake_redis, budgets, clock=Clock())
    budget.check("a")
    budget.record("a", 100)
    before = metric_total("aibi.budget.denials", scope="client")

    with pytest.raises(BudgetExceededError) as exc:
        budget.check("a")

    assert exc.value.headers == {"Retry-After": "60"}
    assert metric_total("aibi.budget.denials", scope="client") - before == 1
    budget.check("b")  # other clients are unaffected
    assert 0 < fake_redis.ttl("spend:2026-12-01:client:a") <= KEY_TTL_SECONDS


def test_global_budget_is_a_circuit_breaker(fake_redis, budgets):
    budget = SpendBudget(fake_redis, budgets)
    for client in "abcdefghij":
        budget.record(client, 100)

    with pytest.raises(BudgetExceededError, match="service's daily"):
        budget.check("new-client")


def test_budgets_reset_at_midnight_utc(fake_redis, budgets):
    clock = Clock()
    budget = SpendBudget(fake_redis, budgets, clock=clock)
    budget.record("a", 500)

    clock.now = datetime(2026, 12, 2, 0, 0, 1, tzinfo=UTC)

    budget.check("a")


def test_per_client_override(fake_redis, settings, monkeypatch):
    monkeypatch.setattr(settings, "client_token_budgets", ["vip:1000", "trial:10"])
    budget = SpendBudget(fake_redis, settings)
    budget.record("trial", 10)
    budget.record("vip", 500)

    with pytest.raises(BudgetExceededError):
        budget.check("trial")
    budget.check("vip")
    budget.check("anyone-else")  # default 0: unlimited
    assert budget.limit_for("vip") == 1000


def test_budget_overrides_parse_from_env():
    cfg = make_settings(CLIENT_TOKEN_BUDGETS="vip:1000, trial:10")

    assert cfg.token_budget_overrides == {"vip": 1000, "trial": 10}


def test_pipeline_without_budget_explains_cached_answers(app, client, sample_products):
    from agentic_data_analyst.api.deps import get_spend_budget

    app.dependency_overrides[get_spend_budget] = lambda: None
    client.post("/api/v1/query", json={"question": "show all", "explain": False})

    response = client.post("/api/v1/query", json={"question": "show all"})

    assert response.json()["explanation"] == "Fake explanation."


@pytest.mark.parametrize("bad", ["vip", "vip:", ":10", "vip:ten"])
def test_malformed_budget_overrides_refused(bad):
    with pytest.raises(ValidationError, match="client_id:tokens"):
        make_settings(CLIENT_TOKEN_BUDGETS=bad)


def test_budget_check_fails_closed_without_redis(fake_redis, budgets, monkeypatch):
    monkeypatch.setattr(fake_redis, "mget", redis_down)

    with pytest.raises(RedisConnectionError):
        SpendBudget(fake_redis, budgets).check("a")


def test_budget_check_can_fail_open(fake_redis, budgets, monkeypatch, caplog):
    monkeypatch.setattr(budgets, "rate_limit_fail_open", True)
    monkeypatch.setattr(fake_redis, "mget", redis_down)

    SpendBudget(fake_redis, budgets).check("a")

    assert "failing open" in caplog.text


def test_failed_spend_recording_is_not_fatal(fake_redis, budgets, monkeypatch):
    monkeypatch.setattr(fake_redis, "pipeline", redis_down)
    before = metric_total("aibi.budget.record_failures")

    SpendBudget(fake_redis, budgets).record("a", 5)

    assert metric_total("aibi.budget.record_failures") - before == 1


def test_route_refuses_over_budget_but_serves_cache_hits(
    client, sample_products, fake_llm, budgets, monkeypatch
):
    monkeypatch.setattr(budgets, "client_daily_token_budget", 30)
    question = {"question": "show all products"}

    assert client.post("/api/v1/query", json=question).status_code == 200  # 30 tokens
    cached = client.post("/api/v1/query", json=question)
    refused = client.post("/api/v1/query", json={"question": "something new"})

    assert cached.status_code == 200
    assert refused.status_code == 429
    assert refused.json()["code"] == "budget_exceeded"
    assert int(refused.headers["Retry-After"]) > 0
    assert refused.headers["X-RateLimit-Limit"]  # rate-limit headers kept
    assert len(fake_llm.calls) == 2


def test_failed_requests_still_count_tokens(client, fake_llm, budgets, fake_redis):
    fake_llm.sql = "DROP TABLE products"

    client.post("/api/v1/query", json={"question": "drop it"})

    (key,) = fake_redis.keys("spend:*:client:test-client")
    assert int(fake_redis.get(key)) == 30  # two failed attempts, 15 each


def test_explaining_a_cached_answer_checks_the_budget(
    client, sample_products, budgets, monkeypatch
):
    monkeypatch.setattr(budgets, "client_daily_token_budget", 15)
    question = {"question": "show all products"}
    client.post("/api/v1/query", json={**question, "explain": False})  # 15 tokens

    response = client.post("/api/v1/query", json=question)

    assert response.status_code == 429


# ---------------------------------------------------------------------------
# Cursors and pagination (FEAT-4)
# ---------------------------------------------------------------------------

CURSOR = Cursor(
    client_id="a", sql="SELECT 1", offset=10, limit=10, scope_fingerprint="fp"
)


def test_cursor_round_trip():
    signer = CursorSigner(b"k" * 32, 60)

    assert signer.parse(signer.mint(CURSOR), "a") == CURSOR


@pytest.mark.parametrize(
    "mangle",
    [
        lambda t: t + "x",
        lambda t: "no-dot",
        lambda t: "!!!.!!!",
        lambda t: t.split(".")[0][:-2] + "AA." + t.split(".")[1],
    ],
)
def test_tampered_cursors_are_refused(mangle):
    signer = CursorSigner(b"k" * 32, 60)

    with pytest.raises(InvalidCursorError):
        signer.parse(mangle(signer.mint(CURSOR)), "a")


def test_cursor_signed_with_another_key_is_refused():
    token = CursorSigner(b"other" * 8, 60).mint(CURSOR)

    with pytest.raises(InvalidCursorError):
        CursorSigner(b"k" * 32, 60).parse(token, "a")


def test_expired_cursor_is_refused():
    now = [1000.0]
    signer = CursorSigner(b"k" * 32, 60, clock=lambda: now[0])
    token = signer.mint(CURSOR)
    now[0] += 61

    with pytest.raises(InvalidCursorError, match="expired"):
        signer.parse(token, "a")


def test_cursor_is_bound_to_its_client():
    signer = CursorSigner(b"k" * 32, 60)

    with pytest.raises(InvalidCursorError):
        signer.parse(signer.mint(CURSOR), "b")


def test_cursor_signer_from_settings(settings, monkeypatch):
    monkeypatch.setattr(settings, "cursor_secret", SecretStr("s" * 32))
    a, b = build_cursor_signer(settings), build_cursor_signer(settings)

    assert b.parse(a.mint(CURSOR), "a") == CURSOR  # same key: replicas agree


def test_random_cursor_key_without_a_secret(settings):
    a, b = build_cursor_signer(settings), build_cursor_signer(settings)

    with pytest.raises(InvalidCursorError):
        b.parse(a.mint(CURSOR), "a")


def ask(client, **body):
    response = client.post("/api/v1/query", json={"question": "all names", **body})
    assert response.status_code == 200, response.text
    return response.json()


def test_pages_walk_the_whole_result(client, sample_products, fake_llm):
    fake_llm.sql = "SELECT name FROM products ORDER BY name"

    first = ask(client, limit=2, explain=False)
    second = client.post("/api/v1/query/next", json={"cursor": first["next_cursor"]})

    assert [r["name"] for r in first["result"]] == ["Laptop", "Phone"]
    assert first["truncated"] is True
    page = second.json()
    assert page["result"] == [{"name": "Shoes"}]
    assert page["truncated"] is False and page["next_cursor"] is None
    assert page["sql"].endswith("AS aibi_page LIMIT 3 OFFSET 2")
    assert len(fake_llm.calls) == 1  # pages cost no LLM call


def test_middle_pages_carry_a_cursor(client, sample_products, fake_llm):
    fake_llm.sql = "SELECT name FROM products ORDER BY name"
    first = ask(client, limit=1, explain=False)

    second = client.post("/api/v1/query/next", json={"cursor": first["next_cursor"]})
    third = client.post(
        "/api/v1/query/next", json={"cursor": second.json()["next_cursor"]}
    )

    assert second.json()["result"] == [{"name": "Phone"}]
    assert third.json()["result"] == [{"name": "Shoes"}]
    assert third.json()["next_cursor"] is None


def test_query_with_its_own_limit_pages_within_it(client, sample_products, fake_llm):
    fake_llm.sql = "SELECT name FROM products ORDER BY name LIMIT 2"
    first = ask(client, limit=1, explain=False)

    second = client.post("/api/v1/query/next", json={"cursor": first["next_cursor"]})

    assert second.json()["result"] == [{"name": "Phone"}]
    assert second.json()["next_cursor"] is None


def test_cached_answers_get_a_fresh_cursor_per_client(
    app, client, sample_products, fake_llm
):
    from agentic_data_analyst.api.deps import verify_api_key
    from agentic_data_analyst.core.security import Principal

    fake_llm.sql = "SELECT name FROM products ORDER BY name"
    mine = ask(client, limit=2, explain=False)
    app.dependency_overrides[verify_api_key] = lambda: Principal("someone-else")

    theirs = ask(client, limit=2, explain=False)
    page = client.post("/api/v1/query/next", json={"cursor": theirs["next_cursor"]})
    stolen = client.post("/api/v1/query/next", json={"cursor": mine["next_cursor"]})

    assert theirs["next_cursor"] != mine["next_cursor"]
    assert page.status_code == 200
    assert stolen.status_code == 422 and stolen.json()["code"] == "invalid_cursor"
    assert len(fake_llm.calls) == 1


def test_stale_cursor_after_schema_change(
    app, client, sample_products, fake_llm, resources
):
    fake_llm.sql = "SELECT name FROM products ORDER BY name"
    first = ask(client, limit=1, explain=False)
    changed = QueryScope(schema="public", columns={"products": [("name", "TEXT")]})
    resources.schema.get = lambda db: changed  # type: ignore[method-assign]

    response = client.post("/api/v1/query/next", json={"cursor": first["next_cursor"]})

    assert response.status_code == 422
    assert "schema changed" in response.json()["detail"]


def test_pagination_needs_a_signer(app, client, sample_products, fake_llm):
    fake_llm.sql = "SELECT name FROM products ORDER BY name"
    app.dependency_overrides[get_cursor_signer] = lambda: None

    first = ask(client, limit=1, explain=False)
    response = client.post("/api/v1/query/next", json={"cursor": "x.y"})

    assert first["truncated"] is True and first["next_cursor"] is None
    assert response.status_code == 422
    assert response.json()["detail"] == "Pagination is not enabled."


def test_limit_is_bounded_by_max_result_rows(client, settings):
    response = client.post(
        "/api/v1/query",
        json={"question": "all names", "limit": settings.max_result_rows + 1},
    )

    assert response.status_code == 422
    assert "MAX_RESULT_ROWS" in response.text


def test_page_sql_keeps_the_guard_in_the_loop():
    scope = QueryScope(schema="public", columns={"t": [("a", "INT")]})
    guard = SQLGuard(10)

    assert guard.page("SELECT a FROM t", scope, limit=5, offset=10) == (
        "SELECT * FROM (SELECT a FROM t) AS aibi_page LIMIT 6 OFFSET 10"
    )
    with pytest.raises(Exception, match="Unknown table"):
        guard.page("SELECT a FROM gone", scope, limit=5, offset=0)


# ---------------------------------------------------------------------------
# Cost gate (FEAT-5)
# ---------------------------------------------------------------------------


class PlanSession:
    """A Postgres-looking session whose EXPLAIN returns a fixed plan."""

    def __init__(self, cost, rows, as_text=False):
        plan = [{"Plan": {"Total Cost": cost, "Plan Rows": rows}}]
        self.plan = json.dumps(plan) if as_text else plan
        self.calls: list[str] = []

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def rollback(self):
        self.calls.append("ROLLBACK")

    def execute(self, stmt):
        sql = str(stmt)
        self.calls.append(sql)
        plan = self.plan
        return SimpleNamespace(
            scalar_one=lambda: plan,
            fetchmany=lambda n: [],
            fetchall=lambda: [],
        )


@pytest.mark.parametrize("as_text", [False, True])
def test_cheap_query_runs(as_text):
    db = PlanSession(cost=10, rows=5, as_text=as_text)

    execute_query(db, "SELECT 1", max_rows=5, cost_limits=CostLimits(100, 100))  # type: ignore[arg-type]

    assert db.calls[2] == "EXPLAIN (FORMAT JSON) SELECT 1"
    assert db.calls[3] == "SELECT 1"


@pytest.mark.parametrize(
    "limits, match",
    [
        (CostLimits(max_cost=1000), "estimated cost 5,000 is over the limit 1,000"),
        (CostLimits(max_rows=10), "estimated rows 20 are over the limit 10"),
    ],
)
def test_expensive_query_is_refused_before_running(limits, match):
    db = PlanSession(cost=5000, rows=20)
    before = metric_total("aibi.query.cost_rejections")

    with pytest.raises(QueryTooExpensiveError, match=match):
        execute_query(db, "SELECT 1", cost_limits=limits)  # type: ignore[arg-type]

    assert "SELECT 1" not in db.calls  # never executed
    assert db.calls[-1] == "ROLLBACK"
    assert metric_total("aibi.query.cost_rejections") - before == 1


def test_disabled_gate_skips_explain():
    db = PlanSession(cost=10**9, rows=10**9)

    QueryExecutor(5, CostLimits()).run(db, "SELECT 1")  # type: ignore[arg-type]

    assert not any(c.startswith("EXPLAIN") for c in db.calls)


def test_expensive_queries_are_fed_back_for_self_correction(
    client, app, sample_products, fake_llm, monkeypatch
):
    from agentic_data_analyst.services import pipeline

    calls = []

    def run(self, db, sql, max_rows=None):
        calls.append(sql)
        if len(calls) == 1:
            raise QueryTooExpensiveError("too expensive (estimated cost 9)")
        return pipeline.QueryResult(rows=[{"n": 1}])

    monkeypatch.setattr(pipeline.QueryExecutor, "run", run)

    response = ask(client, explain=False)

    assert response["result"] == [{"n": 1}]
    assert (
        "<error>\ntoo expensive (estimated cost 9)\n</error>"
        in (fake_llm.sql_calls[1]["prompt"])
    )


# ---------------------------------------------------------------------------
# Audit log (FEAT-1)
# ---------------------------------------------------------------------------


@pytest.fixture()
def audit(app, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'audit.db'}")
    log = AuditLog(engine, None)
    log.table.metadata.create_all(engine)
    app.dependency_overrides[get_audit_log] = lambda: log
    yield log
    log.close()


def rows(log):
    with log.engine.connect() as conn:
        return [r._asdict() for r in conn.execute(select(log.table))]


def test_answered_queries_are_audited(client, sample_products, audit, settings):
    response = client.post("/api/v1/query", json={"question": "show all products"})

    (row,) = rows(audit)
    assert row["outcome"] == "ok" and row["source"] == "llm"
    assert row["endpoint"] == "query"
    assert row["client_id"] == "test-client"
    assert row["request_id"] == response.headers["x-request-id"]
    assert row["sql"] == response.json()["sql"]
    assert (row["row_count"], row["truncated"], row["attempts"]) == (3, False, 1)
    assert (row["input_tokens"], row["output_tokens"]) == (20, 10)
    assert row["question"] is None and row["question_length"] == 17
    assert row["sql_model"] == settings.llm_sql_model
    assert row["latency_ms"] >= 0


def test_questions_are_stored_only_when_logging_allows(
    client, sample_products, audit, settings, monkeypatch
):
    monkeypatch.setattr(settings, "log_questions", True)

    client.post("/api/v1/query", json={"question": "show all products"})

    assert rows(audit)[0]["question"] == "show all products"


def test_failures_and_cache_hits_are_audited(client, sample_products, audit, fake_llm):
    client.post("/api/v1/query", json={"question": "show all products"})
    client.post("/api/v1/query", json={"question": "show all products"})
    fake_llm.sql = "DROP TABLE products"
    client.post("/api/v1/query", json={"question": "drop it"})

    ok, hit, failed = rows(audit)
    assert hit["source"] == "cache" and hit["input_tokens"] == 0
    assert failed["outcome"] == "unsafe_sql" and failed["attempts"] == 2
    assert failed["sql"] is None and failed["input_tokens"] == 20


def test_pages_are_audited(client, sample_products, audit, fake_llm):
    fake_llm.sql = "SELECT name FROM products ORDER BY name"
    first = ask(client, limit=2, explain=False)

    client.post("/api/v1/query/next", json={"cursor": first["next_cursor"]})

    page = rows(audit)[1]
    assert (page["endpoint"], page["source"], page["row_count"]) == ("next", "page", 1)
    assert page["question_sha256"] is None


def test_audit_write_failure_does_not_fail_the_request(
    client, sample_products, audit, caplog
):
    audit.table.metadata.drop_all(audit.engine)
    before = metric_total("aibi.audit.failures")

    response = client.post("/api/v1/query", json={"question": "show all products"})

    assert response.status_code == 200
    assert "Audit log write failed" in caplog.text
    assert metric_total("aibi.audit.failures") - before == 1


@pytest.mark.parametrize(
    "exc, code",
    [
        (QueryTooExpensiveError(), "query_too_expensive"),
        (
            OperationalError("x", {}, SimpleNamespace(pgcode="57014")),  # type: ignore[arg-type]
            "query_timeout",
        ),
        (RedisConnectionError(), "dependency_unavailable"),
        (SimpleNamespace(code="x"), "x"),
        (RuntimeError(), "internal_error"),
    ],
)
def test_outcome_codes(exc, code):
    assert outcome_code(exc) == code  # type: ignore[arg-type]


def test_audit_log_is_built_only_when_configured(settings, monkeypatch):
    assert build_audit_log(settings) is None

    monkeypatch.setattr(settings, "audit_database_url", "sqlite://")
    log = build_audit_log(settings)

    assert log is not None and log.table.schema is None
    log.close()


def test_postgres_audit_log_uses_the_audit_schema(settings, monkeypatch):
    monkeypatch.setattr(
        settings, "audit_database_url", "postgresql+psycopg2://w:p@db.internal/x"
    )

    log = build_audit_log(settings)

    assert log is not None and log.table.schema == "audit"
    assert log.engine.pool.size() == 2  # type: ignore[attr-defined]
    log.close()


def test_audit_table_matches_the_role_script():
    from pathlib import Path

    script = (Path(__file__).parents[1] / "example" / "audit_role.sql").read_text()

    for column in audit_table("audit").columns:
        assert (
            f"  {column.name} " in script
            or f"ADD COLUMN IF NOT EXISTS {column.name} " in script
        ), column.name


# ---------------------------------------------------------------------------
# Startup checks
# ---------------------------------------------------------------------------


def test_short_cursor_secret_refused():
    with pytest.raises(UnsafeConfigurationError, match="CURSOR_SECRET"):
        check_operational_settings(make_settings(CURSOR_SECRET="short"))


def test_production_warns_about_missing_secret_and_audit(caplog):
    check_operational_settings(make_settings(ENV="production"))

    assert "CURSOR_SECRET is not set" in caplog.text
    assert "AUDIT_DATABASE_URL is not set" in caplog.text


def test_production_with_both_configured_is_quiet(caplog):
    check_operational_settings(
        make_settings(
            ENV="production",
            CURSOR_SECRET="s" * 32,
            AUDIT_DATABASE_URL="postgresql://w:p@h/db",
        )
    )

    assert caplog.text == ""


def test_audit_schema_must_be_an_identifier():
    with pytest.raises(ValidationError, match="plain SQL identifiers"):
        make_settings(AUDIT_SCHEMA="audit; drop")
