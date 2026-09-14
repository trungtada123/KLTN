import os

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.v1.query import QueryResponse, service
from app.contexts.query.infrastructure.trace_repository import load_result
from app.db.session import get_db

router = APIRouter(tags=["traces"])


@router.get("/traces/{trace_id}", response_model=QueryResponse)
def get_trace(trace_id: str, db: Session = Depends(get_db)) -> QueryResponse:  # noqa: B008
    result = service.trace(trace_id)
    if result is None and os.getenv("QUERY_TRACE_MODE", "fixture").lower() == "database":
        result = load_result(db, trace_id)
    if result is None:
        raise HTTPException(status_code=404, detail="trace not found")
    return QueryResponse.model_validate(result)


@router.get("/evidence/{trace_id}")
def get_evidence(trace_id: str, db: Session = Depends(get_db)) -> dict[str, object]:  # noqa: B008
    result = service.trace(trace_id)
    if result is None and os.getenv("QUERY_TRACE_MODE", "fixture").lower() == "database":
        result = load_result(db, trace_id)
    if result is None:
        raise HTTPException(status_code=404, detail="trace not found")
    return {
        "trace_id": trace_id,
        "dataset_snapshot_id": result.get("dataset_snapshot_id"),
        "claims": result.get("claims", []),
        "warnings": result.get("warnings", []),
    }
