from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ai_bi_analytics.api.deps import (
    get_app_settings,
    get_audit_log,
    get_db,
    get_query_pipeline,
    rate_limited_client,
)
from ai_bi_analytics.api.operations import ask
from ai_bi_analytics.core.config import Settings
from ai_bi_analytics.core.security import Principal
from ai_bi_analytics.schemas.errors import QUERY_ERROR_RESPONSES
from ai_bi_analytics.schemas.query import PageRequest, QueryRequest, QueryResponse
from ai_bi_analytics.services.audit import AuditLog, audited
from ai_bi_analytics.services.pipeline import QueryPipeline

router = APIRouter(tags=["query"], responses=QUERY_ERROR_RESPONSES)


@router.post("/query", response_model=QueryResponse)
def query_database(
    payload: QueryRequest,
    principal: Principal = Depends(rate_limited_client),
    db: Session = Depends(get_db),
    pipeline: QueryPipeline = Depends(get_query_pipeline),
    audit: AuditLog | None = Depends(get_audit_log),
    cfg: Settings = Depends(get_app_settings),
) -> QueryResponse:
    """
    Answers a natural-language question: NL → SQL → guard → execute →
    explanation (see ``services/pipeline.py``).
    """
    return ask(
        pipeline,
        audit,
        cfg,
        db,
        client_id=principal.client_id,
        request=payload,
        endpoint="query",
    )


@router.post("/query/next", response_model=QueryResponse)
def next_page(
    payload: PageRequest,
    principal: Principal = Depends(rate_limited_client),
    db: Session = Depends(get_db),
    pipeline: QueryPipeline = Depends(get_query_pipeline),
    audit: AuditLog | None = Depends(get_audit_log),
    cfg: Settings = Depends(get_app_settings),
) -> QueryResponse:
    """
    The next page of an earlier answer, from its ``next_cursor``. No LLM
    call; the same rate limit applies.
    """
    with audited(audit, cfg, client_id=principal.client_id, endpoint="next") as record:
        return pipeline.page(
            payload.cursor, db=db, client_id=principal.client_id, record=record
        )
