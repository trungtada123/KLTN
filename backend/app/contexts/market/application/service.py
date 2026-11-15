from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from app.contexts.market.application.ports import MarketDataProvider
from app.contexts.market.domain.models import PriceBar, TechnicalSnapshot


def _ema(values: list[Decimal], period: int) -> list[Decimal]:
    if not values:
        return []
    multiplier = Decimal(2) / Decimal(period + 1)
    result = [values[0]]
    for value in values[1:]:
        result.append((value - result[-1]) * multiplier + result[-1])
    return result


def calculate_technicals(bars: list[PriceBar]) -> TechnicalSnapshot:
    closes = [bar.close for bar in bars]
    sma20 = sum(closes[-20:]) / Decimal(20) if len(closes) >= 20 else None
    sma50 = sum(closes[-50:]) / Decimal(50) if len(closes) >= 50 else None
    sma200 = sum(closes[-200:]) / Decimal(200) if len(closes) >= 200 else None
    rsi14: Decimal | None = None
    if len(closes) >= 15:
        changes = [closes[i] - closes[i - 1] for i in range(len(closes) - 14, len(closes))]
        gain = sum((max(change, Decimal(0)) for change in changes), Decimal(0)) / Decimal(14)
        loss = sum((max(-change, Decimal(0)) for change in changes), Decimal(0)) / Decimal(14)
        rsi14 = (
            Decimal(100) if loss == 0 else Decimal(100) - Decimal(100) / (Decimal(1) + gain / loss)
        )
    ema12, ema26 = _ema(closes, 12), _ema(closes, 26)
    macd_series = [left - right for left, right in zip(ema12, ema26, strict=True)]
    signal_series = _ema(macd_series, 9)
    return_1d = (closes[-1] / closes[-2] - 1) * 100 if len(closes) >= 2 else None
    volatility20: Decimal | None = None
    if len(closes) >= 21:
        returns = [closes[i] / closes[i - 1] - 1 for i in range(len(closes) - 20, len(closes))]
        mean = sum(returns) / Decimal(len(returns))
        variance = sum((value - mean) ** 2 for value in returns) / Decimal(len(returns))
        volatility20 = variance.sqrt() * Decimal(252).sqrt() * 100
    return TechnicalSnapshot(
        sma20=sma20,
        sma50=sma50,
        sma200=sma200,
        rsi14=rsi14,
        macd=macd_series[-1] if macd_series else None,
        signal=signal_series[-1] if signal_series else None,
        return_1d=return_1d,
        volatility20=volatility20,
    )


class MarketService:
    def __init__(self, provider: MarketDataProvider) -> None:
        self.provider = provider

    def universe(self) -> dict[str, object]:
        rows = []
        for instrument in self.provider.list_instruments():
            bars = self.provider.history(instrument.ticker)
            latest, previous = bars[-1], bars[-2]
            change_pct = (latest.close / previous.close - Decimal(1)) * Decimal(100)
            rows.append(
                {
                    "ticker": instrument.ticker,
                    "exchange": instrument.exchange,
                    "company_name": instrument.company_name,
                    "sector": instrument.sector,
                    "price": latest.close,
                    "change_pct": change_pct.quantize(Decimal("0.01")),
                    "volume": latest.volume,
                }
            )
        return {
            "provider": self.provider.provider_name,
            "universe_version": "popular-50-v1",
            "items": rows,
        }

    def detail(self, ticker: str, as_of: datetime | None = None) -> dict[str, object]:
        ticker = ticker.upper()
        instrument = next(
            (item for item in self.provider.list_instruments() if item.ticker == ticker), None
        )
        if instrument is None:
            raise KeyError(ticker)
        bars = self.provider.history(ticker, end=as_of)
        latest, previous = bars[-1], bars[-2]
        persisted_technicals = getattr(self.provider, "technicals", None) if as_of is None else None
        tech = (
            persisted_technicals(ticker)
            if persisted_technicals is not None
            else calculate_technicals(bars)
        )
        fundamentals = self.provider.fundamentals(ticker)
        if as_of is not None and fundamentals.as_of > as_of:
            # Never attach a newer fundamentals snapshot to an older query.
            fundamentals = None
        return {
            "provider": self.provider.provider_name,
            "instrument": instrument,
            "latest": latest,
            "change": latest.close - previous.close,
            "change_pct": ((latest.close / previous.close - 1) * 100).quantize(Decimal("0.01")),
            "technicals": tech,
            "fundamentals": fundamentals,
        }

    def history(
        self, ticker: str, start: datetime | None, end: datetime | None
    ) -> dict[str, object]:
        bars = self.provider.history(ticker, start, end)
        if not bars:
            raise KeyError(ticker.upper())
        return {
            "provider": self.provider.provider_name,
            "ticker": ticker.upper(),
            "freshness": bars[-1].available_at,
            "bars": bars,
        }
