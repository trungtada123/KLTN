from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from app.contexts.market.application.ports import MarketDataProvider
from app.contexts.market.application.technical_series import technical_series
from app.contexts.market.domain.models import PriceBar, TechnicalSnapshot


def calculate_technicals(bars: list[PriceBar]) -> TechnicalSnapshot:
    series = technical_series(bars)
    return series[-1] if series else TechnicalSnapshot(None, None, None, None, None, None, None, None)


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
