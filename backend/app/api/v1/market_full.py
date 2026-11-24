"""Paginated cached market: browser refreshes never fan out to upstream SSI."""

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app.contexts.market.application.public_quality import quality_summary, reason_code
from app.contexts.market.infrastructure.full_market_store import LOCK_ID, utc
from app.core.config import get_settings
from app.db.models import (
    InstrumentRecord,
    MarketFeatureRecord,
    MarketLatestQuoteRecord,
    MarketRuntimeRecord,
    MarketSymbolSyncRecord,
)
from app.db.session import get_db

router = APIRouter(prefix="/market/full", tags=["market-full"])
Database = Annotated[Session, Depends(get_db)]
VN = ZoneInfo("Asia/Ho_Chi_Minh")


def read_market_status(db, *, operational=False):
    settings = get_settings()
    enabled = settings.market_auto_enabled and settings.market_data_mode in {"live", "database"}
    record = db.get(MarketRuntimeRecord, "full-market")
    raw = dict(record.data) if record else {"phase": "not_started"}
    allowed = {
        "phase",
        "stream_state",
        "expected_count",
        "ready_count",
        "no_data_count",
        "failed_count",
        "pending_count",
        "history_rows",
        "snapshot_id",
        "boards",
        "discovery_state",
        "discovery_untyped_boards",
        "discovery_basis",
        "universe_published_at",
        "last_trade_at",
        "last_trade_age_seconds",
    }
    if operational:
        allowed |= {
            "cycle_pending",
            "cycle_finished",
            "stream_gaps",
            "stream_reconnects",
            "quote_queue_to_db_max_ms",
            "quote_flush_duration_ms",
            "received_events",
            "persisted_events",
            "coalesced_events",
            "invalid_events",
            "unflushed_quotes",
        }
    data = {key: value for key, value in raw.items() if key in allowed}
    age = (datetime.now(UTC) - utc(record.heartbeat_at)).total_seconds() if record else None
    leader = False
    if db.get_bind().dialect.name == "postgresql":
        leader = bool(
            db.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks "
                    "WHERE locktype='advisory' AND objid=:key AND classid=0 AND objsubid=1 "
                    "AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) "
                    "AND granted)"
                ),
                {"key": LOCK_ID},
            )
        )
    return {
        **data,
        "enabled": enabled,
        "heartbeat_at": record.heartbeat_at if record else None,
        "heartbeat_age_seconds": round(age, 1) if age is not None else None,
        "worker_running": bool(
            leader and age is not None and age < 30 and data.get("phase") != "stopped"
        ),
        "leader_lock_held": leader,
        "quote_sampling": "latest_per_symbol_per_second",
        "scope": "stocks_only_on_HOSE_HNX_UPCOM",
        "session_state": "weekend"
        if datetime.now(VN).weekday() >= 5
        else "see_provider_event_time",
    }


@router.get("/status")
def full_status(db: Database):
    return read_market_status(db)


def quote_payload(row):
    if row is None:
        return {
            "price": None,
            "volume": None,
            "event_time": None,
            "available_at": None,
            "channel": None,
            "change_pct": None,
        }
    change = (row.price / row.ref_price - 1) * 100 if row.ref_price and row.ref_price > 0 else None
    return {
        "price": row.price,
        "volume": row.volume,
        "event_time": row.event_time,
        "available_at": row.available_at,
        "channel": row.channel,
        "change_pct": change,
    }


