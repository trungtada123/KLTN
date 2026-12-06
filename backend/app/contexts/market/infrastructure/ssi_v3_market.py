"""Strict SSI v3 market-data adapter for the ingestion worker.

This boundary follows the current SSI v3 SDK's `/api/v3/data/ohlc` contract,
including one-based `pageIndex`/`pageSize` pagination. Daily bars are kept in
Vietnam local market time and provider rows are checked against the requested
symbol before they can enter the shared normalizer.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from app.contexts.market.infrastructure.ssi_client import SsiEndpointMap, SsiFcDataClient

_VN = ZoneInfo("Asia/Ho_Chi_Minh")
_PAGE_SIZE = 1000
_MAX_PAGES = 20


class SsiV3MarketContractError(ValueError):
    """SSI returned market data that cannot be safely treated as complete."""


def _date_param(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=_VN)
    else:
        value = value.astimezone(_VN)
    return value.strftime("%Y/%m/%d %H:%M:%S")


def _market_timestamp(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SsiV3MarketContractError("SSI v3 OHLC row is missing tradingDate.")
    raw = value.strip()
    parsed: datetime | None = None
    for candidate in (raw, raw.replace("Z", "+00:00")):
        try:
            parsed = datetime.fromisoformat(candidate)
            break
        except ValueError:
            pass
    if parsed is None:
        for pattern in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d", "%Y-%m-%d", "%d/%m/%Y"):
            try:
                parsed = datetime.strptime(raw, pattern)
                break
            except ValueError:
                continue
    if parsed is None:
        raise SsiV3MarketContractError("SSI v3 OHLC row has an invalid tradingDate.")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_VN)
    else:
        parsed = parsed.astimezone(_VN)
    return parsed.isoformat()


def _page_count(payload: dict[str, Any]) -> int | None:
    value = payload.get("pagesCount")
    if value is None:
        return None
    if isinstance(value, bool):
        raise SsiV3MarketContractError("SSI v3 OHLC returned invalid pagesCount metadata.")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise SsiV3MarketContractError("SSI v3 OHLC returned invalid pagesCount metadata.") from exc
    if result < 0:
        raise SsiV3MarketContractError("SSI v3 OHLC returned invalid pagesCount metadata.")
    return result


class SsiV3MarketDataAdapter:
    """Narrow pagination and row-shape adapter around the existing v3 client."""

    def __init__(
        self,
        token: str,
        *,
        base_url: str = "https://api.ssi.com.vn",
        client: Any | None = None,
        page_size: int = _PAGE_SIZE,
        max_pages: int = _MAX_PAGES,
    ) -> None:
        if not token:
            raise ValueError("SSI v3 market-data access token is required")
        if page_size < 1 or max_pages < 1:
            raise ValueError("SSI v3 pagination bounds must be positive")
        self.token = token
        self.page_size = page_size
        self.max_pages = max_pages
        self.history_received_counts: dict[str, int] = {}
        self.client = client or SsiFcDataClient(
            token,
            endpoints=SsiEndpointMap(api_base_url=base_url.rstrip("/")),
        )

    async def securities_by_board(self, board: str) -> Any:
        return await self.client.securities_by_board(board)

    async def securities_summary(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        *,
        page_index: int = 1,
        page_size: int | None = None,
    ) -> Any:
        return await self.client.securities_summary(
            symbol,
            start,
            end,
            page_index=page_index,
            page_size=page_size or self.page_size,
        )

    async def ohlc(
        self,
        ticker: str,
        start: datetime,
        end: datetime,
        timeframe: str = "1d",
    ) -> dict[str, Any]:
        interval = timeframe.lower()
        if interval in {"1day", "day_1"}:
            interval = "1d"
        if interval not in {"1d", "1m"}:
            raise ValueError("SSI v3 ingestion adapter supports daily and 1-minute OHLC")
        symbol = ticker.strip().upper()
        self.history_received_counts[symbol] = 0
        if not symbol:
            raise ValueError("SSI v3 OHLC symbol is required")
        if end < start:
            raise ValueError("SSI v3 OHLC end date must not precede start date")

        rows: list[dict[str, Any]] = []
        reported_pages: int | None = None
        seen_pages: set[str] = set()
        path = self.client.endpoints.ohlc_path
        for page in range(1, self.max_pages + 1):
            payload = await self.client._get(
                path,
                token=self.token,
                params={
                    "symbol": symbol,
                    "from": _date_param(start),
                    "to": _date_param(end),
                    "timeFrame": interval,
                    "pageIndex": page,
                    "pageSize": self.page_size,
                },
            )
            if not isinstance(payload, dict):
                raise SsiV3MarketContractError("SSI v3 OHLC response is not an object.")
            if str(payload.get('code')) == '204' and payload.get('data') is None:
                if reported_pages is not None and page <= reported_pages:
                    raise SsiV3MarketContractError('SSI v3 OHLC empty content before declared pagination completed.')
                return {'data':rows}
            page_rows = payload.get("data")
            if not isinstance(page_rows, list):
                raise SsiV3MarketContractError("SSI v3 OHLC response has no data row list.")
            self.history_received_counts[symbol] += len(page_rows)
            pages = _page_count(payload)
            if reported_pages is not None and pages is not None and pages != reported_pages:
                raise SsiV3MarketContractError(
                    "SSI v3 OHLC pagination metadata changed during collection."
                )
            if pages is not None:
                reported_pages = pages
                if pages > self.max_pages:
                    raise SsiV3MarketContractError(
                        "SSI v3 OHLC history exceeds the bounded pagination limit."
                    )
                if pages == 0:
                    if page_rows:
                        raise SsiV3MarketContractError(
                            "SSI v3 OHLC returned rows with pagesCount=0."
                        )
                    return {"data": []}

            signature = hashlib.sha256(
                json.dumps(page_rows, sort_keys=True, default=str, separators=(",", ":")).encode(
                    "utf-8"
                )
            ).hexdigest()
            if page_rows and signature in seen_pages:
                raise SsiV3MarketContractError(
                    "SSI v3 OHLC repeated a page before history collection completed."
                )
            if page_rows:
                seen_pages.add(signature)

            for row in page_rows:
                if not isinstance(row, dict):
                    raise SsiV3MarketContractError("SSI v3 OHLC page contains an invalid row.")
                row_symbol = str(row.get("symbol") or row.get("Symbol") or "").strip().upper()
                if row_symbol != symbol:
                    raise SsiV3MarketContractError(
                        f"SSI v3 OHLC returned a different symbol for {symbol}."
                    )
                trading_date = row.get("tradingDate", row.get("TradingDate"))
                normalized = dict(row)
                normalized["timestamp"] = _market_timestamp(trading_date)
                observed_time = datetime.fromisoformat(normalized["timestamp"]).time()
                if interval == "1m" and observed_time == time.min:
                    raise SsiV3MarketContractError("SSI intraday row is missing its market time.")
                rows.append(normalized)

            if pages is not None:
                if page >= pages:
                    return {"data": rows}
                if not page_rows:
                    raise SsiV3MarketContractError(
                        "SSI v3 OHLC returned an empty page before pagesCount was reached."
                    )
                continue

            # The public response sample omits pagesCount. In that shape, keep
            # requesting pages until a short or empty page proves completion.
            if len(page_rows) < self.page_size:
                return {"data": rows}

        raise SsiV3MarketContractError(
            "SSI v3 OHLC history may be incomplete: bounded pagination limit reached."
        )
