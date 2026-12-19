"""
Accuracy features: self-correction (audit FEAT-2) and semantic context
(FEAT-3).
"""

import json
from types import SimpleNamespace

import pytest
from agentic_data_analyst.api.deps import get_semantic_context
from agentic_data_analyst.services.cache import ResultCache
from agentic_data_analyst.services.pipeline import MAX_ERROR_FEEDBACK, db_error_feedback
from agentic_data_analyst.services.schema_loader import (
    QueryScope,
    _table_comment,
    load_query_scope,
)
from agentic_data_analyst.services.semantic_context import (
    MAX_EXAMPLES,
    MAX_GLOSSARY_TERMS,
    SemanticContext,
    SemanticContextError,
)
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from tests.fakes import FakeProvider
from tests.metric_helpers import metric_total

QUESTION = {"question": "show all products", "explain": False}


class Sequence(FakeProvider):
    """Answers successive SQL-generation calls from a list."""

    def __init__(self, answers):
        super().__init__()
        self.answers = list(answers)

    def complete(self, **kwargs):
        if kwargs.get("response_format") is not None:
            self.sql = self.answers.pop(0)
        return super().complete(**kwargs)


@pytest.fixture()
def answers(app, settings):
    """Install a provider that answers SQL calls from the given list."""
    from agentic_data_analyst.api.deps import get_llm
    from agentic_data_analyst.services.llm_client import LLMClient

    def install(*sql):
        provider = Sequence(sql)
        app.dependency_overrides[get_llm] = lambda: LLMClient(provider, settings)
        return provider

    return install


# ---------------------------------------------------------------------------
# Self-correction
# ---------------------------------------------------------------------------


def test_guard_rejection_is_fed_back_and_fixed(client, sample_products, answers):
    provider = answers("SELECT * FROM sales", "SELECT name FROM products")
    before = metric_total("aibi.query.corrections", outcome="fixed")

    response = client.post("/api/v1/query", json=QUESTION)

    assert response.status_code == 200
    assert response.json()["row_count"] == 3
    retry_prompt = provider.sql_calls[1]["prompt"]
    assert "<previous_sql>\nSELECT * FROM sales\n</previous_sql>" in retry_prompt
    assert "<error>\nUnknown table 'sales'.\n</error>" in retry_prompt
    assert retry_prompt.rstrip().endswith("</question>")
    assert metric_total("aibi.query.corrections", outcome="fixed") - before == 1


def test_database_error_is_fed_back_and_fixed(client, sample_products, answers):
    provider = answers("SELECT colour FROM products", "SELECT name FROM products")

    response = client.post("/api/v1/query", json=QUESTION)

    assert response.status_code == 200
    assert response.json()["result"][0] == {"name": "Laptop"}
    assert "no such column: colour" in provider.sql_calls[1]["prompt"]


def test_gives_up_after_the_configured_attempts(client, answers, settings, monkeypatch):
    monkeypatch.setattr(settings, "self_correction_attempts", 2)
    provider = answers("SELECT * FROM a", "SELECT * FROM b", "SELECT * FROM c")
    before = metric_total("aibi.query.corrections", outcome="failed")

    response = client.post("/api/v1/query", json=QUESTION)

    assert response.status_code == 422
    assert response.json()["detail"] == "Unknown table 'c'."
    assert len(provider.sql_calls) == 3
    assert metric_total("aibi.query.corrections", outcome="failed") - before == 1


def test_zero_attempts_disables_self_correction(client, answers, settings, monkeypatch):
    monkeypatch.setattr(settings, "self_correction_attempts", 0)
    provider = answers("SELECT colour FROM products")

    response = client.post("/api/v1/query", json=QUESTION)

    assert response.status_code == 422
    assert response.json()["code"] == "query_failed"
    assert len(provider.sql_calls) == 1


