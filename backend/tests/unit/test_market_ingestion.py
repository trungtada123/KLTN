from datetime import UTC, datetime

from app.contexts.market.application.ingestion import ingest_market_snapshot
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
