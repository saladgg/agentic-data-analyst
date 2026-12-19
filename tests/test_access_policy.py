"""
Per-client scoping (audit FEAT-7): the access policy file, narrowing the
query scope per client, and row filters rewritten into the executed SQL.
"""

import pytest
from agentic_data_analyst.api.deps import get_access_policy, verify_api_key
from agentic_data_analyst.core.security import Principal
from agentic_data_analyst.services.access_policy import (
    AccessPolicy,
    AccessPolicyError,
    ClientPolicy,
)
from agentic_data_analyst.services.schema_loader import QueryScope
from agentic_data_analyst.services.sql_validator import apply_row_filters

SCOPE = QueryScope(
    schema="public",
    columns={
        "customers": [("id", "INTEGER"), ("email", "TEXT"), ("region", "TEXT")],
        "orders": [("id", "INTEGER"), ("customer_id", "INTEGER"), ("region", "TEXT")],
        "secrets": [("id", "INTEGER")],
    },
    table_comments={"orders": "Checkouts", "secrets": "Hidden"},
    column_comments={"customers": {"email": "Contact", "region": "Sales region"}},
    column_values={
        "customers": {"region": ("EU", "US")},
        "orders": {"region": ("EU", "US")},
    },
    foreign_keys={
        "orders": ("customer_id references customers.id",),
        "secrets": ("id references orders.id",),
    },
)


def policy(**clients) -> AccessPolicy:
    return AccessPolicy.from_mapping({"clients": clients})


# ---------------------------------------------------------------------------
# Policy file
# ---------------------------------------------------------------------------


def test_policy_loads_from_toml(tmp_path):
    path = tmp_path / "access.toml"
    path.write_text(
        """
[default]
tables = ["orders"]

[clients.eu-team]
tables = ["orders", "customers"]
redacted_columns = ["customers.email"]

[clients.eu-team.row_filters]
orders = "region = 'EU'"
"""
    )

    loaded = AccessPolicy.load(path)

    assert loaded is not None
    eu = loaded.policy_for("eu-team")
    assert eu == ClientPolicy(
        tables=frozenset({"orders", "customers"}),
        redacted_columns=("customers.email",),
        row_filters={"orders": "region = 'EU'"},
    )
    assert loaded.policy_for("anyone") == ClientPolicy(tables=frozenset({"orders"}))


def test_no_file_means_no_policy():
    assert AccessPolicy.load(None) is None


@pytest.mark.parametrize("content", [None, "clients = ["])
def test_unreadable_policy_file(tmp_path, content):
    path = tmp_path / "access.toml"
    if content is not None:
        path.write_text(content)

    with pytest.raises(AccessPolicyError, match="Can't read"):
        AccessPolicy.load(path)


@pytest.mark.parametrize(
    "data, match",
    [
        ({"client": {}}, "Unknown sections"),
        ({"clients": ["a"]}, "table of client ids"),
        ({"clients": {"bad id": {}}}, "Invalid client id"),
        ({"clients": {"a": {"tables": ["x"], "extra": 1}}}, "only"),
        ({"clients": {"a": "orders"}}, "only"),
        ({"clients": {"a": {"tables": "orders"}}}, "list of table names"),
        ({"clients": {"a": {"tables": ["or ders"]}}}, "list of table names"),
        ({"clients": {"a": {"redacted_columns": ["a.b.c"]}}}, "redacted_columns"),
        ({"clients": {"a": {"redacted_columns": "email"}}}, "redacted_columns"),
        ({"clients": {"a": {"row_filters": {"orders": 1}}}}, "row_filters must map"),
        ({"clients": {"a": {"row_filters": ["x"]}}}, "row_filters must map"),
        ({"default": {"tables": 1}}, "default: tables"),
    ],
)
def test_malformed_policy_refused(data, match):
    with pytest.raises(AccessPolicyError, match=match):
        AccessPolicy.from_mapping(data)


