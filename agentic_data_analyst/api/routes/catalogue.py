"""
What a client may ask about (agent backlog WEB-10): the tables and columns
of its query scope, and the operator's example questions.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from agentic_data_analyst.api.deps import get_db, get_query_pipeline, verify_api_key
from agentic_data_analyst.api.operations import describe_scope
from agentic_data_analyst.core.security import Principal
from agentic_data_analyst.schemas.catalogue import CatalogueResponse
from agentic_data_analyst.schemas.errors import QUERY_ERROR_RESPONSES
from agentic_data_analyst.services.pipeline import QueryPipeline

router = APIRouter(
    tags=["query"],
    responses={code: QUERY_ERROR_RESPONSES[code] for code in (401, 503)},
)


@router.get("/catalogue", response_model=CatalogueResponse)
def get_catalogue(
    principal: Principal = Depends(verify_api_key),
    db: Session = Depends(get_db),
    pipeline: QueryPipeline = Depends(get_query_pipeline),
) -> CatalogueResponse:
    """
    The client's own view: the same scope the guard enforces, so nothing
    it may not query is named. Not counted against the rate limit: the
    scope is cached in the process.
    """
    return describe_scope(pipeline, db, principal.client_id)
