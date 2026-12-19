"""
Request dependencies: settings, process-wide clients, authentication,
rate limiting and the query pipeline (audit ARCH-1).

Everything comes from the app (``app.state``), never from module globals,
so tests replace any piece with ``app.dependency_overrides``.
"""

from collections.abc import Iterator
from typing import TYPE_CHECKING, cast

import redis
from fastapi import Depends, HTTPException, Request, Response, Security, status
from fastapi.security import APIKeyHeader
from sqlalchemy.orm import Session

from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.rate_limiter import enforce_rate_limit
from agentic_data_analyst.core.security import (
    LEGACY_CLIENT_ID,
    ApiKeyStore,
    Principal,
    hash_api_key,
    parse_api_key_entry,
)
from agentic_data_analyst.resources import Resources
from agentic_data_analyst.services.access_policy import AccessPolicy
from agentic_data_analyst.services.audit import AuditLog
from agentic_data_analyst.services.budget import SpendBudget
from agentic_data_analyst.services.cache import ResultCache
from agentic_data_analyst.services.cursors import CursorSigner
from agentic_data_analyst.services.llm_client import LLMClient
from agentic_data_analyst.services.pipeline import QueryPipeline
from agentic_data_analyst.services.query_executor import CostLimits, QueryExecutor
from agentic_data_analyst.services.schema_loader import SchemaProvider
from agentic_data_analyst.services.semantic_context import SemanticContext
from agentic_data_analyst.services.sql_validator import SQLGuard

if TYPE_CHECKING:  # pragma: no cover
    from agentic_data_analyst.agent.service import AgentServices

api_key_header = APIKeyHeader(
    name="x-api-key",
    auto_error=False,
    description="Client API key (see API_KEYS).",
)


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_resources(request: Request) -> Resources:
    return request.app.state.resources


def get_db(resources: Resources = Depends(get_resources)) -> Iterator[Session]:
    """A session per request, closed afterwards."""
    db = resources.session_factory()
    try:
        yield db
    finally:
        db.close()


def get_redis(resources: Resources = Depends(get_resources)) -> redis.Redis:
    return resources.redis


def get_llm(resources: Resources = Depends(get_resources)) -> LLMClient:
    return resources.llm


def get_schema_provider(
    resources: Resources = Depends(get_resources),
) -> SchemaProvider:
    return resources.schema


def get_semantic_context(
    resources: Resources = Depends(get_resources),
) -> SemanticContext:
    return resources.context


def get_audit_log(resources: Resources = Depends(get_resources)) -> AuditLog | None:
    return resources.audit


def get_cursor_signer(
    resources: Resources = Depends(get_resources),
) -> CursorSigner | None:
    return resources.cursors


def get_access_policy(
    resources: Resources = Depends(get_resources),
) -> AccessPolicy | None:
    return resources.access


def get_agent(resources: Resources = Depends(get_resources)) -> "AgentServices":
    """The run services; the run routes are only mounted when they exist."""
    return cast("AgentServices", resources.agent)


def get_spend_budget(
    client: redis.Redis = Depends(get_redis),
    cfg: Settings = Depends(get_app_settings),
) -> SpendBudget:
    return SpendBudget(client, cfg)


def get_result_cache(
    client: redis.Redis = Depends(get_redis),
    cfg: Settings = Depends(get_app_settings),
) -> ResultCache:
    return ResultCache(client, cfg)


def get_query_pipeline(
    cfg: Settings = Depends(get_app_settings),
    llm: LLMClient = Depends(get_llm),
    schema: SchemaProvider = Depends(get_schema_provider),
    cache: ResultCache = Depends(get_result_cache),
    context: SemanticContext = Depends(get_semantic_context),
    budget: SpendBudget = Depends(get_spend_budget),
    cursors: CursorSigner | None = Depends(get_cursor_signer),
    access: AccessPolicy | None = Depends(get_access_policy),
) -> QueryPipeline:
    return QueryPipeline(
        cfg=cfg,
        llm=llm,
        schema=schema,
        guard=SQLGuard(cfg.max_result_rows),
        executor=QueryExecutor(
            cfg.max_result_rows,
            CostLimits(cfg.max_query_cost, cfg.max_query_rows_estimate),
        ),
        cache=cache,
        context=context,
        budget=budget,
        cursors=cursors,
        access=access,
    )


def build_query_pipeline(cfg: Settings, resources: Resources) -> QueryPipeline:
    """What ``get_query_pipeline`` gives a route, outside a request."""
    return get_query_pipeline(
        cfg=cfg,
        llm=resources.llm,
        schema=resources.schema,
        cache=ResultCache(resources.redis, cfg),
        context=resources.context,
        budget=SpendBudget(resources.redis, cfg),
        cursors=resources.cursors,
        access=resources.access,
    )


def build_key_store(cfg: Settings) -> ApiKeyStore:
    entries = [parse_api_key_entry(entry) for entry in cfg.api_keys]
    if cfg.api_key is not None and cfg.api_key.get_secret_value():
        entries.append((LEGACY_CLIENT_ID, hash_api_key(cfg.api_key.get_secret_value())))
    return ApiKeyStore(entries)


def verify_api_key(
    x_api_key: str | None = Security(api_key_header),
    cfg: Settings = Depends(get_app_settings),
) -> Principal:
    """
    Authenticates the ``x-api-key`` header.

    Returns:
        Principal: the calling client.

    Raises:
        HTTPException: 401 when the key is missing or unknown.
    """
    principal = build_key_store(cfg).authenticate(x_api_key)
    if principal is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
            headers={"WWW-Authenticate": "APIKey"},
        )
    return principal


def rate_limited_client(
    request: Request,
    response: Response,
    principal: Principal = Depends(verify_api_key),
    client: redis.Redis = Depends(get_redis),
    cfg: Settings = Depends(get_app_settings),
) -> Principal:
    """
    The authenticated caller, counted against its rate-limit window.

    Raises:
        HTTPException: 429 with ``Retry-After`` when the window is full.
    """
    rate_limit = enforce_rate_limit(
        request, client, cfg, f"client:{principal.client_id}"
    )
    response.headers.update(rate_limit.headers())
    # Error handlers build their own response; they copy these from here.
    request.state.rate_limit_headers = rate_limit.headers()
    return principal
