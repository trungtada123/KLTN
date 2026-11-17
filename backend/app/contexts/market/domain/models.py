from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

SSI_TRADE_CHANNELS = {
    "ssi-fcdata-v2": "signalr_x_trade",
    "ssi-fcdata-v3": "ssi_v3_trade",
}


@dataclass(frozen=True, slots=True)
class Instrument:
    ticker: str
    exchange: str
    company_name: str
    sector: str
    currency: str = "VND"


@dataclass(frozen=True, slots=True)
class PriceBar:
    ticker: str
    timestamp: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    available_at: datetime
    value: Decimal | None = None

    def __post_init__(self) -> None:
        if any(
            not isinstance(v, Decimal) or not v.is_finite()
            for v in (self.open, self.high, self.low, self.close)
        ):
            raise ValueError("OHLC prices must be finite Decimals")
        if min(self.open, self.high, self.low, self.close) <= 0:
            raise ValueError("OHLC prices must be positive")
        if self.low > min(self.open, self.close) or self.high < max(self.open, self.close):
            raise ValueError("invalid OHLC range")
        if isinstance(self.volume, bool) or not isinstance(self.volume, int) or self.volume < 0:
            raise ValueError("volume must be a finite non-negative integer")
        if self.value is not None and (
            not isinstance(self.value, Decimal) or not self.value.is_finite() or self.value < 0
        ):
            raise ValueError("traded value must be a finite, non-negative Decimal or None")


@dataclass(frozen=True, slots=True)
class QuoteEvent:
    ticker: str
    event_time: datetime
    price: Decimal
    volume: int
    available_at: datetime
    channel: str = "realtime"

    def __post_init__(self) -> None:
        if not isinstance(self.price, Decimal) or not self.price.is_finite():
            raise ValueError("quote price must be a finite Decimal")
        if (
            self.price <= 0
            or isinstance(self.volume, bool)
            or not isinstance(self.volume, int)
            or self.volume < 0
        ):
            raise ValueError("quote price must be positive and volume non-negative")


@dataclass(frozen=True, slots=True)
class TechnicalSnapshot:
    sma20: Decimal | None
    sma50: Decimal | None
    sma200: Decimal | None
    rsi14: Decimal | None
    macd: Decimal | None
    signal: Decimal | None
    return_1d: Decimal | None
    volatility20: Decimal | None


@dataclass(frozen=True, slots=True)
class FundamentalSnapshot:
    ticker: str
    as_of: datetime
    market_cap: Decimal
    pe: Decimal
    pb: Decimal
    eps: Decimal
    roe: Decimal
    dividend_yield: Decimal