def test_timeouts_are_not_retried(client, app, answers):
    from agentic_data_analyst.api import deps
    from agentic_data_analyst.services.pipeline import QueryPipeline
    from agentic_data_analyst.services.sql_validator import SQLGuard
    from fastapi import Depends

    provider = answers("SELECT name FROM products")
    timeout = OperationalError("SELECT", {}, SimpleNamespace(pgcode="57014"))

    class TimingOut:
        def run(self, db, sql, max_rows=None):
            raise timeout

    def pipeline_with_timeout(
        cfg=Depends(deps.get_app_settings),
        llm=Depends(deps.get_llm),
        schema=Depends(deps.get_schema_provider),
        cache=Depends(deps.get_result_cache),
    ):
        return QueryPipeline(
            cfg=cfg,
            llm=llm,
            schema=schema,
            guard=SQLGuard(cfg.max_result_rows),
            executor=TimingOut(),  # type: ignore[arg-type]
            cache=cache,
        )

    app.dependency_overrides[deps.get_query_pipeline] = pipeline_with_timeout

    response = client.post("/api/v1/query", json=QUESTION)

    assert response.status_code == 504
    assert len(provider.sql_calls) == 1


def test_db_error_feedback_prefers_the_primary_message():
    diag = SimpleNamespace(message_primary='column "x"\n does not exist')
    exc = OperationalError("SELECT", {}, SimpleNamespace(diag=diag))

    assert db_error_feedback(exc) == 'column "x" does not exist'


def test_db_error_feedback_is_bounded():
    exc = OperationalError("SELECT", {}, Exception("e" * 1000))

    assert len(db_error_feedback(exc)) == MAX_ERROR_FEEDBACK


# ---------------------------------------------------------------------------
# Semantic context file
# ---------------------------------------------------------------------------

CONTEXT_TOML = """
[glossary]
revenue = "Sum of quantity * unit_price over completed orders."

[[examples]]
question = "How many products are there?"
sql = "SELECT COUNT(*) FROM products"
"""


def test_context_loads_from_toml(tmp_path):
    path = tmp_path / "context.toml"
    path.write_text(CONTEXT_TOML)

    context = SemanticContext.load(path)

    assert context.glossary_text == (
        "- revenue: Sum of quantity * unit_price over completed orders."
    )
    assert context.examples_text == (
        "Question: How many products are there?\nSQL: SELECT COUNT(*) FROM products"
    )


def test_no_file_means_empty_context():
    assert SemanticContext.load(None) == SemanticContext()


@pytest.mark.parametrize(
    "data, match",
    [
        ({"glossaries": {}}, "Unknown sections"),
        ({"glossary": {"a": 1}}, "map terms to strings"),
        ({"glossary": ["a"]}, "map terms to strings"),
        (
            {"glossary": {f"t{i}": "d" for i in range(MAX_GLOSSARY_TERMS + 1)}},
            "more than",
        ),
        ({"examples": {"question": "q"}}, "list of at most"),
        (
            {"examples": [{"question": "q", "sql": "SELECT 1"}] * (MAX_EXAMPLES + 1)},
            "list of at most",
        ),
        ({"examples": [{"question": "q"}]}, "Example 1 needs"),
        ({"examples": [{"question": " ", "sql": "SELECT 1"}]}, "Example 1 needs"),
        ({"examples": ["SELECT 1"]}, "Example 1 needs"),
        ({"examples": [{"question": "q", "sql": "DROP TABLE t"}]}, "rejected"),
    ],
)
def test_malformed_context_is_refused(data, match):
    with pytest.raises(SemanticContextError, match=match):
        SemanticContext.from_mapping(data)


@pytest.mark.parametrize("content", [None, "glossary = ["])
def test_unreadable_context_file_is_refused(tmp_path, content):
    path = tmp_path / "context.toml"
    if content is not None:
        path.write_text(content)

    with pytest.raises(SemanticContextError, match="Can't read"):
        SemanticContext.load(path)


def test_context_reaches_the_prompt_and_the_cache_key(
    app, client, sample_products, fake_llm, fake_redis, settings
):
    context = SemanticContext.from_mapping(
        {
            "glossary": {"big": "revenue over 1000"},
            "examples": [{"question": "count them", "sql": "SELECT COUNT(*) FROM t"}],
        }
    )
    app.dependency_overrides[get_semantic_context] = lambda: context

    client.post("/api/v1/query", json=QUESTION)

    prompt = fake_llm.sql_calls[0]["prompt"]
    assert "<glossary>\n- big: revenue over 1000\n</glossary>" in prompt
    assert (
        "<examples>\nQuestion: count them\nSQL: SELECT COUNT(*) FROM t\n</examples>"
        in prompt
    )
    assert prompt.index("<examples>") < prompt.index("<question>")
    cache = ResultCache(fake_redis, settings)
    assert context.fingerprint != SemanticContext().fingerprint
    assert cache.key("q", "scope", context.fingerprint) != cache.key(
        "q", "scope", SemanticContext().fingerprint
    )


