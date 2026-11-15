"""Traded value is optional source data, not volume or a derived close*volume."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from app.contexts.market.application.ingestion import ingest_market_snapshot
from app.contexts.market.domain.models import PriceBar
from app.contexts.market.infrastructure.fixture_provider import FixtureMarketDataProvider
from app.contexts.market.infrastructure.ssi_normalizers import SsiPayloadError, normalize_ohlc
from app.db.models import Base, InstrumentRecord, PriceBarRecord
from app.workers.market import (
    MarketWorkerDataError,
    _deduplicate_history_bars,
    _persist_history,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

AT = datetime(2026, 11, 6, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))


def _bar(value: Decimal | None = Decimal("1125.25")) -> PriceBar:
    return PriceBar("FPT", AT, Decimal(10), Decimal(12), Decimal(9), Decimal(11), 100, AT, value)


def _payload(**overrides):
    row = {
        "symbol": "FPT",
        "timestamp": AT.isoformat(),
        "open": "10",
        "high": "12",
        "low": "9",
        "close": "11",
        "volume": "100",
    }
    row.update(overrides)
    return {"data": [row]}


@pytest.mark.parametrize("value", ["1125.25", "0", 0])
def test_normalizer_preserves_source_traded_value_including_zero(value):
    bar = normalize_ohlc(_payload(value=value), ticker="FPT")[0]
    assert bar.value == Decimal(str(value))
    assert bar.value != bar.close * bar.volume  # never reconstruct from close price


@pytest.mark.parametrize("overrides", [{}, {"value": None}, {"value": ""}])
def test_missing_value_stays_unavailable_instead_of_zero(overrides):
    assert normalize_ohlc(_payload(**overrides), ticker="FPT")[0].value is None


@pytest.mark.parametrize("value", ["-1", "NaN", "Infinity", "oops", True, False])
def test_normalizer_rejects_invalid_value(value):
    with pytest.raises(SsiPayloadError):
        normalize_ohlc(_payload(value=value), ticker="FPT")


@pytest.mark.parametrize("value", [Decimal("-1"), Decimal("NaN"), Decimal("Infinity"), True, 0])
def test_domain_rejects_non_decimal_negative_or_nonfinite_value(value):
    with pytest.raises(ValueError, match="traded value"):
        _bar(value)


def _session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = Session(engine)
    session.add(
        InstrumentRecord(
            id="FPT",
            ticker="FPT",
            exchange="HOSE",
            company_name="FPT",
            sector="Technology",
            currency="VND",
            active=True,
        )
    )
    session.commit()
    return engine, session


def _persist(session, bar):
    return _persist_history(
        session,
        histories={"FPT": [bar]},
        tickers=("FPT",),
        history_days=10,
        retrieved_at=AT + timedelta(days=1),
        failed_tickers={},
        provider="ssi-fcdata-v3",
        protocol="v3",
    )


@pytest.mark.parametrize("value", [None, Decimal(0), Decimal("1125.25")])
def test_worker_persists_optional_value(value):
    engine, session = _session()
    try:
        _persist(session, _bar(value))
        assert session.scalar(select(PriceBarRecord.value)) == value
    finally:
        session.close()
        engine.dispose()


def test_worker_value_change_creates_revision_and_preserves_prior_facts():
    engine, session = _session()
    try:
        initial = _persist(session, _bar(None))
        changed = _persist(session, _bar(Decimal("1125.25")))
        replay = _persist(session, _bar(Decimal("1125.25")))
        assert initial["revision_id"] != changed["revision_id"]
        assert replay["revision_id"] == changed["revision_id"]
        assert replay["bars_inserted"] == 0
        values = session.scalars(select(PriceBarRecord.value).order_by(PriceBarRecord.id)).all()
        assert values == [None, Decimal("1125.25")]
    finally:
        session.close()
        engine.dispose()


def test_worker_detects_conflicting_duplicate_value_even_when_ohlcv_matches():
    with pytest.raises(MarketWorkerDataError, match="conflicting"):
        _deduplicate_history_bars("FPT", [_bar(), replace(_bar(), value=Decimal("1130"))])
    assert len(_deduplicate_history_bars("FPT", [_bar(), _bar()])) == 1


class _Provider(FixtureMarketDataProvider):
    def __init__(self, value):
        super().__init__()
        self.value = value

    def history(self, ticker, start=None, end=None):
        return [_bar(self.value)]


def test_generic_ingestion_keeps_value_and_versions_changed_value():
    engine, session = _session()
    try:
        first = ingest_market_snapshot(session, _Provider(None), tickers=["FPT"], retrieved_at=AT)
        second = ingest_market_snapshot(
            session, _Provider(Decimal("1125.25")), tickers=["FPT"], retrieved_at=AT
        )
        third = ingest_market_snapshot(
            session, _Provider(Decimal("1125.25")), tickers=["FPT"], retrieved_at=AT
        )
        assert first.revision_id != second.revision_id
        assert second.revision_id == third.revision_id
        assert third.bars_inserted == 0
        assert session.scalars(select(PriceBarRecord.value).order_by(PriceBarRecord.id)).all() == [
            None,
            Decimal("1125.25"),
        ]
    finally:
        session.close()
        engine.dispose()
