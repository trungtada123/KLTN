from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from app.contexts.market.application.snapshots import (
    snapshot_as_of,
    snapshot_feature_build_ids,
    snapshot_revision_ids,
)
from app.contexts.market.domain.models import (
    FundamentalSnapshot,
    Instrument,
    PriceBar,
    QuoteEvent,
    TechnicalSnapshot,
)
from app.db.models import (
    InstrumentRecord,
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
    MarketFeatureRecord,
    MarketFundamentalRecord,
    PriceBarRecord,
    QuoteEventRecord,
    UniverseMembershipRecord,
    UniverseVersionRecord,
)
from sqlalchemy import or_, select
from sqlalchemy.orm import Session


class SqlAlchemyMarketDataProvider:
    """Read-only market projection over the normalized SSI market schema."""

    provider_name = "ssi-database"

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        universe_slug: str = "popular-50",
        universe_version: int = 1,
        as_of: datetime | None = None,
        snapshot_id: str | None = None,
    ) -> None:
        self._session_factory = session_factory
        self.universe_slug = universe_slug
        self.universe_version = universe_version
        self.as_of = as_of or datetime.now(UTC)
        self.snapshot_id = snapshot_id

    def _universe_id(self, session: Session) -> str:
        row = session.scalar(
            select(UniverseVersionRecord).where(
                UniverseVersionRecord.slug == self.universe_slug,
                UniverseVersionRecord.version == self.universe_version,
                UniverseVersionRecord.status == "published",
            )
        )
        if row is None:
            raise LookupError("published market universe is not seeded")
        return row.id

    @staticmethod
    def _utc(value: datetime) -> datetime:
        """Keep the provider domain contract timezone-aware across DB engines."""

        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def list_instruments(self) -> list[Instrument]:
        with self._session_factory() as session:
            if self.snapshot_id is not None:
                return [Instrument(row.ticker,row.exchange,row.company_name,row.sector,row.currency)
                        for row in self._snapshot_instruments(session)]
            universe_id = self._universe_id(session)
            rows = session.scalars(
                select(InstrumentRecord)
                .join(
                    UniverseMembershipRecord,
                    UniverseMembershipRecord.instrument_id == InstrumentRecord.id,
                )
                .where(UniverseMembershipRecord.universe_version_id == universe_id)
                .order_by(UniverseMembershipRecord.rank)
            ).all()
            return [
                Instrument(
                    ticker=row.ticker,
                    exchange=row.exchange,
                    company_name=row.company_name,
                    sector=row.sector,
                    currency=row.currency,
                )
                for row in rows
            ]

    def _instrument(self, session: Session, ticker: str) -> InstrumentRecord:
        if self.snapshot_id is not None:
            row = next((r for r in self._snapshot_instruments(session) if r.ticker == ticker.upper()),None)
            if row is None:
                raise KeyError(ticker.upper())
            return row
        universe_id = self._universe_id(session)
        row = session.scalar(
            select(InstrumentRecord)
            .join(
                UniverseMembershipRecord,
                UniverseMembershipRecord.instrument_id == InstrumentRecord.id,
            )
            .where(
                UniverseMembershipRecord.universe_version_id == universe_id,
                InstrumentRecord.ticker == ticker.upper(),
            )
        )
        if row is None:
            raise KeyError(ticker.upper())
        return row

    def _snapshot_instruments(self, session: Session) -> list[InstrumentRecord]:
        cutoff, revision_ids, _ = self._scope(session)
        covered = select(PriceBarRecord.instrument_id).where(
            PriceBarRecord.revision_id.in_(revision_ids or set()),
            PriceBarRecord.timeframe == '1D',
            PriceBarRecord.available_at <= cutoff, PriceBarRecord.ts <= cutoff)
        return list(session.scalars(select(InstrumentRecord).where(
            InstrumentRecord.id.in_(covered)).order_by(InstrumentRecord.ticker)).all())

    def _scope(self, session: Session) -> tuple[datetime, set[str] | None, set[str] | None]:
        """Resolve one immutable PIT scope for every read in this session."""

        if self.snapshot_id is None:
            return self.as_of, None, None
        return (
            snapshot_as_of(session, self.snapshot_id),
            snapshot_revision_ids(session, self.snapshot_id),
            snapshot_feature_build_ids(session, self.snapshot_id),
        )

    def history(
        self,
        ticker: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[PriceBar]:
        with self._session_factory() as session:
            instrument = self._instrument(session, ticker)
            effective_as_of, revision_ids, _ = self._scope(session)
            conditions = [
                PriceBarRecord.instrument_id == instrument.id,
                PriceBarRecord.timeframe == '1D',
                PriceBarRecord.available_at <= effective_as_of,
                PriceBarRecord.ts <= effective_as_of,
                MarketDataRevisionRecord.status == "published",
            ]
            if revision_ids is not None:
                if not revision_ids:
                    raise LookupError("market snapshot has no market revision")
                conditions.append(PriceBarRecord.revision_id.in_(revision_ids))
            if start is not None:
                conditions.append(PriceBarRecord.ts >= start)
            if end is not None:
                conditions.append(PriceBarRecord.ts <= end)
            rows = session.scalars(
                select(PriceBarRecord)
                .join(
                    MarketDataRevisionRecord,
                    MarketDataRevisionRecord.id == PriceBarRecord.revision_id,
                )
                .where(*conditions)
                .order_by(PriceBarRecord.ts, MarketDataRevisionRecord.retrieved_at.desc())
            ).all()
            unique: dict[datetime, PriceBarRecord] = {}
            for row in rows:
                unique.setdefault(row.ts, row)
            return [
                PriceBar(
                    ticker=instrument.ticker,
                    timestamp=self._utc(row.ts),
                    open=row.open,
                    high=row.high,
                    low=row.low,
                    close=row.close,
                    volume=row.volume,
                    available_at=self._utc(row.available_at),
                    value=row.value,
                )
                for row in unique.values()
            ]

    def fundamentals(self, ticker: str) -> FundamentalSnapshot:
        with self._session_factory() as session:
            instrument = self._instrument(session, ticker)
            effective_as_of, revision_ids, _ = self._scope(session)
            conditions = [
                MarketFundamentalRecord.instrument_id == instrument.id,
                MarketFundamentalRecord.available_at <= effective_as_of,
            ]
            if revision_ids is not None:
                if not revision_ids:
                    raise LookupError("market snapshot has no market revision")
                conditions.append(MarketFundamentalRecord.revision_id.in_(revision_ids))
            row = session.scalar(
                select(MarketFundamentalRecord)
                .outerjoin(
                    MarketDataRevisionRecord,
                    MarketDataRevisionRecord.id == MarketFundamentalRecord.revision_id,
                )
                .where(
                    *conditions,
                    or_(
                        MarketFundamentalRecord.revision_id.is_(None),
                        MarketDataRevisionRecord.status == "published",
                    ),
                )
                .order_by(
                    MarketFundamentalRecord.as_of.desc(),
                    MarketFundamentalRecord.revision_hash.desc(),
                )
            )
            if row is None:
                raise KeyError(ticker.upper())
            values = (row.market_cap, row.pe, row.pb, row.eps, row.roe, row.dividend_yield)
            if any(value is None for value in values):
                raise ValueError(f"incomplete fundamentals for {ticker.upper()}")
            return FundamentalSnapshot(
                ticker=instrument.ticker,
                as_of=self._utc(row.as_of),
                market_cap=row.market_cap,
                pe=row.pe,
                pb=row.pb,
                eps=row.eps,
                roe=row.roe,
                dividend_yield=row.dividend_yield,
            )

    def technicals(self, ticker: str) -> TechnicalSnapshot:
        """Read the latest published, point-in-time feature row."""
        with self._session_factory() as session:
            instrument = self._instrument(session, ticker)
            effective_as_of, _, feature_build_ids = self._scope(session)
            conditions = [
                MarketFeatureRecord.instrument_id == instrument.id,
                MarketFeatureRecord.available_at <= effective_as_of,
                MarketFeatureBuildRecord.status == "published",
            ]
            if feature_build_ids is not None:
                if not feature_build_ids:
                    raise LookupError("market snapshot has no feature build")
                conditions.append(MarketFeatureRecord.feature_build_id.in_(feature_build_ids))
            row = session.scalar(
                select(MarketFeatureRecord)
                .join(
                    MarketFeatureBuildRecord,
                    MarketFeatureBuildRecord.id == MarketFeatureRecord.feature_build_id,
                )
                .where(*conditions)
                .order_by(MarketFeatureRecord.ts.desc())
            )
            if row is None:
                raise KeyError(ticker.upper())
            return TechnicalSnapshot(
                sma20=row.sma20,
                sma50=row.sma50,
                sma200=row.sma200,
                rsi14=row.rsi14,
                macd=row.macd,
                signal=row.signal,
                return_1d=row.return_1d,
                volatility20=row.volatility20,
            )

    def latest(self, ticker: str) -> QuoteEvent:
        with self._session_factory() as session:
            instrument = self._instrument(session, ticker)
            effective_as_of, revision_ids, _ = self._scope(session)
            conditions = [
                QuoteEventRecord.instrument_id == instrument.id,
                QuoteEventRecord.available_at <= effective_as_of,
            ]
            if revision_ids is not None:
                if not revision_ids:
                    raise LookupError("market snapshot has no market revision")
                conditions.append(QuoteEventRecord.revision_id.in_(revision_ids))
            row = session.scalar(
                select(QuoteEventRecord)
                .outerjoin(
                    MarketDataRevisionRecord,
                    MarketDataRevisionRecord.id == QuoteEventRecord.revision_id,
                )
                .where(
                    *conditions,
                    or_(
                        QuoteEventRecord.revision_id.is_(None),
                        MarketDataRevisionRecord.status == "published",
                    ),
                )
                .order_by(QuoteEventRecord.event_time.desc())
            )
            if row is not None:
                return QuoteEvent(
                    ticker=instrument.ticker,
                    event_time=self._utc(row.event_time),
                    price=row.price,
                    volume=row.volume,
                    available_at=self._utc(row.available_at),
                    channel=row.channel,
                )
        effective_as_of = self.as_of
        if self.snapshot_id is not None:
            with self._session_factory() as session:
                effective_as_of = snapshot_as_of(session, self.snapshot_id)
        bars = self.history(ticker, end=effective_as_of)
        if not bars:
            raise KeyError(ticker.upper())
        bar = bars[-1]
        return QuoteEvent(
            ticker=bar.ticker,
            event_time=bar.timestamp,
            price=bar.close,
            volume=bar.volume,
            available_at=bar.available_at,
            channel="historical-fallback",
        )
