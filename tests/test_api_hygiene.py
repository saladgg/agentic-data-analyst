"""
API hygiene (audit FEAT-6): versioned paths, docs off in production,
CORS, security headers, a body size limit, and one error shape.
"""

import pytest
from agentic_data_analyst.main import create_app
from fastapi.testclient import TestClient
from pydantic import ValidationError

from tests.test_query_scope import make_settings

QUESTION = {"question": "show all products"}


def app_with(settings, resources, monkeypatch, **overrides):
    for name, value in overrides.items():
        monkeypatch.setattr(settings, name, value)
    return create_app(settings, resources_factory=lambda _cfg: resources)


# ---------------------------------------------------------------------------
# Versioning
# ---------------------------------------------------------------------------


def test_v1_is_the_documented_path(client):
    paths = client.get("/openapi.json").json()["paths"]

    assert "/api/v1/query" in paths and "/api/v1/query/next" in paths
    assert "/api/query" not in paths
    assert "/api/health/ready" in paths  # health stays unversioned


def test_legacy_path_still_works_and_says_so(client, sample_products):
    response = client.post("/api/query", json=QUESTION)

    assert response.status_code == 200
    assert response.headers["deprecation"] == "true"
    assert response.headers["link"] == '</api/v1/query>; rel="successor-version"'


def test_legacy_path_errors_keep_the_deprecation_headers(client, fake_llm):
    fake_llm.sql = "DROP TABLE products"

    response = client.post("/api/query", json=QUESTION)

    assert response.status_code == 422
    assert response.headers["deprecation"] == "true"


def test_v1_responses_are_not_deprecated(client, sample_products):
    response = client.post("/api/v1/query", json=QUESTION)

    assert "deprecation" not in response.headers


# ---------------------------------------------------------------------------
# Docs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_docs_are_off_outside_development(settings, resources, monkeypatch, path):
    app = app_with(settings, resources, monkeypatch, env="production")

    assert TestClient(app).get(path).status_code == 404


def test_docs_can_be_enabled_in_production(settings, resources, monkeypatch):
    app = app_with(
        settings, resources, monkeypatch, env="production", docs_enabled=True
    )

    assert TestClient(app).get("/openapi.json").status_code == 200


def test_docs_can_be_disabled_in_development(settings, resources, monkeypatch):
    app = app_with(settings, resources, monkeypatch, docs_enabled=False)

    assert TestClient(app).get("/docs").status_code == 404


def test_openapi_documents_the_error_shape(client):
    spec = client.get("/openapi.json").json()
    responses = spec["paths"]["/api/v1/query"]["post"]["responses"]

    for status in ("401", "413", "422", "429", "502", "503", "504"):
        assert status in responses, status
    assert responses["429"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorResponse"
    }
    assert set(spec["components"]["schemas"]["ErrorResponse"]["required"]) == {
        "detail",
        "code",
        "request_id",
    }


# ---------------------------------------------------------------------------
# One error shape
# ---------------------------------------------------------------------------


def test_unauthorized_uses_the_error_shape(raw_app):
    with TestClient(raw_app) as client:
        response = client.post("/api/v1/query", json=QUESTION)

    assert response.status_code == 401
    body = response.json()
    assert body["code"] == "unauthorized"
    assert body["request_id"] == response.headers["x-request-id"]
    assert response.headers["www-authenticate"] == "APIKey"


def test_rate_limited_uses_the_error_shape(client, sample_products, settings):
    for _ in range(settings.rate_limit_requests):
        client.post("/api/v1/query", json=QUESTION)

    response = client.post("/api/v1/query", json=QUESTION)

    assert response.status_code == 429
    assert response.json()["code"] == "rate_limited"
    assert "retry-after" in response.headers


def test_validation_errors_use_the_error_shape(client):
    response = client.post("/api/v1/query", json={"question": "x", "limit": 0})

    body = response.json()
    assert response.status_code == 422
    assert body["code"] == "invalid_request"
    assert "question: Value error, question must be at least 3" in body["detail"]
    assert "limit: Input should be greater than or equal to 1" in body["detail"]
    assert {tuple(e["loc"]) for e in body["errors"]} == {
        ("body", "question"),
        ("body", "limit"),
    }


def test_unknown_routes_use_the_error_shape(client):
    response = client.get("/api/v1/nope")

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_other_http_errors_get_a_generic_code(client):
    response = client.put("/api/health/live")

    assert response.status_code == 405
    assert response.json()["code"] == "method_not_allowed"


