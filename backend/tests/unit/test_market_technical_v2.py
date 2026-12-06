from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.api.v1.market_full import liquidity_20, quote_payload
from app.contexts.market.application.service import calculate_technicals
from app.contexts.market.application.technical_series import technical_series
from app.contexts.market.domain.models import PriceBar


def make_bars(closes):
    start = datetime(2026, 11, 1, 9, tzinfo=UTC)
    return [
        PriceBar("AAA", start + timedelta(days=i), *(Decimal(close),) * 4, i * 100,
                 start + timedelta(days=i))
        for i, close in enumerate(closes)
    ]


def test_wilder_carries_the_seed_forward_and_flat_seed_is_neutral():
    bars = make_bars([10, *([11, 10] * 7), 12])
    series = technical_series(bars)
    assert series[13].rsi14 is None
    assert series[14].rsi14 == 50
    assert abs(series[15].rsi14 - Decimal(100 * 17) / 30) < Decimal("1e-24")
    assert calculate_technicals(bars) == series[-1]
    assert calculate_technicals(make_bars([10] * 15)).rsi14 == 50


def test_macd_and_signal_have_separate_warmup_boundaries():
    series = technical_series(make_bars(range(1, 35)))
    assert series[24].macd is None
    assert series[25].macd == 7
    assert series[32].signal is None
    assert series[33].signal == 7


def test_separate_reference_and_previous_close_with_same_day_guard():
    prior = make_bars([31300])[0]
    date_of_quote = date(2026, 11, 2)
    quote = SimpleNamespace(instrument_id="i", event_time=prior.timestamp + timedelta(days=1),
                            price=Decimal(31100), volume=100, ref_price=Decimal(31300),
                            available_at=prior.timestamp, channel="historical_close")
    reference = SimpleNamespace(instrument_id="i", trading_date=date_of_quote,
                                reference_price=Decimal(31200))
    payload = quote_payload(quote, reference=reference, previous=prior)
    assert payload["change_reference_pct"].quantize(Decimal(".01")) == Decimal("-.32")
    assert payload["change_previous_close_pct"].quantize(Decimal(".01")) == Decimal("-.64")
    reference.trading_date -= timedelta(days=1)
    assert quote_payload(quote, reference=reference, previous=prior)["change_reference_pct"] is None


def test_liquidity_excludes_the_latest_bar():
    bars = make_bars(range(1, 22))
    assert liquidity_20(bars[:-1]) is None
    result = liquidity_20(bars)
    assert result["average_previous_20"] == 950
    assert result["session_volume"] == 2000
    assert result["relative_volume"] == Decimal(2000) / 950
