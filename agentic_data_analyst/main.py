"""
Application entry point for the Agentic Data Analyst API.

This module initializes the FastAPI application, configures middleware,
and exposes the application instance used by ASGI servers.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from anyio import to_thread
from fastapi import Depends, FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from redis.exceptions import RedisError
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Route

from agentic_data_analyst.api.deps import build_key_store
from agentic_data_analyst.api.routes import catalogue, health, query, runs
from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.config import Settings, get_settings
from agentic_data_analyst.core.errors import AppError, DependencyUnavailableError
from agentic_data_analyst.core.http_hygiene import (
    BodySizeLimitMiddleware,
    SecurityHeadersMiddleware,
)
from agentic_data_analyst.core.logging_config import setup_logging
from agentic_data_analyst.core.request_context import RequestIdMiddleware, error_body
from agentic_data_analyst.core.startup_checks import run_startup_checks
from agentic_data_analyst.core.telemetry import (
    SERVICE_VERSION,
    flush_telemetry,
    setup_telemetry,
)
from agentic_data_analyst.db.errors import translate_db_error
from agentic_data_analyst.db.session import assert_database_role_is_safe
from agentic_data_analyst.mcp_server.http import PATH as MCP_PATH
from agentic_data_analyst.mcp_server.http import McpEndpoint, request_principal, serving
from agentic_data_analyst.mcp_server.server import build_mcp_server
from agentic_data_analyst.resources import ResourcesFactory, build_resources

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    cfg: Settings = app.state.settings
    logger.info("Starting %s in %s", cfg.app_name, cfg.env)
    run_startup_checks(cfg)
    # Clients are built here, not at import (audit ARCH-2), and closed on
    # shutdown even when a later startup step fails.
    resources = app.state.resources_factory(cfg)
    app.state.resources = resources
    try:
        assert_database_role_is_safe(resources.engine, cfg.env)
        if resources.agent is not None:
            from agentic_data_analyst.agent.service import assert_agent_role_is_safe

            assert_agent_role_is_safe(resources.agent.engine, cfg)
        setup_telemetry(cfg, resources.engine)
        # The query route is synchronous and runs in this threadpool; see
        # docs/architecture.md for why, and how to size it.
        to_thread.current_default_thread_limiter().total_tokens = cfg.worker_threads
        async with AsyncExitStack() as stack:
            if app.state.mcp is not None:
                await stack.enter_async_context(serving(app.state.mcp))
            yield
        flush_telemetry()
        logger.info("Shutting down %s", cfg.app_name)
    finally:
        resources.close()


def create_app(
    cfg: Settings | None = None,
    *,
    resources_factory: ResourcesFactory = build_resources,
) -> FastAPI:
    """
    Create and configure the FastAPI application.

    Args:
        cfg: Settings; defaults to ``get_settings()`` (the environment).
        resources_factory: Builds the engine, Redis and LLM clients at
            startup. Tests pass one that returns in-memory fakes.

    Returns:
        FastAPI: Configured FastAPI application instance.
    """
    cfg = cfg or get_settings()
    setup_logging(cfg)

    docs = cfg.effective_docs_enabled
    app = FastAPI(
        title="Agentic Data Analyst API",
        description=(
            "A production-grade backend service that enables "
            "natural-language querying over PostgreSQL with "
            "AI-powered SQL generation and explainable results."
        ),
        version=SERVICE_VERSION,
        lifespan=lifespan,
        # Off outside development unless DOCS_ENABLED=true (audit FEAT-6):
        # the schema maps the whole API surface for anyone who asks.
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = cfg
    app.state.resources_factory = resources_factory

    # Health probes run every few seconds; tracing them is noise.
    FastAPIInstrumentor.instrument_app(app, excluded_urls="api/health")
    register_exception_handlers(app)
    # Innermost first; the last one added is the outermost.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=cfg.max_request_bytes)
    if cfg.cors_origins:
        # Explicit origins only, no credentials: the API key is a header,
        # not a cookie (audit FEAT-6).
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["content-type", "x-api-key", "x-request-id"],
            expose_headers=[
                "x-request-id",
                "x-ratelimit-limit",
                "x-ratelimit-remaining",
                "retry-after",
            ],
            max_age=600,
        )
    # Turns unhandled exceptions into a JSON 500 with the request id,
    # instead of leaking or returning plain text.
    app.add_middleware(RequestIdMiddleware)
    # Outermost, so even that 500 carries the security headers.
    app.add_middleware(SecurityHeadersMiddleware, hsts_max_age=cfg.hsts_max_age)

    app.state.mcp = None
    if cfg.mcp_enabled:
        mount_mcp(app, cfg)
    app.include_router(query.router, prefix=API_V1)
    app.include_router(catalogue.router, prefix=API_V1)
    # The unversioned paths keep working for existing clients, marked
    # deprecated and left out of the schema (audit FEAT-6).
    app.include_router(
        query.router,
        prefix="/api",
        include_in_schema=False,
        dependencies=[Depends(mark_deprecated)],
    )
    # Analysis runs (agent backlog Phase 1): only when enabled, and only
    # under /api/v1.
    if cfg.agent_enabled:
        app.include_router(runs.router, prefix=API_V1)
    # Health stays unversioned: probes and load balancers point at it.
    app.include_router(health.router, prefix="/api")

    return app


API_V1 = "/api/v1"


def mark_deprecated(request: Request, response: Response) -> None:
    """Headers on the legacy /api/query paths pointing at /api/v1."""
    successor = API_V1 + request.url.path.removeprefix("/api")
    response.headers["Deprecation"] = "true"
    response.headers["Link"] = f'<{successor}>; rel="successor-version"'
    request.state.deprecation_headers = {
        "Deprecation": "true",
        "Link": response.headers["Link"],
    }


def _app_error_response(exc: AppError, request: Request) -> JSONResponse:
    metrics.errors.add(1, {"code": exc.code})
    return JSONResponse(
        headers={**_carried_headers(request), **exc.headers},
        status_code=exc.status_code,
        content=error_body(exc.code, exc.public_message),
    )


def _carried_headers(request: Request) -> dict[str, str]:
    """
    A fresh error response would drop headers the route already set; keep
    the rate-limit and deprecation headers so clients see them on errors.
    """
    return {
        **getattr(request.state, "rate_limit_headers", {}),
        **getattr(request.state, "deprecation_headers", {}),
    }


HTTP_ERROR_CODES = {
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    429: "rate_limited",
}


def mount_mcp(app: FastAPI, cfg: Settings) -> None:
    """The MCP server at /mcp (MCP_ENABLED; docs/mcp.md)."""
    server = build_mcp_server(cfg, lambda: app.state.resources, request_principal)
    app.state.mcp = server
    # A plain route, not a mount: the SDK answers at exactly this path.
    app.router.routes.append(
        Route(
            MCP_PATH,
            McpEndpoint(server, build_key_store(cfg)),
            methods=["GET", "POST", "DELETE"],
        )
    )


def register_exception_handlers(app: FastAPI) -> None:
    """
    Typed errors to client-safe JSON (audit SEC-4). Bodies carry a
    message, a stable ``code`` and the ``request_id``; the underlying
    detail is only logged.
    """

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.error("%s: %s", exc.code, exc, exc_info=exc.__cause__)
        else:
            logger.warning("%s: %s", exc.code, exc)
        return _app_error_response(exc, request)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = HTTP_ERROR_CODES.get(exc.status_code, "http_error")
        metrics.errors.add(1, {"code": code})
        return JSONResponse(
            status_code=exc.status_code,
            headers={**_carried_headers(request), **(exc.headers or {})},
            content=error_body(code, str(exc.detail)),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        metrics.errors.add(1, {"code": "invalid_request"})
        errors = [
            {
                "loc": list(e.get("loc", ())),
                "msg": e.get("msg", ""),
                "type": e.get("type", ""),
            }
            for e in exc.errors()
        ]
        message = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'][1:]) or 'body'}: {e['msg']}"
            for e in errors
        )
        return JSONResponse(
            status_code=422,
            headers=_carried_headers(request),
            content=jsonable_encoder(
                {**error_body("invalid_request", message), "errors": errors}
            ),
        )

    @app.exception_handler(DBAPIError)
    async def handle_db_error(request: Request, exc: DBAPIError) -> JSONResponse:
        error = translate_db_error(exc)
        logger.error("Database error mapped to %s", error.code, exc_info=exc)
        return _app_error_response(error, request)

    @app.exception_handler(RedisError)
    async def handle_redis_error(request: Request, exc: RedisError) -> JSONResponse:
        logger.error("Redis error", exc_info=exc)
        return _app_error_response(DependencyUnavailableError(), request)


app = create_app()
