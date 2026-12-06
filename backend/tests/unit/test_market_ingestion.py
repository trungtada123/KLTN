from datetime import UTC, datetime, timedelta

import pytest

from app.contexts.market.application import ingestion
from app.contexts.market.application.ingestion import ingest_market_snapshot
from app.contexts.market.application.service import calculate_technicals
from app.contexts.market.infrastructure.fixture_provider import FixtureMarketDataProvider
from app.db.models import (
    Base,
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
    MarketFeatureRecord,
    PriceBarRecord,
    QuoteEventRecord,
)
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from tests.unit.test_market_seed import _seed_module


def test_fixture_market_ingestion_is_idempotent() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    provider = FixtureMarketDataProvider()
    start = datetime(2026, 9, 8, 8, tzinfo=UTC)
    end = datetime(2026, 9, 9, 8, tzinfo=UTC)

    with Session(engine) as session:
        _seed_module().seed_database(session)
        session.commit()
        first = ingest_market_snapshot(
            session,
            provider,
            tickers=["FPT"],
            start=start,
            end=end,
            retrieved_at=end,
        )
        second = ingest_market_snapshot(
            session,
            provider,
            tickers=["FPT"],
            start=start,
            end=end,
            retrieved_at=end,
        )
        assert first.instruments_seen == 1
        assert first.bars_inserted == 2
        assert first.fundamentals_inserted == 1
        assert first.quote_events_inserted == 1
        assert first.features_inserted == 2
        assert second.bars_inserted == 0
        assert second.fundamentals_inserted == 0
        assert second.quote_events_inserted == 0
        assert second.features_inserted == 0
        assert session.scalar(select(func.count()).select_from(MarketDataRevisionRecord)) == 1
        assert session.scalar(select(func.count()).select_from(PriceBarRecord)) == 2
        assert session.scalar(select(func.count()).select_from(QuoteEventRecord)) == 1
        assert session.scalar(select(func.count()).select_from(MarketFeatureBuildRecord)) == 1
        assert session.scalar(select(func.count()).select_from(MarketFeatureRecord)) == 2


def test_fixture_series_preserves_prefix_values_on_partial_replay(monkeypatch) -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    end = datetime(2026, 9, 9, 8, tzinfo=UTC)
    start = end - timedelta(days=75)
    provider = FixtureMarketDataProvider(as_of=end)
    bars = provider.history("FPT", start, end)
    calls = []
    series = ingestion.technical_series

    def traced_series(history):
        calls.append(len(history))
        return series(history)

    monkeypatch.setattr(ingestion, "technical_series", traced_series)
    with Session(engine) as session:
        _seed_module().seed_database(session)
        session.commit()
        inputs = dict(tickers=["FPT"], start=start, end=end, retrieved_at=end)
        original = ingest_market_snapshot(session, provider, **inputs)
        features = session.scalars(select(MarketFeatureRecord).order_by(MarketFeatureRecord.ts)).all()
        for index in (0, 14, 25, 33, len(bars) - 1):
            expected = calculate_technicals(bars[: index + 1])
            for field in ("sma20", "rsi14", "macd", "signal", "return_1d", "volatility20"):
                value = getattr(expected, field)
                saved = getattr(features[index], field)
                if value is None:
                    assert saved is None
                else:
                    assert float(saved) == pytest.approx(float(value), abs=1e-8)
            assert features[index].available_at == bars[index].available_at.replace(tzinfo=None)

        deleted_ts = features[25].ts
        session.delete(features[25])
        session.delete(session.scalar(select(PriceBarRecord).where(PriceBarRecord.ts == deleted_ts)))
        session.commit()
        replay = ingest_market_snapshot(session, provider, **inputs)
        assert calls == [len(bars), len(bars)]
        assert replay.revision_id == original.revision_id
        assert replay.feature_build_id == original.feature_build_id
        assert (replay.bars_inserted, replay.features_inserted) == (1, 1)
        assert session.scalar(select(func.count()).select_from(PriceBarRecord)) == len(bars)
        assert session.scalar(select(func.count()).select_from(MarketFeatureRecord)) == len(bars)
        restored = session.scalar(select(PriceBarRecord).where(PriceBarRecord.ts == deleted_ts))
        assert (restored.timezone, restored.adjustment_type) == ("Asia/Ho_Chi_Minh", "unadjusted")