def test_unmapped_http_status_codes(raw_app):
    from fastapi import HTTPException

    def teapot():
        raise HTTPException(status_code=418, detail="short and stout")

    raw_app.add_api_route("/teapot", teapot)
    with TestClient(raw_app) as client:
        body = client.get("/teapot").json()

    assert body["code"] == "http_error" and body["detail"] == "short and stout"


# ---------------------------------------------------------------------------
# Security headers
# ---------------------------------------------------------------------------


def test_api_responses_carry_security_headers(client):
    response = client.get("/api/health/live")

    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["content-security-policy"] == (
        "default-src 'none'; frame-ancestors 'none'"
    )
    assert response.headers["cache-control"] == "no-store"
    assert "strict-transport-security" not in response.headers


def test_docs_are_allowed_their_cdn_assets(client):
    response = client.get("/docs")

    assert "content-security-policy" not in response.headers
    assert "cache-control" not in response.headers


def test_hsts_when_configured(settings, resources, monkeypatch):
    app = app_with(settings, resources, monkeypatch, hsts_max_age=31_536_000)

    response = TestClient(app).get("/api/health/live")

    assert response.headers["strict-transport-security"] == (
        "max-age=31536000; includeSubDomains"
    )


def test_unhandled_500_still_has_security_headers(raw_app):
    def boom():
        raise RuntimeError("x")

    raw_app.add_api_route("/boom", boom)
    with TestClient(raw_app, raise_server_exceptions=False) as client:
        response = client.get("/boom")

    assert response.status_code == 500
    assert response.headers["x-content-type-options"] == "nosniff"


# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------


def test_no_cors_by_default(client):
    response = client.options(
        "/api/v1/query",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )

    assert "access-control-allow-origin" not in response.headers


def test_listed_origins_are_allowed(settings, resources, monkeypatch):
    app = app_with(
        settings, resources, monkeypatch, cors_origins=["https://bi.example"]
    )
    client = TestClient(app)

    allowed = client.options(
        "/api/v1/query",
        headers={
            "Origin": "https://bi.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-api-key",
        },
    )
    other = client.options(
        "/api/v1/query",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )

    assert allowed.headers["access-control-allow-origin"] == "https://bi.example"
    assert "access-control-allow-credentials" not in allowed.headers
    assert "access-control-allow-origin" not in other.headers


@pytest.mark.parametrize("bad", ["*", "bi.example", "ftp://bi.example"])
def test_wildcard_or_bare_origins_refused(bad):
    with pytest.raises(ValidationError, match="explicit http"):
        make_settings(CORS_ORIGINS=bad)


def test_origins_parsed_from_env():
    cfg = make_settings(CORS_ORIGINS="https://a.example/, http://localhost:8501")

    assert cfg.cors_origins == ["https://a.example", "http://localhost:8501"]


# ---------------------------------------------------------------------------
# Body size limit
# ---------------------------------------------------------------------------


def test_oversized_body_is_refused_up_front(client, settings, fake_llm):
    body = '{"question": "' + "x" * settings.max_request_bytes + '"}'

    response = client.post(
        "/api/v1/query", content=body, headers={"content-type": "application/json"}
    )

    assert response.status_code == 413
    assert response.json()["code"] == "request_too_large"
    assert fake_llm.calls == []


def test_chunked_body_over_the_limit_is_refused(client, settings):
    chunk = b"x" * 1024

    def stream():
        for _ in range(settings.max_request_bytes // 1024 + 2):
            yield chunk

    response = client.post(
        "/api/v1/query", content=stream(), headers={"content-type": "application/json"}
    )

    assert response.status_code == 413


def test_bodies_under_the_limit_pass(client, sample_products):
    assert client.post("/api/v1/query", json=QUESTION).status_code == 200


def test_non_http_scopes_pass_through():
    import asyncio

    from agentic_data_analyst.core.http_hygiene import (
        BodySizeLimitMiddleware,
        SecurityHeadersMiddleware,
    )

    seen = []

    async def app(scope, receive, send):
        seen.append(scope["type"])

    async def run():
        for middleware in (
            SecurityHeadersMiddleware(app),
            BodySizeLimitMiddleware(app, max_bytes=10),
        ):
            await middleware({"type": "lifespan"}, None, None)

    asyncio.run(run())
    assert seen == ["lifespan", "lifespan"]