@pytest.mark.parametrize(
    "condition, match",
    [
        ("region = (SELECT 'EU')", "plain condition"),
        ("id IN (SELECT id FROM secrets)", "plain condition"),
        ("COUNT(*) > 1", "plain condition"),
        ("ROW_NUMBER() OVER () < 5", "plain condition"),
        ("pg_sleep(10) IS NULL", "rejected"),
        ("region = 'EU' AND (", "can't be parsed"),
    ],
)
def test_row_filters_must_be_plain_conditions(condition, match):
    with pytest.raises(AccessPolicyError, match=match):
        policy(a={"row_filters": {"orders": condition}})


def test_row_filters_are_canonicalised():
    loaded = policy(a={"row_filters": {"Orders": "region='EU'  and id>0"}})

    assert loaded.policy_for("a").row_filters == {  # type: ignore[union-attr]
        "orders": "region = 'EU' AND id > 0"
    }


# ---------------------------------------------------------------------------
# Narrowing
# ---------------------------------------------------------------------------


def test_unlisted_client_without_default_gets_the_global_scope():
    assert policy(a={"tables": ["orders"]}).scope_for("b", SCOPE) is SCOPE


def test_tables_redactions_and_notes_are_narrowed():
    loaded = policy(
        eu={
            "tables": ["orders", "customers"],
            "redacted_columns": ["customers.email"],
            "row_filters": {"orders": "region = 'EU'"},
        }
    )

    scope = loaded.scope_for("eu", SCOPE)

    assert scope.tables == {"orders", "customers"}
    assert scope.columns["customers"] == [("id", "INTEGER"), ("region", "TEXT")]
    assert scope.redacted == {"customers": frozenset({"email"})}
    assert scope.row_filters == {"orders": "region = 'EU'"}
    assert scope.table_comments == {"orders": "Checkouts"}
    assert scope.column_comments == {"customers": {"region": "Sales region"}}
    # Values sampled across all rows are dropped for filtered tables.
    assert scope.column_values == {"customers": {"region": ("EU", "US")}}
    assert scope.foreign_keys == {"orders": ("customer_id references customers.id",)}
    assert "secrets" not in scope.description
    assert scope.fingerprint != SCOPE.fingerprint


@pytest.mark.parametrize("redacted", [["orders.customer_id"], ["customers.id"], ["id"]])
def test_foreign_keys_over_hidden_columns_are_dropped(redacted):
    scope = policy(a={"redacted_columns": redacted}).scope_for("a", SCOPE)

    assert "orders" not in scope.foreign_keys


def test_global_redactions_are_kept():
    base = QueryScope(
        schema="public",
        columns={"customers": [("id", "INTEGER")]},
        redacted={"customers": frozenset({"ssn"})},
    )

    scope = policy(a={"tables": ["customers"]}).scope_for("a", base)

    assert scope.redacted == {"customers": frozenset({"ssn"})}


def test_row_filters_only_for_kept_tables():
    scope = policy(
        a={"tables": ["customers"], "row_filters": {"orders": "region = 'EU'"}}
    ).scope_for("a", SCOPE)

    assert scope.row_filters == {}


def test_scopes_are_cached_per_client_and_global_scope():
    loaded = policy(a={"tables": ["orders"]}, b={"tables": ["orders"]})

    first = loaded.scope_for("a", SCOPE)
    assert loaded.scope_for("a", SCOPE) is first

    changed = QueryScope(schema="public", columns={"orders": [("id", "INTEGER")]})
    assert loaded.scope_for("a", changed).columns == changed.columns
    loaded.scope_for("b", changed)
    assert {key[1] for key in loaded._cache} == {changed.fingerprint}


# ---------------------------------------------------------------------------
# Row-filter rewrite
# ---------------------------------------------------------------------------

EU = {"orders": "region = 'EU'"}


