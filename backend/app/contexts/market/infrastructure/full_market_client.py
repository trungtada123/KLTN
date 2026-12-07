"""Pooled, throttled SSI v3 REST with shared cooldown and token renewal."""

import asyncio
import time
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime

import httpx
from app.contexts.market.infrastructure.ssi_client import SsiEndpointMap
from app.contexts.market.infrastructure.ssi_v3_market import SsiV3MarketDataAdapter


class FullMarketSourceError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class RequestGate:
    def __init__(self, rate):
        self.interval = 1 / rate
        self.next_at = 0.0
        self.pause_until = 0.0
        self.lock = asyncio.Lock()

    async def wait(self):
        async with self.lock:
            while (delay := max(self.next_at, self.pause_until) - time.monotonic()) > 0:
                await asyncio.sleep(delay)
            self.next_at = time.monotonic() + self.interval

    def pause(self, seconds):
        self.pause_until = max(self.pause_until, time.monotonic() + max(0, seconds))


def retry_delay(headers, now=None):
    now = now or datetime.now(UTC)
    raw = headers.get("Retry-After")
    if raw:
        try:
            return max(1, float(raw))
        except ValueError:
            try:
                return max(1, (parsedate_to_datetime(raw) - now).total_seconds())
            except (ValueError, TypeError):
                pass
    reset = headers.get("X-RATELIMIT-RESET")
    if reset:
        try:
            number = float(reset)
            if number > 1e12:
                number /= 1000
            return max(1, number - now.timestamp()) if number > 1e9 else max(1, number)
        except ValueError:
            pass
    return 10


