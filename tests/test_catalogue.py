"""GET /api/v1/catalogue: what a client may ask about, and nothing more."""

import pytest
from agentic_data_analyst.api.deps import verify_api_key
from agentic_data_analyst.core.security import Principal
from agentic_data_analyst.services.access_policy import AccessPolicy
from agentic_data_analyst.services.semantic_context import SemanticContext

CATALOGUE = "/api/v1/catalogue"


@pytest.fixture()
def examples(resources):
    resources.context = SemanticContext.from_mapping(
        {
            "examples": [
                {"question": "How many products?", "sql": "SELECT name FROM products"},
                {"question": "What earns most?", "sql": "SELECT revenue FROM products"},
            ]
        }
    )


def test_tables_columns_and_example_questions(client, examples):
    body = client.get(CATALOGUE).json()

    (products,) = [t for t in body["tables"] if t["name"] == "products"]
    assert products["description"] is None
    assert {"name": "revenue", "description": None} in products["columns"]
    assert body["questions"] == ["How many products?", "What earns most?"]


def test_a_client_sees_only_what_it_may_query(client, resources, examples):
    resources.access = AccessPolicy.from_mapping(
        {
            "default": {"tables": []},
            "clients": {"test-client": {"redacted_columns": ["products.revenue"]}},
        }
    )

    body = client.get(CATALOGUE)

    assert "revenue" not in body.text
    assert body.json()["questions"] == ["How many products?"]

    client.app.dependency_overrides[verify_api_key] = lambda: Principal("other")
    assert client.get(CATALOGUE).json() == {"tables": [], "questions": []}


def test_it_needs_a_key(app, client):
    del app.dependency_overrides[verify_api_key]

    assert client.get(CATALOGUE).status_code == 401
