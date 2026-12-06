from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from app.contexts.market.application.ports import MarketDataProvider
from app.contexts.market.application.technical_series import technical_series
from app.contexts.market.domain.models import PriceBar
from app.contexts.market.infrastructure.feature_builds import get_feature_build
from app.db.models import (
    InstrumentRecord,
    MarketDataRevisionRecord,
    MarketFeatureRecord,
    MarketFundamentalRecord,
    PriceBarRecord,
    QuoteEventRecord,
)
from sqlalchemy import func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session


@dataclass(frozen=True, slots=True)
class MarketIngestionResult:
    revision_id: str
    feature_build_id: str
    instruments_seen: int
    bars_inserted: int
    fundamentals_inserted: int
    quote_events_inserted: int
    features_inserted: int


def _content_hash(payload: object) -> str:
    canonical = json.dumps(payload, default=str, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _sqlite_id(session: Session, model: type[object]) -> int | None:
    bind = session.get_bind()
    if bind.dialect.name != "sqlite":
        return None
    current = session.scalar(select(func.max(model.id)))  # type: ignore[attr-defined]
    return int(current or 0) + 1


def _insert_daily_rows(
    session: Session,
    model: type[PriceBarRecord] | type[MarketFeatureRecord],
    rows: list[dict[str, object]],
) -> int:
    if not rows:
        return 0
    table = model.__table__
    if session.get_bind().dialect.name == "postgresql":
        scope = "revision_id" if model is PriceBarRecord else "feature_build_id"
        # Let PostgreSQL resolve timestamp equivalence using its session time zone.
        statement = pg_insert(table).on_conflict_do_nothing(
            index_elements=[scope, "instrument_id", "timeframe", "ts"],
        ).returning(table.c.id)
        return len(session.scalars(statement, rows).all())

    first_id = _sqlite_id(session, model)
    if first_id is not None:
        for row_id, row in enumerate(rows, start=first_id):
            row["id"] = row_id
    session.execute(insert(table), rows)
    return len(rows)


def ingest_market_snapshot(
    session: Session,
    provider: MarketDataProvider,
    *,
    tickers: list[str] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    retrieved_at: datetime | None = None,
) -> MarketIngestionResult:
    """Persist a market provider snapshot without duplicating canonical facts."""
    retrieved = retrieved_at or datetime.now(UTC)
    requested = {ticker.upper() for ticker in tickers} if tickers else None
    instruments = {
        row.ticker: row
        for row in session.scalars(select(InstrumentRecord)).all()
        if requested is None or row.ticker in requested
    }
    if requested and requested - instruments.keys():
        raise LookupError(f"instruments are not seeded: {sorted(requested - instruments.keys())}")
    if not instruments:
        raise LookupError("market instruments are not seeded")

    payload_rows: list[dict[str, object]] = []
    histories: dict[str, list[PriceBar]] = {}
    for ticker in instruments:
        bars = provider.history(ticker, start, end)
        histories[ticker] = bars
        payload_rows.append(
            {
                "ticker": ticker,
                "bars": [
                    [
                        bar.timestamp.isoformat(),
                        str(bar.open),
                        str(bar.high),
                        str(bar.low),
                        str(bar.close),
                        bar.volume,
                        str(bar.value) if bar.value is not None else None,
                    ]
                    for bar in bars
                ],
            }
        )
    source_hash = _content_hash({"provider": provider.provider_name, "rows": payload_rows})
    revision = session.scalar(
        select(MarketDataRevisionRecord).where(
            MarketDataRevisionRecord.provider == provider.provider_name,
            MarketDataRevisionRecord.source_hash == source_hash,
        )
    )
    if revision is None:
        revision = MarketDataRevisionRecord(
            id="mdr_" + source_hash[:28],
            provider=provider.provider_name,
            channel="historical",
            source_hash=source_hash,
            content_hash=source_hash,
            retrieved_at=retrieved,
            availability_policy="provider_available_at",
            status="published",
        )
        session.add(revision)
        session.flush()

    bars_inserted = 0
    fundamentals_inserted = 0
    quote_events_inserted = 0
    features_inserted = 0
    feature_build = get_feature_build(session, source_hash, retrieved, published=True)
    sqlite = session.get_bind().dialect.name == "sqlite"

    def timestamp_key(value: datetime) -> datetime:
        # SQLite's DateTime binding stores local wall-clock values without an offset.
        return value.replace(tzinfo=None) if sqlite else value

    for ticker, instrument in instruments.items():
        bars = histories[ticker]
        stored_bars = set(session.scalars(
            select(PriceBarRecord.ts).where(
                PriceBarRecord.revision_id == revision.id,
                PriceBarRecord.instrument_id == instrument.id,
                PriceBarRecord.timeframe == "1D",
            )
        ))
        bar_rows: list[dict[str, object]] = []
        for bar in bars:
            key = timestamp_key(bar.timestamp)
            if key in stored_bars:
                continue
            stored_bars.add(key)
            bar_rows.append({
                "revision_id": revision.id,
                "instrument_id": instrument.id,
                "timeframe": "1D",
                "ts": bar.timestamp,
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "volume": bar.volume,
                "value": bar.value,
                "available_at": bar.available_at,
            })
        bars_inserted += _insert_daily_rows(session, PriceBarRecord, bar_rows)

        stored_features = set(session.scalars(
            select(MarketFeatureRecord.ts).where(
                MarketFeatureRecord.feature_build_id == feature_build.id,
                MarketFeatureRecord.instrument_id == instrument.id,
                MarketFeatureRecord.timeframe == "1D",
            )
        ))
        feature_rows: list[dict[str, object]] = []
        # Each result depends only on the bars up to that point in provider order.
        for bar, technicals in zip(bars, technical_series(bars), strict=True):
            key = timestamp_key(bar.timestamp)
            if key in stored_features:
                continue
            stored_features.add(key)
            feature_rows.append({
                "feature_build_id": feature_build.id,
                "instrument_id": instrument.id,
                "timeframe": "1D",
                "ts": bar.timestamp,
                "sma20": technicals.sma20,
                "sma50": technicals.sma50,
                "sma200": technicals.sma200,
                "rsi14": technicals.rsi14,
                "macd": technicals.macd,
                "signal": technicals.signal,
                "return_1d": technicals.return_1d,
                "volatility20": technicals.volatility20,
                "available_at": bar.available_at,
            })
        features_inserted += _insert_daily_rows(session, MarketFeatureRecord, feature_rows)

        fundamental = provider.fundamentals(ticker)
        fundamental_hash = _content_hash(
            {
                "ticker": ticker,
                "as_of": fundamental.as_of.isoformat(),
                "market_cap": str(fundamental.market_cap),
                "pe": str(fundamental.pe),
                "pb": str(fundamental.pb),
                "eps": str(fundamental.eps),
                "roe": str(fundamental.roe),
                "dividend_yield": str(fundamental.dividend_yield),
            }
        )
        if (
            session.scalar(
                select(MarketFundamentalRecord.id).where(
                    MarketFundamentalRecord.instrument_id == instrument.id,
                    MarketFundamentalRecord.as_of == fundamental.as_of,
                    MarketFundamentalRecord.revision_hash == fundamental_hash,
                )
            )
            is None
        ):
            session.add(
                MarketFundamentalRecord(
                    id="fund_" + fundamental_hash[:28],
                    provider=provider.provider_name,
                    revision_id=revision.id,
                    instrument_id=instrument.id,
                    as_of=fundamental.as_of,
                    revision_hash=fundamental_hash,
                    market_cap=fundamental.market_cap,
                    pe=fundamental.pe,
                    pb=fundamental.pb,
                    eps=fundamental.eps,
                    roe=fundamental.roe,
                    dividend_yield=fundamental.dividend_yield,
                    available_at=fundamental.as_of,
                )
            )
            fundamentals_inserted += 1

        quote = provider.latest(ticker)
        event_id = _content_hash(
            {
                "provider": provider.provider_name,
                "revision_id": revision.id,
                "ticker": ticker,
                "event_time": quote.event_time.isoformat(),
                "price": str(quote.price),
                "volume": quote.volume,
            }
        )
        if (
            session.scalar(
                select(QuoteEventRecord.id).where(
                    QuoteEventRecord.provider == provider.provider_name,
                    QuoteEventRecord.event_id == event_id,
                )
            )
            is None
        ):
            values = {
                "event_id": event_id,
                "provider": provider.provider_name,
                "revision_id": revision.id,
                "instrument_id": instrument.id,
                "event_time": quote.event_time,
                "price": quote.price,
                "volume": quote.volume,
                "channel": quote.channel,
                "available_at": quote.available_at,
            }
            sqlite_id = _sqlite_id(session, QuoteEventRecord)
            if sqlite_id is not None:
                values["id"] = sqlite_id
            session.add(QuoteEventRecord(**values))
            quote_events_inserted += 1

    session.commit()
    return MarketIngestionResult(
        revision_id=revision.id,
        feature_build_id=feature_build.id,
        instruments_seen=len(instruments),
        bars_inserted=bars_inserted,
        fundamentals_inserted=fundamentals_inserted,
        quote_events_inserted=quote_events_inserted,
        features_inserted=features_inserted,
    )
