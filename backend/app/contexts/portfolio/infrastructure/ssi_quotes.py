"""Account-independent SSI quote evidence used by live views and imports.

Provider observation time is not a trade time. Daily summaries only establish
a trading date; they never acquire an invented intraday timestamp here.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from app.contexts.market.infrastructure.ssi_client import SsiFcDataClient
from app.contexts.market.infrastructure.ssi_v3_stream import SsiV3MarketEvent, SsiV3MarketStream

_VN = timezone(timedelta(hours=7))


@dataclass(frozen=True, slots=True)
class SsiPortfolioQuote:
    ticker: str
    price: Decimal
    source: str
    trading_date: date
    observed_at: datetime
    as_of: datetime | None = None

    def metadata(self) -> dict[str, Any]:
        return {
            "price_source": self.source,
            "price_as_of": self.as_of,
            "price_trading_date": self.trading_date.isoformat(),
            "price_observed_at": self.observed_at,
        }


def _price(value: Any) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("SSI price is invalid") from exc
    if not parsed.is_finite() or parsed <= 0:
        raise ValueError("SSI price must be finite and positive")
    return parsed


def _trade_time(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("SSI trade timestamp is missing")
    raw = value.strip()
    if ":" not in raw:
        raise ValueError("SSI trade timestamp has no time of day")
    try:
        result = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            result = datetime.strptime(raw, "%Y/%m/%d %H:%M:%S")
        except ValueError as exc:
            raise ValueError("SSI trade timestamp is invalid") from exc
    if result.tzinfo is None:
        result = result.replace(tzinfo=_VN)
    return result.astimezone(UTC)


def quote_from_trade(event: SsiV3MarketEvent, tickers: set[str]) -> SsiPortfolioQuote:
    ticker = str(event.content.get("s") or "").strip().upper()
    if (
        event.channel.upper() != "DATA"
        or ticker not in tickers
        or event.topic.lower() != f"trade.{ticker.lower()}"
    ):
        raise ValueError("SSI trade topic and symbol do not match")
    if event.received_at.tzinfo is None:
        raise ValueError("SSI quote observation timestamp has no timezone")
    observed = event.received_at.astimezone(UTC)
    timestamp = _trade_time(event.content.get("t"))
    if timestamp > observed + timedelta(seconds=5):
        raise ValueError("SSI trade timestamp is in the future")
    if timestamp < observed - timedelta(days=10):
        raise ValueError("SSI trade timestamp is too old for a live valuation")
    return SsiPortfolioQuote(
        ticker,
        _price(event.content.get("p")),
        "ssi-v3-trade",
        timestamp.astimezone(_VN).date(),
        observed,
        timestamp,
    )


def _trading_date(value: Any) -> date:
    if not isinstance(value, str):
        raise ValueError("SSI trading date is missing")
    raw = value.strip()
    for pattern in ("%Y/%m/%d", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, pattern).date()
        except ValueError:
            pass
    raise ValueError("SSI trading date is invalid")


def quote_from_summary(
    payload: Any,
    ticker: str,
    *,
    observed_at: datetime,
    start_date: date,
) -> SsiPortfolioQuote | None:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("SSI daily summary has an invalid shape")
    observed = observed_at.astimezone(UTC)
    end_date = observed.astimezone(_VN).date()
    candidates: dict[date, Decimal] = {}
    conflicts: set[date] = set()
    for row in payload["data"]:
        if not isinstance(row, dict):
            continue
        # The request ticker alone cannot prove that a returned row is for it.
        symbol = str(row.get("symbol", row.get("Symbol", ""))).strip().upper()
        if symbol != ticker:
            continue
        try:
            day = _trading_date(row.get("tradingDate", row.get("TradingDate")))
            price = _price(row.get("close", row.get("Close")))
        except ValueError:
            continue
        if not start_date <= day <= end_date:
            continue
        if day in candidates and candidates[day] != price:
            conflicts.add(day)
        candidates[day] = price
    if not candidates:
        return None
    day = max(candidates)
    # Do not conceal an ambiguous latest day by picking one price or an older day.
    if day in conflicts:
        raise ValueError("SSI daily summary contains conflicting prices")
    return SsiPortfolioQuote(ticker, candidates[day], "ssi-securities-summary", day, observed)


async def collect_ssi_quotes(
    token: str,
    tickers: set[str],
    *,
    stream_url: str,
    stream_seconds: float = 3.0,
    market_token: str | None = None,
) -> dict[str, SsiPortfolioQuote]:
    if not tickers:
        return {}
    quotes: dict[str, SsiPortfolioQuote] = {}
    stream = SsiV3MarketStream(
        lambda: token, stream_url=stream_url, max_reconnects=0, ack_timeout=min(stream_seconds, 2.0)
    )

    async def receive(event: SsiV3MarketEvent) -> None:
        try:
            quote = quote_from_trade(event, tickers)
        except ValueError:
            return
        previous = quotes.get(quote.ticker)
        if previous is None or quote.as_of > previous.as_of:
            quotes[quote.ticker] = quote
        if quotes.keys() >= tickers:
            await stream.stop()

    try:
        await asyncio.wait_for(stream.run(sorted(tickers), receive), timeout=stream_seconds)
    except asyncio.CancelledError:
        raise
    except Exception:
        # Provider failure is represented by missing evidence, never a fake quote.
        pass
    finally:
        await stream.stop()

    # Prefer FCData authentication for REST. SSI has accepted the authorized
    # Trading fallback for this deployment; rejection leaves prices unknown.
    client = SsiFcDataClient(market_token or token)
    end = datetime.now(UTC)
    start = end - timedelta(days=10)

    async def summary(ticker: str) -> SsiPortfolioQuote | None:
        try:
            payload = await client.securities_summary(
                ticker, start, end, page_index=1, page_size=50
            )
            return quote_from_summary(
                payload,
                ticker,
                observed_at=datetime.now(UTC),
                start_date=start.astimezone(_VN).date(),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            return None

    results = await asyncio.gather(*(summary(ticker) for ticker in sorted(tickers - quotes.keys())))
    quotes.update({quote.ticker: quote for quote in results if quote is not None})
    return quotes