def test_cache_get_skips_redis_when_disabled(fake_redis, settings, monkeypatch):
    monkeypatch.setattr(settings, "cache_ttl_seconds", 0)
    fake_redis.set("query_cache:k", json.dumps({"a": 1}))

    assert ResultCache(fake_redis, settings).get("query_cache:k") is None


# ---------------------------------------------------------------------------
# Schema enrichment
# ---------------------------------------------------------------------------


@pytest.fixture()
def shop_db():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        for ddl in [
            "CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT,"
            " segment VARCHAR(20), email TEXT, notes TEXT)",
            "CREATE TABLE orders (id INTEGER PRIMARY KEY,"
            " customer_id INTEGER REFERENCES customers(id),"
            " status TEXT, total REAL)",
            "CREATE TABLE secrets (id INTEGER PRIMARY KEY,"
            " customer_id INTEGER REFERENCES customers(id))",
        ]:
            conn.execute(text(ddl))
        conn.execute(
            text(
                "INSERT INTO customers VALUES"
                " (1, 'Ann', 'SMB', 'a@x.io', 'x'),"
                " (2, 'Bob', 'Enterprise', 'b@x.io', :long),"
                " (3, 'Cy', NULL, 'c@x.io', NULL)"
            ),
            {"long": "y" * 100},
        )
        conn.execute(
            text(
                "INSERT INTO orders VALUES (1, 1, 'completed', 10),"
                " (2, 1, 'cancelled', 5), (3, 2, 'completed', 7)"
            )
        )
    # Bound to the engine, like the app's sessions: sampling uses its own
    # connections.
    with Session(engine) as session:
        yield session
    engine.dispose()


def make_cfg(settings, **overrides):
    return settings.model_copy(
        update={
            "queryable_tables": [],
            "redacted_columns": [],
            "schema_sample_values": 3,
            **overrides,
        }
    )


def test_low_cardinality_text_values_are_listed(shop_db, settings):
    scope = load_query_scope(shop_db, make_cfg(settings))

    # NULLs are ignored (segment); notes has a value over the length cap.
    assert scope.column_values["customers"] == {
        "name": ("Ann", "Bob", "Cy"),
        "segment": ("Enterprise", "SMB"),
        "email": ("a@x.io", "b@x.io", "c@x.io"),
    }
    assert scope.column_values["orders"] == {"status": ("cancelled", "completed")}
    assert "customers(id INTEGER, name TEXT" in scope.description
    assert "  -- status: values: 'cancelled', 'completed'\n" in scope.description


def test_columns_over_the_cap_are_not_listed(shop_db, settings):
    scope = load_query_scope(shop_db, make_cfg(settings, schema_sample_values=2))

    assert "name" not in scope.column_values.get("customers", {})
    assert scope.column_values["customers"]["segment"] == ("Enterprise", "SMB")


def test_sampling_can_be_disabled(shop_db, settings):
    scope = load_query_scope(shop_db, make_cfg(settings, schema_sample_values=0))

    assert scope.column_values == {}


def test_unsampleable_columns_are_skipped(shop_db, settings, monkeypatch, caplog):
    """A column the role can't read (or a timeout) skips that column only."""
    from agentic_data_analyst.services import schema_loader
    from sqlalchemy import column, literal_column

    def failing_for_name(name):
        return literal_column("nosuchfunc(name)") if name == "name" else column(name)

    monkeypatch.setattr(schema_loader, "column", failing_for_name)

    scope = load_query_scope(shop_db, make_cfg(settings))

    assert "Can't sample values of customers.name" in caplog.text
    assert "name" not in scope.column_values["customers"]
    assert scope.column_values["customers"]["segment"] == ("Enterprise", "SMB")
    assert scope.column_values["orders"] == {"status": ("cancelled", "completed")}


