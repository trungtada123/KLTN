"""Pure SSI response normalizers.

The HTTP client deliberately returns provider payloads. This module is the
single boundary that converts known v3 wire shapes into provider-neutral
market domain objects; unknown or malformed rows are rejected instead of
being silently persisted as partial market data.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from app.contexts.market.domain.models import Instrument, PriceBar, QuoteEvent


class SsiPayloadError(ValueError):
    """Raised when an SSI response cannot be normalized safely."""


def _body(payload: object) -> object:
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        raise SsiPayloadError("SSI response must be an object or array")
    return payload.get("data", payload)


def _rows(payload: object, *keys: str, strict: bool = False) -> list[dict[str, Any]]:
    value = _body(payload)
    if isinstance(value, dict):
        for key in keys:
            if isinstance(value.get(key), list):
                value = value[key]
                break
    if not isinstance(value, list):
        raise SsiPayloadError("SSI response did not contain a row list")
    if strict and any(not isinstance(row, dict) for row in value):
        raise SsiPayloadError("SSI history contains a malformed row")
    return [row for row in value if isinstance(row, dict)]


def _pick(row: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if row.get(key) is not None:
            return row[key]
    return default


def _decimal(value: Any, field: str, *, required: bool = True) -> Decimal | None:
    if value is None or value == "":
        if required:
            raise SsiPayloadError(f"SSI row is missing {field}")
        return None
    try:
        result = Decimal(str(value).replace(",", ""))
    except (InvalidOperation, ValueError) as exc:
        raise SsiPayloadError(f"SSI {field} is not numeric") from exc
    if not result.is_finite():
        raise SsiPayloadError(f"SSI {field} is not finite")
    return result


def _integer(value: Any, field: str) -> int:
    number = _decimal(value, field)
    assert number is not None
    if number < 0 or number != number.to_integral_value():
        raise SsiPayloadError(f"SSI {field} must be a non-negative integer")
    return int(number)


def _timestamp(value: Any, field: str) -> datetime:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000 if value > 10_000_000_000 else value, tz=UTC)
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            for pattern in ("%Y/%m/%d", "%Y-%m-%d"):
                try:
                    parsed = datetime.strptime(text, pattern)
                    break
                except ValueError:
                    continue
            else:
                raise SsiPayloadError(f"SSI {field} is not a timestamp") from exc
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    raise SsiPayloadError(f"SSI row is missing {field}")


def normalize_securities_summary(payload: object) -> list[Instrument]:
    """Normalize securitiesByBoard/securitiesSummary rows to instruments."""
    result: list[Instrument] = []
    for row in _rows(payload, "items", "Items", "securities", "Securities"):
        ticker = str(_pick(row, "symbol", "Symbol", "ticker", "Ticker", default="")).strip().upper()
        exchange = (
            str(_pick(row, "exchange", "Exchange", "board", "Board", default="")).strip().upper()
        )
        name = str(
            _pick(
                row,
                "securityName",
                "SecurityName",
                "companyName",
                "CompanyName",
                "symbolName",
                "SymbolName",
                "securityNameEn",
                "SecurityNameEn",
                "symbolNameVi",
                "SymbolNameVi",
                default=ticker,
            )
        ).strip()
        sector = str(
            _pick(
                row,
                "sector",
                "Sector",
                "industry",
                "Industry",
                "industryName",
                "IndustryName",
                default="Unknown",
            )
        ).strip() or "Unknown"
        if not ticker or not exchange:
            continue
        result.append(
            Instrument(
                ticker=ticker, exchange=exchange, company_name=name or ticker, sector=sector
            )
        )
    if not result:
        raise SsiPayloadError("SSI securities response contained no valid instruments")
    return result


def normalize_master_data(payload: object) -> list[dict[str, str]]:
    """Normalize daily ceiling/floor/reference prices from SSI masterdata."""
    rows = _rows(payload, "data", "items", "Items")
    result: list[dict[str, str]] = []
    for row in rows:
        symbol = str(_pick(row, "symbol", "Symbol", default="")).strip().upper()
        trading_date = str(_pick(row, "tradingDate", "TradingDate", default="")).strip()
        if not symbol or not trading_date:
            continue
        item = {"symbol": symbol, "trading_date": trading_date}
        for output, aliases in {
            "ceiling": ("ceiling", "Ceiling"),
            "floor": ("floor", "Floor"),
            "ref_price": ("refPrice", "RefPrice"),
            "exchange": ("exchange", "Exchange"),
        }.items():
            value = _pick(row, *aliases)
            if value is not None:
                item[output] = str(value)
        result.append(item)
    if not result:
        raise SsiPayloadError("SSI masterdata response contained no valid rows")
    return result


def normalize_daily_summary(
    payload: object,
    *,
    ticker: str,
    observed_at: datetime | None = None,
    start: date | datetime | None = None,
    end: date | datetime | None = None,
) -> list[dict[str, Any]]:
    """Validate matching daily rows and retain their Vietnam trading dates.

    Date-only values describe a market session, not a trade timestamp. Optional
    bounds are inclusive trading dates; an actual provider timestamp must also
    have occurred by ``observed_at``. Partial summaries remain useful for fields
    such as volume, but any supplied close must be finite and positive.
    """
    body = payload if isinstance(payload, dict) else None
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise SsiPayloadError("SSI summary response did not contain data rows")
    vn = ZoneInfo("Asia/Ho_Chi_Minh")
    observed = observed_at or datetime.now(UTC)
    observed = observed.replace(tzinfo=UTC) if observed.tzinfo is None else observed
    observed_day = observed.astimezone(vn).date()

    def bound_day(value: date | datetime | None) -> date | None:
        if isinstance(value, datetime):
            aware = value.replace(tzinfo=vn) if value.tzinfo is None else value
            return aware.astimezone(vn).date()
        return value

    start_day, end_day = bound_day(start), bound_day(end)
    if start_day is not None and end_day is not None and end_day < start_day:
        raise SsiPayloadError("SSI summary end must not precede start")
    requested_symbol = ticker.strip().upper()
    result: dict[date, dict[str, Any]] = {}
    for row in body["data"]:
        if not isinstance(row, dict):
            continue
        symbol = str(_pick(row, "symbol", "Symbol", default="")).strip().upper()
        if not requested_symbol or symbol != requested_symbol:
            continue
        raw_date = _pick(row, "tradingDate", "TradingDate")
        if not isinstance(raw_date, str) or not raw_date.strip():
            raise SsiPayloadError("SSI summary row is missing tradingDate")
        text = raw_date.strip()
        day: date | None = None
        for pattern in ("%Y/%m/%d", "%Y-%m-%d", "%d/%m/%Y"):
            try:
                day = datetime.strptime(text, pattern).date()
                break
            except ValueError:
                continue
        if day is None:
            try:
                timestamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError as exc:
                raise SsiPayloadError("SSI summary tradingDate is invalid") from exc
            timestamp = timestamp.replace(tzinfo=vn) if timestamp.tzinfo is None else timestamp
            if timestamp > observed:
                continue
            day = timestamp.astimezone(vn).date()
        if day > observed_day or (start_day is not None and day < start_day):
            continue
        if end_day is not None and day > end_day:
            continue
        item: dict[str, Any] = {"symbol": symbol, "trading_date": day.isoformat()}
        aliases = {
            "price_change": ("priceChange", "PriceChange"),
            "price_change_percentage": ("priceChangePercentage", "PriceChangePercentage"),
            "open": ("open", "Open"),
            "high": ("high", "High"),
            "low": ("low", "Low"),
            "close": ("close", "Close"),
            "volume": (
                "volume",
                "Volume",
                "totalVolume",
                "TotalVolume",
                "lastVolume",
                "LastVolume",
                # SSI v3 securitiesSummary names matched volume ``totalMatch``
                # (and its PascalCase variant), not ``volume``.  Keep all
                # aliases provider-side so the UI receives one stable field.
                "totalMatch",
                "TotalMatch",
            ),
        }
        for name, keys in aliases.items():
            value = _pick(row, *keys)
            if value is not None:
                item[name] = str(value)
        if "close" in item:
            close = _decimal(item["close"], "close")
            if close is None or close <= 0:
                raise SsiPayloadError("SSI summary close must be positive")
        previous = result.get(day)
        if previous is not None:
            for name in aliases:
                if name not in previous or name not in item or previous[name] == item[name]:
                    continue
                # Equivalent numeric formatting does not create a conflict.
                if _decimal(previous[name], name) != _decimal(item[name], name):
                    raise SsiPayloadError(
                        "SSI summary contains conflicting rows for a trading date"
                    )
            previous.update(item)
        else:
            result[day] = item
    if not result:
        raise SsiPayloadError("SSI summary response contained no valid rows")
    return [result[day] for day in sorted(result)]


def normalize_ohlc(
    payload: object, *, ticker: str, available_at: datetime | None = None
) -> list[PriceBar]:
    """Normalize daily/intraday OHLC rows from the v3 ohlc endpoint."""
    rows = _rows(payload, "ohlc", "OHLC", "items", "Items", "bars", "Bars", strict=True)
    result: list[PriceBar] = []
    for row in rows:
        timestamp = _timestamp(
            _pick(
                row,
                "timestamp",
                "Timestamp",
                "time",
                "Time",
                "date",
                "Date",
                "tradingDate",
                "TradingDate",
            ),
            "timestamp",
        )
        values = {
            key: _decimal(_pick(row, *aliases), key)
            for key, aliases in {
                "open": ("open", "Open", "openPrice", "OpenPrice"),
                "high": ("high", "High", "highPrice", "HighPrice"),
                "low": ("low", "Low", "lowPrice", "LowPrice"),
                "close": ("close", "Close", "closePrice", "ClosePrice"),
            }.items()
        }
        if any(value is None for value in values.values()):
            raise SsiPayloadError("SSI OHLC row has an incomplete price set")
        traded_value = _decimal(
            _pick(row, "value", "Value", "totalValue", "TotalValue"),
            "value",
            required=False,
        )
        if traded_value is not None and traded_value < 0:
            raise SsiPayloadError("SSI value must be non-negative")
        result.append(
            PriceBar(
                ticker=ticker.upper(),
                timestamp=timestamp,
                open=values["open"],
                high=values["high"],
                low=values["low"],
                close=values["close"],
                volume=_integer(
                    _pick(
                        row,
                        "volume",
                        "Volume",
                        "totalVolume",
                        "TotalVolume",
                        "totalMatch",
                        "TotalMatch",
                    ),
                    "volume",
                ),
                available_at=available_at or timestamp,
                value=traded_value,
            )
        )
    if not result:
        raise SsiPayloadError("SSI OHLC response contained no rows")
    return result


def normalize_quote(
    payload: object, *, available_at: datetime | None = None, channel: str = "realtime"
) -> list[QuoteEvent]:
    """Normalize one or more securities summary/stream quote rows."""
    result: list[QuoteEvent] = []
    for row in _rows(payload, "items", "Items", "quotes", "Quotes", "securities", "Securities"):
        ticker = str(_pick(row, "symbol", "Symbol", "ticker", "Ticker", default="")).strip().upper()
        if not ticker:
            continue
        price = _decimal(
            _pick(row, "matchPrice", "MatchPrice", "lastPrice", "LastPrice", "price", "Price"),
            "price",
        )
        event_time = _timestamp(
            _pick(row, "eventTime", "EventTime", "timestamp", "Timestamp", "time", "Time"),
            "eventTime",
        )
        result.append(
            QuoteEvent(
                ticker=ticker,
                event_time=event_time,
                price=price,
                volume=_integer(
                    _pick(row, "matchQuantity", "MatchQuantity", "volume", "Volume", default=0),
                    "volume",
                ),
                available_at=available_at or event_time,
                channel=channel,
            )
        )
    if not result:
        raise SsiPayloadError("SSI quote response contained no valid rows")
    return result
