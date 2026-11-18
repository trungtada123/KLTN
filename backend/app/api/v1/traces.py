import os

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.v1.conversation_access import ConditionalPrivateConversationRoute
from app.api.v1.query import QueryResponse, service
from app.contexts.query.infrastructure.owned_query_traces import (
    OWNED_TRACE_HEADERS,
    OWNED_TRACE_PREFIX,
    owned_query_trace,
)
from app.contexts.query.infrastructure.trace_repository import load_result
from app.core.account_identity import account_user_id
from app.core.config import get_settings
from app.db.session import get_db

router = APIRouter(tags=["traces"], route_class=ConditionalPrivateConversationRoute)


@router.get(
    "/traces/{trace_id}", response_model=QueryResponse, response_model_exclude_none=True
)
def get_trace(
    trace_id: str,
    request: Request,
    response: Response,
    x_conversation_key: str | None = Header(default=None),
    db: Session = Depends(get_db),  # noqa: B008
) -> QueryResponse:
    if trace_id.startswith(OWNED_TRACE_PREFIX):
        response.headers.update(OWNED_TRACE_HEADERS)
        try:
            return QueryResponse.model_validate(
                owned_query_trace(db, trace_id, x_conversation_key, account_user_id(request, db))
            )
        except SQLAlchemyError as exc:
            db.rollback()
            raise HTTPException(
                status_code=503, detail="trace storage unavailable", headers=OWNED_TRACE_HEADERS
            ) from exc
    result = service.trace(trace_id)
    if result is None and (
        get_settings().news_enabled
        or os.getenv("QUERY_TRACE_MODE", get_settings().query_trace_mode).lower() == "database"
    ):
        try:
            result = load_result(db, trace_id)
        except SQLAlchemyError as exc:
            db.rollback()
            raise HTTPException(status_code=503, detail="trace storage unavailable") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="trace not found")
    return QueryResponse.model_validate(result)


@router.get("/evidence/{trace_id}")
def get_evidence(
    trace_id: str,
    request: Request,
    response: Response,
    x_conversation_key: str | None = Header(default=None),
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, object]:
    if trace_id.startswith(OWNED_TRACE_PREFIX):
        response.headers.update(OWNED_TRACE_HEADERS)
        try:
            result = owned_query_trace(
                db, trace_id, x_conversation_key, account_user_id(request, db)
            )
        except SQLAlchemyError as exc:
            db.rollback()
            raise HTTPException(
                status_code=503, detail="trace storage unavailable", headers=OWNED_TRACE_HEADERS
            ) from exc
        return {
            "trace_id": trace_id,
            "dataset_snapshot_id": result.get("dataset_snapshot_id"),
            "claims": result.get("claims", []),
            "warnings": result.get("warnings", []),
        }
    result = service.trace(trace_id)
    if result is None and (
        get_settings().news_enabled
        or os.getenv("QUERY_TRACE_MODE", get_settings().query_trace_mode).lower() == "database"
    ):
        try:
            result = load_result(db, trace_id)
        except SQLAlchemyError as exc:
            db.rollback()
            raise HTTPException(status_code=503, detail="trace storage unavailable") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="trace not found")
    return {
        "trace_id": trace_id,
        "dataset_snapshot_id": result.get("dataset_snapshot_id"),
        "claims": result.get("claims", []),
        "warnings": result.get("warnings", []),
    }
