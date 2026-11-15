"""SSI FastConnect Data v2 HTTP adapter.

The v2 product uses the ``fc-data.ssi.com.vn`` host and ConsumerID credentials.
It is kept separate from the repository's v3 adapter so protocol selection is
explicit and the wire contract is not guessed from similarly named endpoints.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

import httpx


DEFAULT_BASE_URL = "https://fc-data.ssi.com.vn"
_VN = ZoneInfo("Asia/Ho_Chi_Minh")
_MAX_PAGE_INDEX = 10
_MAX_PAGE_SIZE = 1000


class SsiV2Error(RuntimeError):
    """Base error for SSI v2 requests, with no provider payload attached."""


class SsiV2HttpError(SsiV2Error):
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"SSI FCData v2 returned HTTP {status_code}")


class SsiV2ContractError(SsiV2Error):
    """SSI returned a successful HTTP response with an unusable contract."""


class SsiV2UnsupportedError(SsiV2Error):
    """The requested v3 capability has no verified v2 endpoint equivalent."""


def _date_text(value: datetime | date) -> str:
    return value.strftime("%d/%m/%Y")


def _get(row: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        value = row.get(key)
        if value is not None and value != "":
            return value
    return default


def _data_rows(payload: object) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise SsiV2ContractError("SSI FCData v2 response did not contain data rows")
    return [row for row in payload["data"] if isinstance(row, dict)]


def _iso_trading_date(value: object) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str) or not value.strip():
        raise SsiV2ContractError("SSI FCData v2 row is missing TradingDate")
    text = value.strip()
    for pattern in ("%d/%m/%Y", "%Y/%m/%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:10], pattern).date().isoformat()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError as exc:
        raise SsiV2ContractError("SSI FCData v2 row has an invalid TradingDate") from exc


def _vn_timestamp(trading_date: object, value: object = None) -> str:
    day = date.fromisoformat(_iso_trading_date(trading_date))
    if isinstance(value, datetime):
        timestamp = value if value.tzinfo else value.replace(tzinfo=_VN)
        return timestamp.isoformat()
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            timestamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed_time = time.fromisoformat(text)
            except ValueError as exc:
                raise SsiV2ContractError("SSI FCData v2 row has an invalid Time") from exc
            timestamp = datetime.combine(day, parsed_time, tzinfo=_VN)
        else:
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=_VN)
        return timestamp.isoformat()
    return datetime.combine(day, time.min, tzinfo=_VN).isoformat()


def _summary_row(row: dict[str, Any], fallback_symbol: str | None = None) -> dict[str, Any]:
    actual_symbol = (
        str(_get(row, "Symbol", "symbol", default=fallback_symbol or "")).strip().upper()
    )
    if fallback_symbol and actual_symbol and actual_symbol != fallback_symbol.upper():
        raise SsiV2ContractError("SSI FCData v2 returned a different symbol than requested")
    trading_date = _iso_trading_date(_get(row, "TradingDate", "tradingDate"))
    item: dict[str, Any] = {
        "symbol": actual_symbol,
        "tradingDate": trading_date,
    }
    field_map = {
        "priceChange": ("PriceChange", "priceChange"),
        "priceChangePercentage": (
            "PerPriceChange",
            "priceChangePercentage",
            "PriceChangePercentage",
        ),
        "open": ("OpenPrice", "open", "Open"),
        "high": ("HighestPrice", "high", "High"),
        "low": ("LowestPrice", "low", "Low"),
        "close": ("ClosePrice", "close", "Close"),
        "volume": ("TotalMatchVol", "Volume", "volume", "TotalTradedVol"),
    }
    for target, source_names in field_map.items():
        value = _get(row, *source_names)
        if value is not None:
            item[target] = str(value)
    return item


def _ohlc_row(row: dict[str, Any], fallback_symbol: str | None = None) -> dict[str, Any]:
    actual_symbol = (
        str(_get(row, "Symbol", "symbol", default=fallback_symbol or "")).strip().upper()
    )
    if fallback_symbol and actual_symbol and actual_symbol != fallback_symbol.upper():
        raise SsiV2ContractError("SSI FCData v2 returned a different symbol than requested")
    trading_date = _get(row, "TradingDate", "tradingDate")
    timestamp = _vn_timestamp(trading_date, _get(row, "Time", "time", "Timestamp"))
    return {
        "symbol": actual_symbol,
        "market": str(_get(row, "Market", "market", default="")).upper(),
        "tradingDate": _iso_trading_date(trading_date),
        "timestamp": timestamp,
        "open": _get(row, "Open", "open", "OpenPrice"),
        "high": _get(row, "High", "high", "HighestPrice"),
        "low": _get(row, "Low", "low", "LowestPrice"),
        "close": _get(row, "Close", "close", "ClosePrice"),
        "volume": _get(row, "Volume", "volume", "TotalMatchVol", default=0),
        "value": _get(row, "Value", "value", "TotalMatchVal"),
    }


class SsiV2FcDataClient:
    """Verified FCData v2 REST calls with compatibility-shaped responses."""

    def __init__(
        self,
        token: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 12.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not token:
            raise ValueError("SSI FCData v2 access token is required")
        self.token = token
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.transport = transport

    @classmethod
    async def issue_token(
        cls,
        consumer_id: str,
        consumer_secret: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 12.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        """Issue a v2 access token using the documented ConsumerID pair."""
        if not consumer_id or not consumer_secret:
            raise ValueError("SSI FCData v2 ConsumerID credentials are required")
        async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
            response = await client.post(
                f"{base_url.rstrip('/')}/api/v2/Market/AccessToken",
                json={"consumerID": consumer_id, "consumerSecret": consumer_secret},
            )
        if response.status_code < 200 or response.status_code >= 300:
            raise SsiV2HttpError(response.status_code)
        try:
            payload = response.json()
        except ValueError as exc:
            raise SsiV2ContractError("SSI FCData v2 token response was not JSON") from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get("accessToken"), str):
            raise SsiV2ContractError("SSI FCData v2 token response has no access token")
        return payload

    async def _get(self, path: str, params: dict[str, object]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
            response = await client.get(
                f"{self.base_url}/api/v2/Market/{path}",
                params=params,
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Accept-Language": "vi",
                },
            )
        if response.status_code < 200 or response.status_code >= 300:
            raise SsiV2HttpError(response.status_code)
        try:
            payload = response.json()
        except ValueError as exc:
            raise SsiV2ContractError("SSI FCData v2 response was not JSON") from exc
        if not isinstance(payload, dict):
            raise SsiV2ContractError("SSI FCData v2 response must be an object")
        if not isinstance(payload.get("data"), list):
            raise SsiV2ContractError("SSI FCData v2 response did not contain data rows")
        return payload

    async def securities_by_board(self, board: str) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        total_record: int | None = None
        for page_index in range(1, _MAX_PAGE_INDEX + 1):
            payload = await self._get(
                "Securities",
                {"market": board.upper(), "pageIndex": page_index, "pageSize": _MAX_PAGE_SIZE},
            )
            page = _data_rows(payload)
            if total_record is None:
                try:
                    total_record = int(payload.get("totalRecord"))
                except (TypeError, ValueError):
                    total_record = None
            rows.extend(
                {
                    "symbol": str(_get(row, "Symbol", "symbol", default="")).upper(),
                    "exchange": str(_get(row, "Market", "market", default=board)).upper(),
                    "securityName": str(
                        _get(row, "StockName", "SymbolName", "securityName", default="")
                    ),
                    "securityNameEn": str(_get(row, "StockEnName", "SymbolEngName", default="")),
                }
                for row in page
            )
            if total_record is not None and len(rows) >= total_record:
                break
            if len(page) < _MAX_PAGE_SIZE:
                break
            if page_index == _MAX_PAGE_INDEX:
                raise SsiV2ContractError(
                    "SSI FCData v2 security master exceeds its documented pagination limit"
                )
        if total_record is not None and len(rows) < total_record:
            raise SsiV2ContractError("SSI FCData v2 security master pagination was incomplete")
        return {
            "data": rows,
            "totalRecord": total_record if total_record is not None else len(rows),
        }

    async def securities_details(
        self,
        *,
        board: str | None = None,
        symbol: str | None = None,
        page_index: int = 1,
        page_size: int = _MAX_PAGE_SIZE,
    ) -> dict[str, Any]:
        params: dict[str, object] = {"pageIndex": page_index, "pageSize": page_size}
        if board:
            params["market"] = board.upper()
        if symbol:
            params["symbol"] = symbol.upper()
        return await self._get("SecuritiesDetails", params)

    async def master_data(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        page_index: int | None = None,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        raise SsiV2UnsupportedError(
            "SSI FCData v2 has no verified masterdata-equivalent contract; use Securities"
        )

    async def securities_summary(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        *,
        page_index: int | None = None,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        if end < start:
            raise ValueError("end must not be before start")
        effective_page = page_index or 1
        effective_size = page_size or _MAX_PAGE_SIZE
        if effective_page < 1 or effective_page > _MAX_PAGE_INDEX:
            raise ValueError("page_index must be between 1 and 10")
        if effective_size not in {10, 20, 50, 100, 1000}:
            raise ValueError("page_size is not supported by SSI FCData v2")
        params: dict[str, object] = {
            "symbol": symbol.upper(),
            "fromDate": _date_text(start),
            "toDate": _date_text(end),
            "pageIndex": effective_page,
            "pageSize": effective_size,
        }
        payload = await self._get("DailyStockPrice", params)
        rows = [_summary_row(row, symbol) for row in _data_rows(payload)]
        start_day = start.date()
        end_day = end.date()
        if any(not start_day <= date.fromisoformat(row["tradingDate"]) <= end_day for row in rows):
            raise SsiV2ContractError("SSI FCData v2 returned rows outside the requested date range")
        return {
            **payload,
            "data": rows,
        }

    async def ohlc(
        self,
        ticker: str,
        start: datetime,
        end: datetime,
        timeframe: str = "1d",
    ) -> dict[str, Any]:
        if timeframe.lower() not in {"1d", "1day", "daily"}:
            raise SsiV2UnsupportedError("SSI FCData v2 DailyOhlc only supports daily bars")
        if end < start:
            raise ValueError("end must not be before start")
        rows: list[dict[str, Any]] = []
        total_record: int | None = None
        for page_index in range(1, _MAX_PAGE_INDEX + 1):
            payload = await self._get(
                "DailyOhlc",
                {
                    "symbol": ticker.upper(),
                    "fromDate": _date_text(start),
                    "toDate": _date_text(end),
                    "pageIndex": page_index,
                    "pageSize": _MAX_PAGE_SIZE,
                    "ascending": "true",
                },
            )
            page = _data_rows(payload)
            if total_record is None:
                try:
                    total_record = int(payload.get("totalRecord"))
                except (TypeError, ValueError):
                    total_record = None
            rows.extend(_ohlc_row(row, ticker) for row in page)
            if total_record is not None and len(rows) >= total_record:
                break
            if len(page) < _MAX_PAGE_SIZE:
                break
            if page_index == _MAX_PAGE_INDEX:
                raise SsiV2ContractError(
                    "SSI FCData v2 daily history exceeds its documented pagination limit"
                )
        unique = {row["timestamp"]: row for row in rows}
        if total_record is not None and len(unique) < total_record:
            raise SsiV2ContractError("SSI FCData v2 daily history pagination was incomplete")
        start_day = start.date()
        end_day = end.date()
        if any(
            not start_day <= date.fromisoformat(row["tradingDate"]) <= end_day
            for row in unique.values()
        ):
            raise SsiV2ContractError("SSI FCData v2 returned rows outside the requested date range")
        return {"data": sorted(unique.values(), key=lambda row: row["timestamp"])}

    async def intraday_ohlc(
        self,
        ticker: str,
        start: datetime,
        end: datetime,
        *,
        resolution: int = 1,
        page_index: int = 1,
        page_size: int = _MAX_PAGE_SIZE,
        ascending: bool = True,
    ) -> dict[str, Any]:
        if end < start:
            raise ValueError("end must not be before start")
        if page_index < 1 or page_index > _MAX_PAGE_INDEX:
            raise ValueError("page_index must be between 1 and 10")
        if page_size not in {10, 20, 50, 100, 1000}:
            raise ValueError("page_size is not supported by SSI FCData v2")
        payload = await self._get(
            "IntradayOhlc",
            {
                "symbol": ticker.upper(),
                "fromDate": _date_text(start),
                "toDate": _date_text(end),
                "pageIndex": page_index,
                "pageSize": page_size,
                "ascending": str(bool(ascending)).lower(),
                "resolution": resolution,
            },
        )
        return {**payload, "data": [_ohlc_row(row, ticker) for row in _data_rows(payload)]}

    async def index_list(
        self, *, board: str | None = None, exchange: str | None = None
    ) -> dict[str, Any]:
        requested = (exchange or board or "HOSE").upper()
        return await self._get(
            "IndexList", {"exchange": requested, "pageIndex": 1, "pageSize": _MAX_PAGE_SIZE}
        )

    async def index_summary(
        self,
        *,
        index: str | None = None,
        board: str | None = None,
        trading_date: datetime | None = None,
    ) -> dict[str, Any]:
        if not index:
            raise SsiV2UnsupportedError(
                "SSI FCData v2 DailyIndex requires a specific index ID; board-wide summary is unsupported"
            )
        day = trading_date or datetime.now(_VN)
        return await self._get(
            "DailyIndex",
            {
                "indexId": index.upper(),
                "fromDate": _date_text(day),
                "toDate": _date_text(day),
                "pageIndex": 1,
                "pageSize": 100,
                "ascending": "true",
            },
        )
