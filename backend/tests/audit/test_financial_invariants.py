"""Regression checks for the data-integrity findings from the QA audit."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app.api.v1 import backtest
from app.contexts.market.domain.models import PriceBar, QuoteEvent


@pytest.mark.parametrize("price", ["Infinity", "NaN"])
def test_quote_rejects_nonfinite_price(price):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(ValueError):
        QuoteEvent("AAA", now, Decimal(price), 1, now)


def test_bar_rejects_infinite_ohlc():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(ValueError):
        PriceBar("AAA", now, *(Decimal("Infinity"),) * 4, volume=1, available_at=now)


@pytest.mark.parametrize("volume", [float("inf"), float("nan"), 1.5, True])
def test_volume_must_be_a_finite_integer(volume):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(ValueError):
        QuoteEvent("AAA", now, Decimal(100), volume, now)
    with pytest.raises(ValueError):
        PriceBar("AAA", now, *(Decimal(100),) * 4, volume=volume, available_at=now)


def test_backtest_rejects_symbols_with_disjoint_trading_dates(monkeypatch):
    def bars(ticker, offset):
        return tuple(
            PriceBar(ticker, day, Decimal(100), Decimal(110), Decimal(90), Decimal(100), 100, day)
            for day in (
                datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=offset + i) for i in range(3)
            )
        )

    class Provider:
        def history(self, ticker, start, end):
            return bars(ticker, 0 if ticker == "AAA" else 30)

    monkeypatch.setattr(backtest, "_resolve_provider", lambda _: (Provider(), None))
    # January and February sessions must never be rewritten onto a common date.
    with pytest.raises(HTTPException) as rejected:
        backtest.run_backtest(backtest.BacktestRequest(tickers=["AAA", "BBB"]))
    assert rejected.value.status_code == 422
