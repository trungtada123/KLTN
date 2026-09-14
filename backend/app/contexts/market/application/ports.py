from __future__ import annotations

from datetime import datetime
from typing import Protocol

from app.contexts.market.domain.models import FundamentalSnapshot, Instrument, PriceBar, QuoteEvent


class MarketDataProvider(Protocol):
    provider_name: str

    def list_instruments(self) -> list[Instrument]: ...

    def history(
        self, ticker: str, start: datetime | None = None, end: datetime | None = None
    ) -> list[PriceBar]: ...

    def fundamentals(self, ticker: str) -> FundamentalSnapshot: ...

    def latest(self, ticker: str) -> QuoteEvent: ...