def test_foreign_keys_between_visible_tables(shop_db, settings):
    scope = load_query_scope(
        shop_db, make_cfg(settings, queryable_tables=["customers", "orders"])
    )

    assert scope.foreign_keys == {"orders": ("customer_id references customers.id",)}
    assert "  -- customer_id references customers.id\n" in scope.description


@pytest.mark.parametrize(
    "redacted", [["orders.customer_id"], ["customers.id"], ["customer_id"]]
)
def test_foreign_keys_on_redacted_columns_are_hidden(shop_db, settings, redacted):
    scope = load_query_scope(shop_db, make_cfg(settings, redacted_columns=redacted))

    assert "orders" not in scope.foreign_keys


def test_values_of_redacted_columns_are_never_sampled(shop_db, settings):
    scope = load_query_scope(
        shop_db, make_cfg(settings, redacted_columns=["customers.name"])
    )

    assert "name" not in scope.column_values["customers"]
    assert "Ann" not in scope.description


def test_comments_and_notes_are_rendered():
    scope = QueryScope(
        schema="public",
        columns={"orders": [("status", "TEXT"), ("total", "NUMERIC")]},
        table_comments={"orders": "One row per checkout."},
        column_comments={"orders": {"status": "Order lifecycle state"}},
        column_values={"orders": {"status": ("it's", "done")}},
        foreign_keys={},
    )

    assert scope.description == (
        "orders(status TEXT, total NUMERIC)\n"
        "  -- One row per checkout.\n"
        "  -- status: Order lifecycle state; values: 'it''s', 'done'\n"
    )


def test_semantic_context_changes_the_fingerprint():
    base = QueryScope(schema="public", columns={"t": [("a", "TEXT")]})
    noted = QueryScope(
        schema="public",
        columns={"t": [("a", "TEXT")]},
        column_values={"t": {"a": ("x",)}},
    )

    assert base.fingerprint != noted.fingerprint


def test_comments_are_read_where_supported():
    class Inspector:
        def get_table_comment(self, name, schema=None):
            return {"text": "  Line one\n line two  "}

    assert _table_comment(Inspector(), "t", None) == "Line one line two"


def test_missing_comment_is_none():
    class Inspector:
        def get_table_comment(self, name, schema=None):
            return {"text": None}

    assert _table_comment(Inspector(), "t", None) is None


def test_sampling_failure_on_a_connection_bound_session(settings, monkeypatch):
    """Sessions bound to a connection (as in tests) sample on it directly."""
    from agentic_data_analyst.services import schema_loader
    from sqlalchemy import column, literal_column

    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE t (a TEXT, b TEXT)"))
        conn.execute(text("INSERT INTO t VALUES ('x', 'y')"))
        monkeypatch.setattr(
            schema_loader,
            "column",
            lambda n: literal_column("nosuchfunc(a)") if n == "a" else column(n),
        )
        scope = load_query_scope(Session(bind=conn), make_cfg(settings))
    engine.dispose()

    assert scope.column_values == {"t": {"b": ("y",)}}


def test_comment_reflection_is_wired(settings, monkeypatch):
    from agentic_data_analyst.services import schema_loader

    class Inspector:
        def get_table_names(self, schema=None):
            return ["t"]

        def get_view_names(self, schema=None):
            return []

        def get_columns(self, name, schema=None):
            from sqlalchemy import Integer

            return [
                {"name": "a", "type": Integer(), "comment": "The a"},
                {"name": "b", "type": Integer(), "comment": None},
            ]

        def get_table_comment(self, name, schema=None):
            return {"text": "The t table"}

        def get_foreign_keys(self, name, schema=None):
            return [
                {
                    "constrained_columns": ["a"],
                    "referred_table": "t",
                    "referred_columns": ["a"],
                    "referred_schema": "elsewhere",
                }
            ]

    monkeypatch.setattr(schema_loader, "inspect", lambda bind: Inspector())
    engine = create_engine("sqlite://")
    with Session(engine) as session:
        scope = load_query_scope(session, make_cfg(settings))
    engine.dispose()

    assert scope.table_comments == {"t": "The t table"}
    assert scope.column_comments == {"t": {"a": "The a"}}
    assert scope.foreign_keys == {}  # other schema
