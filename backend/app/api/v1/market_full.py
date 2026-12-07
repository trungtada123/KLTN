"""Paginated cached market: browser refreshes never fan out to upstream SSI."""

from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app.contexts.market.application.public_quality import quality_summary, reason_code
from app.contexts.market.application.service import calculate_technicals
from app.contexts.market.application.technical_series import FEATURE_SET_VERSION
from app.contexts.market.infrastructure.full_market_store import LOCK_ID, utc
from app.core.config import get_settings
from app.db.models import (
    InstrumentRecord,
    MarketFeatureBuildRecord,
    MarketFeatureRecord,
    MarketLatestQuoteRecord,
    MarketRuntimeRecord,
    MarketSessionReferenceRecord,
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
        "history_start",
        "history_end",
        "target_history_end",
        "minute_recovery_state",
        "minute_recovery_basis",
        "minute_recovery_through",
        "snapshot_id",
        "reconciled_snapshot_id",
        "reconciled_history_end",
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
            "minute_recovery_failed",
            "minute_recovery_inserted",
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
            leader and age is not None and 0 <= age < 30 and data.get("phase") != "stopped"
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


def quote_payload(row, *, reference=None, previous=None):
    if row is None:
        return {
            "price": None,
            "volume": None,
            "event_time": None,
            "available_at": None,
            "channel": None,
            "change_pct": None,
            "reference_price": None,
            "change_reference_pct": None,
            "previous_close": None,
            "previous_close_date": None,
            "change_previous_close_pct": None,
        }
    change = (row.price / row.ref_price - 1) * 100 if row.ref_price and row.ref_price > 0 else None
    quote_day = utc(row.event_time).astimezone(VN).date()
    reference_price = (
        reference.reference_price if reference and reference.trading_date == quote_day
        and reference.instrument_id == row.instrument_id and reference.reference_price > 0 else None
    )
    previous_day = previous.timestamp.astimezone(VN).date() if previous else None
    has_previous = previous is not None and previous_day < quote_day and previous.close > 0
    return {
        "price": row.price,
        "volume": row.volume,
        "event_time": row.event_time,
        "available_at": row.available_at,
        "channel": row.channel,
        "change_pct": change,
        "reference_price": reference_price,
        "change_reference_pct": (row.price / reference_price - 1) * 100 if reference_price else None,
        "previous_close": previous.close if has_previous else None,
        "previous_close_date": previous_day if has_previous else None,
        "change_previous_close_pct": (row.price / previous.close - 1) * 100 if has_previous else None,
    }


def liquidity_20(bars):
    if len(bars) < 21:
        return None
    average = Decimal(sum(bar.volume for bar in bars[-21:-1])) / 20
    latest = bars[-1]
    return {
        "trading_date": latest.timestamp.astimezone(VN).date(),
        "session_volume": latest.volume,
        "average_previous_20": average,
        "relative_volume": Decimal(latest.volume) / average if average > 0 else None,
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
    quote_days = {q.instrument_id: utc(q.event_time).astimezone(VN).date() for _, _, q in rows if q}
    references = {
        (ref.instrument_id, ref.trading_date): ref
        for ref in db.scalars(
            select(MarketSessionReferenceRecord).where(
                MarketSessionReferenceRecord.instrument_id.in_(quote_days),
                MarketSessionReferenceRecord.trading_date.in_(set(quote_days.values())),
            )
        )
    } if quote_days else {}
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
                **quote_payload(quote, reference=references.get((instrument.id, quote_days.get(instrument.id)))),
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
    quote_day = utc(quote.event_time).astimezone(VN).date() if quote else None
    reference = db.get(MarketSessionReferenceRecord, (instrument.id, quote_day)) if quote_day else None
    bars = (
        old_history(db.get_bind(), instrument.ticker, state.revision_id)
        if state and state.revision_id
        else []
    )
    technical = (
        db.scalar(
            select(MarketFeatureRecord)
            .join(MarketFeatureBuildRecord)
            .where(
                MarketFeatureRecord.instrument_id == instrument.id,
                MarketFeatureRecord.feature_build_id == state.feature_build_id,
                MarketFeatureBuildRecord.feature_set_version == FEATURE_SET_VERSION,
            )
            .order_by(MarketFeatureRecord.ts.desc())
            .limit(1)
        )
        if state and state.feature_build_id
        else None
    )
    technical_as_of = technical.ts if technical else (bars[-1].timestamp if bars else None)
    if technical is None and bars:
        technical = calculate_technicals(bars)
    previous = next(
        (bar for bar in reversed(bars) if bar.timestamp.astimezone(VN).date() < quote_day), None,
    ) if quote_day else None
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
        "quote": quote_payload(quote, reference=reference, previous=previous),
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
        "technical_as_of": technical_as_of,
        "technical_version": FEATURE_SET_VERSION if technical else None,
        "liquidity_20": liquidity_20(bars),
        "note": "Giá realtime và chỉ báo từ các phiên đã đóng có thời điểm riêng.",
    }
