"""Read-only cached public market facts for the Telegram channel."""

import secrets
from datetime import UTC, datetime
from typing import Annotated
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.v1.conversation_access import PrivateConversationRoute
from app.api.v1.credentials import Vault, request_vault
from app.api.v1.market import _persisted_ssi_quotes
from app.api.v1.portfolio import saved_ssi_account_numbers, ssi_accounts
from app.api.v1.query import (
    QueryOptions,
    QueryRequest,
    QueryResponse,
    _execute_portfolio_chat,
    service,
)
from app.contexts.identity.application.credential_vault import ProviderService
from app.contexts.identity.application.telegram_link import linked_account
from app.contexts.identity.application.portfolio_ai_consent import portfolio_ai_allowed
from app.contexts.market.infrastructure.full_market_store import utc
from app.contexts.query.application.conversation_history import ConversationOwner
from app.contexts.query.infrastructure.trace_repository import persist_result
from app.core.config import get_settings
from app.db.models import InstrumentRecord, MarketLatestQuoteRecord
from app.db.session import get_db
from app.integrations.telegram.security import portfolio_service_key, valid_bot_token

router = APIRouter(prefix="/integrations/telegram", tags=["telegram"])
private_router = APIRouter(route_class=PrivateConversationRoute)
_VN = ZoneInfo("Asia/Ho_Chi_Minh")


class LinkedPortfolioQuestion(BaseModel):
    chat_id: int = Field(gt=0, strict=True)
    question: str = Field(min_length=1, max_length=1000)


@private_router.post("/portfolio-agent")
async def portfolio_agent(
    body: LinkedPortfolioQuestion,
    request: Request,
    response: Response,
    vault: Annotated[Vault, Depends(request_vault)],
    db: Annotated[Session, Depends(get_db)],
    x_astrofi_telegram_key: Annotated[str, Header()] = "",
) -> dict:
    token = get_settings().telegram_bot_token
    if not valid_bot_token(token) or not secrets.compare_digest(
        x_astrofi_telegram_key.encode(),
        portfolio_service_key(token).encode(),
    ):
        raise HTTPException(404, "Not found")
    bot_id = token.strip().split(":", 1)[0]
    link = linked_account(db, bot_id, body.chat_id)
    if link is None:
        return {"status": "unlinked"}
    user_id = link[0]
    if not portfolio_ai_allowed(db, user_id):
        return {"status": "consent_required"}
    session_id = vault.latest_authenticated_session_id(user_id, ProviderService.TRADING)
    if session_id:
        accounts = await ssi_accounts(response, session_id, vault, user_id)
        numbers = [row.account_no for row in accounts if (row.account_type or "").upper() == "CASH"]
    else:
        numbers = saved_ssi_account_numbers(db, user_id)
    if len(numbers) != 1:
        return {"status": "account_required"}
    result = await _execute_portfolio_chat(
        QueryRequest(
            question=body.question,
            channel="telegram",
            conversation_id=uuid4(),
            options=QueryOptions(portfolio_account=numbers[0]),
        ),
        vault,
        db,
        getattr(request.app.state, "financial_reports", None),
        ConversationOwner.from_credentials(None, user_id),
        str(uuid4()),
        request,
    )
    db.rollback()
    if linked_account(db, bot_id, body.chat_id) != link:
        return {"status": "unlinked"}
    if not portfolio_ai_allowed(db, user_id):
        return {"status": "consent_required"}
    return {"status": "ready", "result": result.model_dump(mode="json", exclude_none=True)}


def _saved_quote(db: Session, ticker: str) -> dict | None:
    # The full-market collector maintains one SSI price per symbol for the web too.
    now = datetime.now(UTC)
    quotes = db.scalars(
        select(MarketLatestQuoteRecord)
        .join(InstrumentRecord, InstrumentRecord.id == MarketLatestQuoteRecord.instrument_id)
        .where(
            InstrumentRecord.ticker == ticker,
            InstrumentRecord.active.is_(True),
            MarketLatestQuoteRecord.event_time <= now,
            MarketLatestQuoteRecord.available_at <= now,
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
        amount = (
            f"{quote['price']:,.2f}".rstrip("0").rstrip(".").translate(str.maketrans(",.", ".,"))
        )
        closed = quote["channel"] == "historical_close"
        if closed:
            answer = f"{ticker} đóng cửa phiên {event:%d/%m/%Y} ở {amount} đồng/cổ phiếu."
        else:
            answer = f"SSI ghi nhận {ticker} ở {amount} đồng/cổ phiếu lúc {event:%H:%M} ngày {event:%d/%m/%Y}."
            warnings.append("quote_may_be_stale")
        claims.append(
            {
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
            }
        )
    result = dict(
        trace_id=trace_id,
        status="success" if quote else "insufficient_evidence",
        answer=answer,
        claims=claims,
        warnings=warnings,
        dataset_snapshot_id="ssi-fcdata-captured",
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


router.include_router(private_router)
