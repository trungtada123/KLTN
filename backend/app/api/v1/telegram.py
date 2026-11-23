"""Read-only cached public market facts for the Telegram channel."""

import secrets
from datetime import UTC, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Path
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.v1.market import _persisted_ssi_quotes
from app.api.v1.query import QueryResponse, service
from app.contexts.market.infrastructure.full_market_store import utc
from app.contexts.query.infrastructure.trace_repository import persist_result
from app.core.config import get_settings
from app.db.models import InstrumentRecord, MarketLatestQuoteRecord
from app.db.session import get_db

router = APIRouter(prefix="/integrations/telegram", tags=["telegram"])
_VN = ZoneInfo("Asia/Ho_Chi_Minh")


def _saved_quote(db: Session, ticker: str) -> dict | None:
    # The full-market collector maintains one SSI price per symbol for the web too.
    now = datetime.now(UTC)
    quotes = db.scalars(
        select(MarketLatestQuoteRecord)
        .join(InstrumentRecord, InstrumentRecord.id == MarketLatestQuoteRecord.instrument_id)
        .where(
            InstrumentRecord.ticker == ticker, InstrumentRecord.active.is_(True),
            MarketLatestQuoteRecord.event_time <= now, MarketLatestQuoteRecord.available_at <= now,
            MarketLatestQuoteRecord.price > 0,
        )
        .limit(2)
    ).all()
    if len(quotes) > 1:
        return None
    if quotes:
        quote = quotes[0]
        return {
            "ticker": ticker,
            "price": float(quote.price),
            "event_at": quote.event_time,
            "available_at": quote.available_at,
            "channel": quote.channel,
        }
    # Older collector profiles only maintain the captured event store.
    captured = _persisted_ssi_quotes()
    matching = [item for item in (captured or {}).get("items", []) if item["ticker"] == ticker]
    return matching[0] if len(matching) == 1 else None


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
        quote = _saved_quote(db, ticker)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="SSI quote storage unavailable") from exc
    trace_id = "tr_" + secrets.token_hex(12)
    warnings = ["cached_quote_only"]
    claims = []
    answer = f"Chưa có giá SSI đã lưu cho {ticker}. Bạn kiểm tra lại mã chứng khoán nhé."
    if quote:
        event = utc(quote["event_at"]).astimezone(_VN)
        amount = f"{quote['price']:,.2f}".rstrip("0").rstrip(".").translate(str.maketrans(",.", ".,"))
        closed = quote["channel"] == "historical_close"
        if closed:
            answer = f"{ticker} đóng cửa phiên {event:%d/%m/%Y} ở {amount} đồng/cổ phiếu."
        else:
            answer = f"SSI ghi nhận {ticker} ở {amount} đồng/cổ phiếu lúc {event:%H:%M} ngày {event:%d/%m/%Y}."
            warnings.append("quote_may_be_stale")
        claims.append({
            "id": f"cl_{trace_id}_0",
            "ticker": ticker,
            "metric": "close" if closed else "latest_price",
            "value": quote["price"],
            "source": "ssi-fcdata",
            "claim_type": "market_metric",
            "support_status": "supported",
            "trading_date": event.date().isoformat(),
            "event_at": quote["event_at"],
            "available_at": quote["available_at"],
            "channel": quote["channel"],
        })
    result = dict(
        trace_id=trace_id, status="success" if quote else "insufficient_evidence",
        answer=answer, claims=claims, warnings=warnings, dataset_snapshot_id="ssi-fcdata-captured",
    )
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