@router.get("/instruments")
def full_instruments(
    db: Database,
    search: str = Query(default="", max_length=120),
    board: str | None = Query(default=None, pattern="^[A-Z]{1,16}$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
):
    from app.contexts.market.infrastructure.full_market_store import FULL_SLUG
    from app.db.models import UniverseMembershipRecord, UniverseVersionRecord

    universe = db.scalar(
        select(UniverseVersionRecord)
        .where(UniverseVersionRecord.slug == FULL_SLUG, UniverseVersionRecord.status == "published")
        .order_by(UniverseVersionRecord.version.desc())
        .limit(1)
    )
    if universe is None:
        return {"items": [], "total": 0, "offset": offset, "limit": limit, "universe_id": None}
    conditions = [UniverseMembershipRecord.universe_version_id == universe.id]
    if search.strip():
        escaped = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        term = "%" + escaped + "%"
        conditions.append(
            or_(
                InstrumentRecord.ticker.ilike(term, escape="\\"),
                InstrumentRecord.company_name.ilike(term, escape="\\"),
            )
        )
    if board:
        conditions.append(InstrumentRecord.exchange == board)
    query = (
        select(InstrumentRecord, MarketSymbolSyncRecord, MarketLatestQuoteRecord)
        .join(
            UniverseMembershipRecord, UniverseMembershipRecord.instrument_id == InstrumentRecord.id
        )
        .outerjoin(
            MarketSymbolSyncRecord, MarketSymbolSyncRecord.instrument_id == InstrumentRecord.id
        )
        .outerjoin(
            MarketLatestQuoteRecord, MarketLatestQuoteRecord.instrument_id == InstrumentRecord.id
        )
        .where(*conditions)
    )
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.execute(query.order_by(InstrumentRecord.ticker).offset(offset).limit(limit)).all()
    items = []
    for instrument, state, quote in rows:
        items.append(
            {
                "ticker": instrument.ticker,
                "exchange": instrument.exchange,
                "company_name": instrument.company_name,
                "sector": instrument.sector,
                "history_status": state.status if state else "pending",
                "history_rows": state.rows if state else 0,
                "rejected_count": state.quality.get("rejected_count", 0) if state else 0,
                "history_end": state.last_history_end if state else None,
                "error_code": reason_code(state.error_code) if state else None,
                "asset_type": state.quality.get("asset_type", "UNKNOWN") if state else "UNKNOWN",
                **quote_payload(quote),
            }
        )
    return {
        "items": items,
        "total": total,
        "offset": offset,
        "limit": limit,
        "universe_id": universe.id,
    }


@router.get("/history/{ticker}")
def full_history(ticker: str, db: Database):
    from app.contexts.market.infrastructure.full_market_store import old_history

    instrument = db.scalar(
        select(InstrumentRecord).where(
            InstrumentRecord.ticker == ticker.upper(), InstrumentRecord.active.is_(True)
        )
    )
    if instrument is None:
        raise HTTPException(404, "Mã chưa có trong danh sách SSI đã khám phá.")
    state = db.get(MarketSymbolSyncRecord, instrument.id)
    quote = db.get(MarketLatestQuoteRecord, instrument.id)
    bars = (
        old_history(db.get_bind(), instrument.ticker, state.revision_id)
        if state and state.revision_id
        else []
    )
    technical = (
        db.scalar(
            select(MarketFeatureRecord)
            .where(
                MarketFeatureRecord.instrument_id == instrument.id,
                MarketFeatureRecord.feature_build_id == state.feature_build_id,
            )
            .order_by(MarketFeatureRecord.ts.desc())
            .limit(1)
        )
        if state and state.feature_build_id
        else None
    )
    return {
        "ticker": instrument.ticker,
        "company_name": instrument.company_name,
        "exchange": instrument.exchange,
        "history_status": state.status if state else "pending",
        "error_code": reason_code(state.error_code) if state else None,
        "quality": quality_summary(state.quality) if state else {},
        "last_success_at": state.last_success_at if state else None,
        "revision_id": state.revision_id if state else None,
        "asset_type": state.quality.get("asset_type", "UNKNOWN") if state else "UNKNOWN",
        "quote": quote_payload(quote),
        "bars": [
            {
                **asdict(b),
                "timestamp": b.timestamp.astimezone(VN),
                "trading_date": b.timestamp.astimezone(VN).date().isoformat(),
            }
            for b in bars
        ],
        "technicals": {
            name: getattr(technical, name)
            for name in [
                "sma20",
                "sma50",
                "sma200",
                "rsi14",
                "macd",
                "signal",
                "return_1d",
                "volatility20",
            ]
        }
        if technical
        else None,
        "technical_as_of": technical.ts if technical else None,
        "note": "Giá realtime và chỉ báo từ các phiên đã đóng có thời điểm riêng.",
    }
