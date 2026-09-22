import json
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.v1.market import provider as market_provider
from app.api.v1.credentials import Vault, request_vault, start_fcdata_session
from app.contexts.identity.application.credential_vault import ProviderService
from app.contexts.market.application.service import MarketService
from app.contexts.market.infrastructure.ssi_client import SsiFcDataClient
from app.contexts.market.infrastructure.ssi_normalizers import normalize_daily_summary
from app.contexts.query.application.service import QueryService
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    GeminiRateLimitError,
    GeminiUnavailable,
    execute_readonly_sql,
    gemini_text_to_sql,
    validate_readonly_select,
)
from app.contexts.query.infrastructure.trace_repository import load_result, persist_result
from app.core.config import get_settings
from app.db.session import get_db

router = APIRouter(prefix="/query", tags=["query"])
service = QueryService(MarketService(market_provider))
_chat_sessions: dict[str, str] = {}


async def _live_rows(question: str, user_id: str, vault: object) -> tuple[str, list[dict[str, object]]]:
    ticker = service.ticker_for(question)
    if ticker is None:
        raise LookupError("ticker_required")
    session_id = _chat_sessions.get(user_id)
    token = vault.access_token(session_id, user_id, ProviderService.FCDATA) if session_id else None  # type: ignore[attr-defined]
    if token is None:
        session = await start_fcdata_session(vault, user_id)  # type: ignore[arg-type]
        session_id = session.session_id
        _chat_sessions[user_id] = session_id
        token = vault.access_token(session_id, user_id, ProviderService.FCDATA)  # type: ignore[attr-defined]
    if not token:
        raise LookupError("fcdata_session_unavailable")
    end = datetime.now(UTC)
    start = end - timedelta(days=1000)
    # securitiesSummary accepts a bounded page and, unlike the OHLC contract,
    # is available for every equity in the FCData entitlement. The first
    # 1000-row page contains the current sessions; normalize and sort below.
    payload = await SsiFcDataClient(token).securities_summary(
        ticker, start, end, page_index=1, page_size=1000
    )
    return ticker, normalize_daily_summary(payload, ticker=ticker)


@router.get("/gemini/status")
def gemini_status() -> dict[str, object]:
    """Expose configuration state without ever exposing the Gemini key."""
    return {
        "enabled": gemini_text_to_sql.enabled(),
        "model": get_settings().gemini_model,
        "requests_per_minute": get_settings().gemini_requests_per_minute,
        "requests_per_day": get_settings().gemini_requests_per_day,
    }


class QueryContext(BaseModel):
    ticker: str | None = Field(default=None, min_length=1, max_length=16)
    period: str | None = None
    as_of: datetime | None = None
    portfolio_id: str | None = None


class QueryOptions(BaseModel):
    include_trace: bool = True
    top_k: int = Field(default=8, ge=1, le=50)


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    context: QueryContext = Field(default_factory=QueryContext)
    dataset_snapshot_id: str | None = None
    options: QueryOptions = Field(default_factory=QueryOptions)
    channel: str = Field(default="web", pattern="^(web|telegram)$")


class QueryResponse(BaseModel):
    trace_id: str
    status: str
    answer: str
    claims: list[dict[str, object]]
    warnings: list[str]
    dataset_snapshot_id: str


@router.post("", response_model=QueryResponse)
async def query(
    request: QueryRequest,
    vault: Annotated[Vault, Depends(request_vault)],  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> QueryResponse:
    user_id = x_user_id or "demo-user"
    if get_settings().ssi_live_enabled:
        try:
            ticker, rows = await _live_rows(request.question, user_id, vault)
            result = service.answer_from_live_rows(request, rows, ticker)
        except LookupError as exc:
            if str(exc) == "ticker_required":
                result = service.answer(request)
            else:
                result = service.live_unavailable(request.question, None)
        except Exception:
            # Live mode must never silently substitute fixture data.
            result = service.live_unavailable(request.question, service.ticker_for(request.question))
    else:
        result = service.answer(request)
    if gemini_text_to_sql.enabled():
        try:
            result["answer"] = await gemini_text_to_sql.answer(
                request.question,
                "ssi_fcdata_securities_summary" if get_settings().ssi_live_enabled else "deterministic_market_service",
                result.get("claims", []),
                user_id=user_id,
            )
        except (
            GeminiRateLimitError,
            GeminiUnavailable,
            json.JSONDecodeError,
            ValueError,
            SQLAlchemyError,
        ) as exc:
            # Do not expose provider URLs, SQL text, or internal DB details in
            # the public answer; keep a stable diagnostic category instead.
            category = "rate_limit" if isinstance(exc, GeminiRateLimitError) else "unavailable"
            result["warnings"].append(f"gemini_{category}")
    if __import__("os").getenv("QUERY_TRACE_MODE", "fixture").lower() == "database":
        persist_result(
            db,
            result=result,
            question=request.question,
            user_id=x_user_id,
            as_of=request.context.as_of,
        )
    return QueryResponse.model_validate(result)


@router.get("/traces/{trace_id}", response_model=QueryResponse)
def get_trace(trace_id: str, db: Session = Depends(get_db)) -> QueryResponse:  # noqa: B008
    result = service.trace(trace_id)
    if (
        result is None
        and __import__("os").getenv("QUERY_TRACE_MODE", "fixture").lower() == "database"
    ):
        result = load_result(db, trace_id)
    if result is None:
        raise HTTPException(status_code=404, detail="trace not found")
    return QueryResponse.model_validate(result)


@router.get("/evidence/{trace_id}")
def get_evidence(trace_id: str, db: Session = Depends(get_db)) -> dict[str, object]:  # noqa: B008
    result = service.trace(trace_id)
    if (
        result is None
        and __import__("os").getenv("QUERY_TRACE_MODE", "fixture").lower() == "database"
    ):
        result = load_result(db, trace_id)
    if result is None:
        raise HTTPException(status_code=404, detail="trace not found")
    claims = result.get("claims", [])
    return {
        "trace_id": trace_id,
        "dataset_snapshot_id": result.get("dataset_snapshot_id"),
        "claims": claims,
        "warnings": result.get("warnings", []),
    }
