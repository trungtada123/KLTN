import json
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.v1.market import provider as market_provider
from app.contexts.market.application.service import MarketService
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
    db: Session = Depends(get_db),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> QueryResponse:
    result = service.answer(request)
    if gemini_text_to_sql.enabled():
        try:
            route_text = await gemini_text_to_sql.route(
                request.question, user_id=x_user_id or "demo-user"
            )
            # Keep the deterministic MarketService as the source of truth. The
            # model classifies the agent, while no model-generated SQL is
            # executed until a read-only DB adapter is explicitly enabled.
            route = json.loads(route_text)
            if isinstance(route, dict) and route.get("agent") not in (None, "market"):
                result["warnings"].append("Gemini định tuyến sang agent chưa được bật")
            else:
                sql = "deterministic_market_service"
                claims = result.get("claims", [])
                if __import__("os").getenv("MARKET_DATA_MODE", "fixture").lower() == "database":
                    plan = await gemini_text_to_sql.plan_sql(request.question)
                    sql = validate_readonly_select(plan["sql"])
                    rows = execute_readonly_sql(db, sql)
                    claims = rows
                result["answer"] = await gemini_text_to_sql.answer(
                    request.question,
                    sql,
                    claims,
                    user_id=x_user_id or "demo-user",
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