@pytest.mark.parametrize(
    "sql, expected",
    [
        (
            "SELECT o.id FROM orders AS o JOIN customers AS c ON c.id = o.customer_id",
            "SELECT o.id FROM (SELECT * FROM orders WHERE region = 'EU') AS o "
            "JOIN customers AS c ON c.id = o.customer_id",
        ),
        (
            "SELECT orders.id FROM public.orders",
            "SELECT orders.id FROM (SELECT * FROM public.orders WHERE region = 'EU')"
            " AS orders",
        ),
        (
            "SELECT COUNT(*) FROM orders WHERE id IN (SELECT id FROM orders)",
            "SELECT COUNT(*) FROM (SELECT * FROM orders WHERE region = 'EU') AS orders"
            " WHERE id IN (SELECT id FROM (SELECT * FROM orders WHERE region = 'EU')"
            " AS orders)",
        ),
        # A CTE named like the table: the body still reads the real table,
        # so it is filtered; the outer reference is the CTE.
        (
            "WITH orders AS (SELECT * FROM orders) SELECT id FROM orders",
            "WITH orders AS (SELECT * FROM (SELECT * FROM orders WHERE region = 'EU')"
            " AS orders) SELECT id FROM orders",
        ),
        ("SELECT * FROM generate_series(1, 3)", "SELECT * FROM GENERATE_SERIES(1, 3)"),
    ],
)
def test_every_reference_is_filtered(sql, expected):
    assert apply_row_filters(sql, EU) == expected


def test_no_filters_leaves_sql_alone():
    assert apply_row_filters("SELECT  1", {}) == "SELECT  1"


# ---------------------------------------------------------------------------
# End to end
# ---------------------------------------------------------------------------


@pytest.fixture()
def scoped(app):
    loaded = policy(
        **{
            "test-client": {
                "tables": ["products"],
                "redacted_columns": ["products.revenue"],
                "row_filters": {"products": "category = 'Electronics'"},
            }
        }
    )
    app.dependency_overrides[get_access_policy] = lambda: loaded
    return loaded


def ask(client, **body):
    return client.post("/api/v1/query", json={"question": "all names", **body})


def test_client_only_reads_its_rows(client, sample_products, fake_llm, scoped):
    fake_llm.sql = "SELECT name FROM products ORDER BY name"

    body = ask(client, explain=False).json()

    assert body["result"] == [{"name": "Laptop"}, {"name": "Phone"}]
    assert "category = 'Electronics'" in body["sql"]
    prompt = fake_llm.sql_calls[0]["prompt"]
    assert "products(id INTEGER, name VARCHAR(255), category VARCHAR(255))" in prompt
    assert "revenue" not in prompt


def test_client_redactions_are_enforced(client, sample_products, fake_llm, scoped):
    fake_llm.sql = "SELECT name, revenue FROM products"

    response = ask(client, explain=False)

    assert response.status_code == 422
    assert "revenue" in response.json()["detail"]


def test_other_clients_keep_their_own_scope_and_cache(
    app, client, sample_products, fake_llm, scoped
):
    fake_llm.sql = "SELECT name FROM products ORDER BY name"
    scoped_rows = ask(client, explain=False).json()["result"]
    app.dependency_overrides[verify_api_key] = lambda: Principal("someone-else")

    other_rows = ask(client, explain=False).json()["result"]

    assert len(scoped_rows) == 2 and len(other_rows) == 3
    assert len(fake_llm.sql_calls) == 2  # different scopes never share a cache entry


def test_pages_stay_filtered(client, sample_products, fake_llm, scoped):
    fake_llm.sql = "SELECT name FROM products ORDER BY name"
    first = ask(client, explain=False, limit=1).json()

    page = client.post("/api/v1/query/next", json={"cursor": first["next_cursor"]})

    assert page.json()["result"] == [{"name": "Phone"}]
    assert page.json()["next_cursor"] is None
    assert "category = 'Electronics'" in page.json()["sql"]


def test_example_policy_file_loads():
    from pathlib import Path

    example = Path(__file__).parents[1] / "example" / "access_policy.toml"

    loaded = AccessPolicy.load(example)

    assert loaded is not None and set(loaded.clients) == {"finance", "eu-sales"}