class FullMarketClient:
    def __init__(self, settings, token_provider=None, transport=None):
        self.settings = settings
        self.endpoints = SsiEndpointMap(api_base_url=settings.ssi_api_base_url)
        self.gate = RequestGate(settings.market_request_rate)
        self.http = httpx.AsyncClient(
            timeout=httpx.Timeout(25, connect=5),
            trust_env=False,
            limits=httpx.Limits(
                max_connections=settings.market_concurrency,
                max_keepalive_connections=settings.market_concurrency,
            ),
            transport=transport,
        )
        self.token_provider = token_provider
        self.token_lock = asyncio.Lock()
        self.current_token = None
        self.token_at = 0.0
        self.adapter = SsiV3MarketDataAdapter("managed-token", client=self)
        self.stats = {"requests": 0, "rate_limits": 0, "transport_errors": 0}

    @property
    def history_received_counts(self):
        return self.adapter.history_received_counts

    async def token(self, force=False):
        async with self.token_lock:
            if force or self.current_token is None or time.monotonic() - self.token_at > 900:
                if self.token_provider:
                    self.current_token = await self.token_provider()
                else:
                    from app.workers.market import _issue_token

                    _, self.current_token = await _issue_token(self.settings)
                self.token_at = time.monotonic()
            return self.current_token

    async def _get(self, path, *, token=None, params):
        for attempt in range(3):
            await self.gate.wait()
            access = await self.token()
            self.stats["requests"] += 1
            try:
                response = await self.http.get(
                    self.endpoints.url(path),
                    params=params,
                    headers={"Authorization": "Bearer " + access, "Accept-Language": "vi"},
                )
            except httpx.RequestError:
                self.stats["transport_errors"] += 1
                if attempt == 2:
                    raise FullMarketSourceError("network_error") from None
                await asyncio.sleep(2**attempt)
                continue
            if response.headers.get("X-RATELIMIT-REMAINING") == "0":
                self.gate.pause(retry_delay(response.headers))
            if response.status_code == 429:
                self.stats["rate_limits"] += 1
                self.gate.pause(retry_delay(response.headers))
                continue
            if response.status_code == 401 and attempt < 2:
                async with self.token_lock:
                    if self.current_token == access:
                        self.current_token = None
                await self.token()
                continue
            if response.status_code >= 500 and attempt < 2:
                await asyncio.sleep(2**attempt)
                continue
            if response.status_code == 204:
                return {"code": "204", "data": None}
            if response.status_code != 200:
                raise FullMarketSourceError("http_" + str(response.status_code))
            try:
                payload = response.json()
            except ValueError:
                raise FullMarketSourceError("invalid_json") from None
            if not isinstance(payload, (dict, list)):
                raise FullMarketSourceError("invalid_response_shape")
            # HTTP 200 alone does not certify a successful provider operation.
            # Keep business failures retryable instead of persisting no_data.
            if (
                isinstance(payload, dict)
                and "code" in payload
                and str(payload["code"]) not in {"0", "200", "204"}
            ):
                raise FullMarketSourceError("provider_error")
            return payload
        raise FullMarketSourceError("rate_limited")

    async def securities_by_board(self, board):
        return await self._get(self.endpoints.securities_by_board_path, params={"board": board})

    async def daily_master(self, day):
        """Return complete same-session (board, symbol) pairs, without inferring asset type."""
        return set(await self.daily_master_rows(day))

    async def daily_master_rows(self, day):
        """Read complete daily master data, including date-scoped SSI reference prices."""
        wire_day = day.strftime("%Y/%m/%d")
        page_size, max_pages = 1000, 20
        entries = {}
        pagination = None
        for index in range(1, max_pages + 1):
            payload = await self._get(
                self.endpoints.master_data_path,
                params={
                    "from": wire_day, "to": wire_day, "pageIndex": index, "pageSize": page_size
                },
            )
            if not isinstance(payload, dict):
                raise FullMarketSourceError("invalid_daily_master")
            if str(payload.get("code")) == "204":
                raise FullMarketSourceError("daily_master_unavailable")
            current = (payload.get("pagesCount"), payload.get("itemsCount"))
            pages, items = current
            rows = payload.get("data")
            if (
                type(pages) is not int or type(items) is not int
                or not 1 <= pages <= max_pages or index > pages
                or not 1 <= items <= pages * page_size
                or (pagination is not None and current != pagination)
                or payload.get("pageIndex") != index
                or not isinstance(rows, list) or not 1 <= len(rows) <= page_size
            ):
                raise FullMarketSourceError("incomplete_daily_master")
            pagination = current
            for row in rows:
                if not isinstance(row, dict) or row.get("tradingDate") != wire_day:
                    raise FullMarketSourceError("invalid_daily_master_row")
                board = row.get("board") or row.get("exchange")
                ticker = row.get("symbol")
                if not isinstance(board, str) or not isinstance(ticker, str):
                    raise FullMarketSourceError("invalid_daily_master_row")
                pair = (board.strip().upper(), ticker.strip().upper())
                if not all(pair) or pair in entries:
                    raise FullMarketSourceError("invalid_daily_master_row")
                entries[pair] = row
            if index == pages:
                if len(entries) != items:
                    raise FullMarketSourceError("incomplete_daily_master")
                return entries
        raise FullMarketSourceError("incomplete_daily_master")

    async def _index_session_rows(self, symbol, day):
        wire_day = day.strftime("%Y/%m/%d")
        payload = await self._get(
            self.endpoints.index_summary_path,
            params={"index": symbol, "tradingDate": wire_day},
        )
        if isinstance(payload, dict) and str(payload.get("code")) == "204":
            return []
        rows = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise FullMarketSourceError("invalid_session_summary")
        if any(not isinstance(row, dict) or row.get("tradingDate") != wire_day for row in rows):
            raise FullMarketSourceError("unexpected_session_summary_date")
        return rows

    async def has_trading_session(self, day):
        return bool(await self._index_session_rows("VNINDEX", day))

    async def is_market_index(self, symbol, day):
        for row in await self._index_session_rows(symbol, day):
            try:
                value = Decimal(str(row.get("indexValue")))
            except InvalidOperation:
                continue
            if value.is_finite() and value > 0:
                return True
        return False

    async def index_list(self):
        return await self._get(self.endpoints.index_list_path, params={})

    async def ohlc(self, ticker, start, end, timeframe="1d"):
        return await self.adapter.ohlc(ticker, start, end, timeframe)

    async def close(self):
        await self.http.aclose()
