from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.api.v1 import market
from app.db.models import (
    Base,
    InstrumentRecord,
    MarketDataRevisionRecord,
    PriceBarRecord,
    QuoteEventRecord,
)


def test_live_projection_uses_latest_real_trade_and_published_prior_close(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    now = datetime(2026, 10, 3, 4, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(market, "datetime", Clock)
    monkeypatch.setattr(market, "_session_factory", lambda _url: factory)
    with factory() as db:
        db.add(
            InstrumentRecord(
                id="i",
                ticker="FPT",
                exchange="HOSE",
                company_name="FPT",
                sector="Technology",
                currency="VND",
            )
        )
        for key, status in [("r", "published"), ("bad", "staged")]:
            db.add(
                MarketDataRevisionRecord(
                    id=key,
                    provider="ssi-fcdata-v2",
                    channel="historical",
                    source_hash=key,
                    content_hash=key,
                    retrieved_at=now,
                    availability_policy="captured_at",
                    status=status,
                )
            )
        db.flush()
        for key, revision, ts, close in [
            (1, "r", datetime(2026, 10, 1, 17, tzinfo=UTC), 100),
            (2, "bad", datetime(2026, 10, 2, 18, tzinfo=UTC), 1),
        ]:
            db.add(
                PriceBarRecord(
                    id=key,
                    revision_id=revision,
                    instrument_id="i",
                    timeframe="1D",
                    ts=ts,
                    open=close,
                    high=close,
                    low=close,
                    close=close,
                    volume=10,
                    available_at=now,
                )
            )
        for key, provider, hour, price in [
            (1, "ssi-fcdata-v2", 2, 105),
            (2, "ssi-fcdata-v2", 3, 110),
            (3, "fixture", 4, 999),
            (4, "ssi-fcdata-v2", 5, 888),
        ]:
            db.add(
                QuoteEventRecord(
                    id=key,
                    event_id=str(key),
                    provider=provider,
                    instrument_id="i",
                    event_time=datetime(2026, 10, 3, hour, tzinfo=UTC),
                    price=price,
                    volume=200,
                    channel="signalr_x_trade",
                    available_at=datetime(2026, 10, 3, hour, tzinfo=UTC),
                )
            )
        db.commit()
    response = market._persisted_ssi_quotes()
    assert response["coverage"]["symbols"] == 1
    row = response["items"][0]
    assert row["price"] == 110
    assert row["change_pct"] == 10
    assert row["channel"] == "signalr_x_trade"
    assert row["event_at"].tzinfo is UTC
