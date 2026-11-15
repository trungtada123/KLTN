from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.contexts.market.infrastructure.sqlalchemy_provider import SqlAlchemyMarketDataProvider
from app.db.models import (
    Base,
    InstrumentRecord,
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
    MarketFeatureRecord,
    MarketFundamentalRecord,
    PriceBarRecord,
    QuoteEventRecord,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from tests.unit.test_market_seed import _seed_module


def test_sqlalchemy_market_provider_separates_history_and_realtime() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    now = datetime(2026, 9, 10, 8, tzinfo=UTC)

    with factory() as session:
        _seed_module().seed_database(session)
        session.commit()
        instrument = session.scalar(
            select(InstrumentRecord).where(InstrumentRecord.ticker == "FPT")
        )
        assert instrument is not None
        revision = MarketDataRevisionRecord(
            id="rev-1",
            provider="ssi",
            channel="fcdata",
            source_hash="a" * 64,
            content_hash="b" * 64,
            retrieved_at=now,
            availability_policy="fixture",
            status="published",
        )
        session.add(revision)
        session.add_all(
            [
                PriceBarRecord(
                    id=1,
                    revision_id=revision.id,
                    instrument_id=instrument.id,
                    timeframe="1D",
                    ts=now - timedelta(days=1),
                    open=Decimal("99"),
                    high=Decimal("105"),
                    low=Decimal("98"),
                    close=Decimal("103"),
                    volume=100,
                    available_at=now - timedelta(hours=1),
                ),
                PriceBarRecord(
                    id=2,
                    revision_id=revision.id,
                    instrument_id=instrument.id,
                    timeframe="1D",
                    ts=now,
                    open=Decimal("103"),
                    high=Decimal("107"),
                    low=Decimal("102"),
                    close=Decimal("106"),
                    volume=120,
                    available_at=now + timedelta(hours=1),
                ),
            ]
        )
        session.add(
            QuoteEventRecord(
                id=1,
                event_id="evt-1",
                provider="ssi",
                instrument_id=instrument.id,
                event_time=now,
                price=Decimal("104"),
                volume=80,
                channel="realtime",
                available_at=now,
            )
        )
        session.add(
            MarketFundamentalRecord(
                id="fund-1",
                provider="ssi",
                instrument_id=instrument.id,
                as_of=now - timedelta(days=1),
                revision_hash="c" * 64,
                market_cap=Decimal("1000"),
                pe=Decimal("10"),
                pb=Decimal("2"),
                eps=Decimal("5"),
                roe=Decimal("12"),
                dividend_yield=Decimal("3"),
                available_at=now,
            )
        )
        feature_build = MarketFeatureBuildRecord(
            id="build-1",
            feature_set_version="technical-v1",
            input_revision_set_hash="d" * 64,
            config_hash="e" * 64,
            code_commit="market-service-v1",
            status="published",
            published_at=now,
        )
        session.add(feature_build)
        session.add(
            MarketFeatureRecord(
                id=1,
                feature_build_id=feature_build.id,
                instrument_id=instrument.id,
                timeframe="1D",
                ts=now - timedelta(days=1),
                sma20=Decimal("20"),
                sma50=Decimal("50"),
                sma200=Decimal("200"),
                rsi14=Decimal("55"),
                macd=Decimal("1.2"),
                signal=Decimal("1.0"),
                return_1d=Decimal("2"),
                volatility20=Decimal("18"),
                available_at=now,
            )
        )
        session.commit()

    provider = SqlAlchemyMarketDataProvider(factory, as_of=now)
    bars = provider.history("FPT")
    assert len(bars) == 1
    assert bars[0].close == Decimal("103.000000")
    assert provider.latest("FPT").channel == "realtime"
    assert provider.fundamentals("FPT").pe == Decimal("10.00000000")
    assert provider.technicals("FPT").sma200 == Decimal("200.00000000")
