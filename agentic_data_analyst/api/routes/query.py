from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from agentic_data_analyst.api.deps import (
    get_app_settings,
    get_audit_log,
    get_db,
    get_query_pipeline,
    rate_limited_client,
)
from agentic_data_analyst.api.operations import ask
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.security import Principal
from agentic_data_analyst.schemas.errors import QUERY_ERROR_RESPONSES
from agentic_data_analyst.schemas.query import PageRequest, QueryRequest, QueryResponse
from agentic_data_analyst.services.audit import AuditLog, audited
from agentic_data_analyst.services.pipeline import QueryPipeline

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
