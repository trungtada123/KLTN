"""Read-only cached public market facts for the Telegram channel."""

import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Path
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.v1.market import _persisted_ssi_quotes
from app.api.v1.query import QueryResponse, service
from app.contexts.query.infrastructure.trace_repository import persist_result
from app.core.config import get_settings
from app.db.session import get_db

router = APIRouter(prefix="/integrations/telegram", tags=["telegram"])


@router.get("/price/{ticker}", response_model=QueryResponse, response_model_exclude_none=True)
def cached_price(
    ticker: Annotated[str, Path(pattern=r"^[A-Za-z]{2,5}$")],
    db: Session = Depends(get_db),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> QueryResponse:
    """No provider request, session reuse, retrieval, LLM or fixture fallback."""
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI capture is disabled")
    ticker = ticker.upper()
    try:
        captured = _persisted_ssi_quotes()
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="SSI quote storage unavailable") from exc
    quote = next(
        (item for item in (captured or {}).get("items", []) if item["ticker"] == ticker), None
    )
    trace_id = "tr_" + secrets.token_hex(12)
    result = {
        "trace_id": trace_id,
        "status": "success" if quote else "insufficient_evidence",
        "answer": (
            f"Giá gần nhất đã lưu của {ticker}: {quote['price']}. "
            "Đây là báo giá SSI đã thu thập, không phải xác nhận giá trực tiếp tại thời điểm hỏi."
            if quote
            else f"Chưa có báo giá SSI đã lưu cho {ticker}. Không dùng giá mẫu thay thế."
        ),
        "claims": [
            {
                "id": f"cl_{trace_id}_0",
                "ticker": ticker,
                "metric": "latest_price",
                "value": quote["price"],
                "source": "ssi-fcdata",
                "claim_type": "market_metric",
                "support_status": "supported",
                "event_at": quote["event_at"],
                "available_at": quote["available_at"],
                "channel": quote["channel"],
            }
        ]
        if quote
        else [],
        "warnings": ["cached_quote_only", "quote_may_be_stale"],
        "dataset_snapshot_id": "ssi-fcdata-captured",
    }
    # PostgreSQL JSON columns require JSON-compatible timestamps, not datetime objects.
    result = QueryResponse.model_validate(result).model_dump(mode="json")
    try:
        persist_result(
            db, result=result, question=f"Giá đã lưu {ticker}", user_id=x_user_id, as_of=None
        )
    except (SQLAlchemyError, ValueError):
        db.rollback()
        result["warnings"].append("trace_persistence_unavailable")
    service.register_result(result)
    return QueryResponse.model_validate(result)
