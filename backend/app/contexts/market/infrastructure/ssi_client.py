"""SSI FastConnect v3 transport boundary.

Only this module knows SSI's HTTP and WebSocket contracts. The domain and UI
remain provider-neutral and continue to use fixtures until a credential profile
has been verified against SSI's sandbox/production entitlement.
"""

from __future__ import annotations

import os
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from app.contexts.identity.application.credential_vault import SsiCredentials
from app.contexts.portfolio.application.ports import TradingProvider


class SsiContractError(RuntimeError):
    """Raised before an unverified SSI wire contract can be used live."""


def extract_token_response(payload: object) -> tuple[str, str | None]:
    """Extract SSI access/refresh tokens without exposing the raw response."""
    body = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not isinstance(body, dict):
        raise SsiContractError("SSI token response has an invalid shape")
    access_token = body.get("accessToken")
    refresh_token = body.get("refreshToken")
    if not isinstance(access_token, str) or not access_token:
        raise SsiContractError("SSI token response did not contain accessToken")
    if refresh_token is not None and not isinstance(refresh_token, str):
        raise SsiContractError("SSI token response has an invalid refreshToken")
    return access_token, refresh_token


def extract_otp_transaction_id(payload: object) -> str:
    """Extract the opaque OTP challenge ID without returning raw SSI payload."""
    body = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not isinstance(body, dict):
        raise SsiContractError("SSI OTP response has an invalid shape")
    transaction_id = body.get("transactionId")
    if not isinstance(transaction_id, str) or not transaction_id.strip():
        raise SsiContractError("SSI OTP response did not contain transactionId")
    return transaction_id.strip()


def extract_optional_otp_transaction_id(payload: object) -> str | None:
    """Accept both SSI SMS/Email and Mobile Approval OTP responses."""
    body = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not isinstance(body, dict):
        raise SsiContractError("SSI OTP response has an invalid shape")
    transaction_id = body.get("transactionId")
    if transaction_id is None:
        return None
    if not isinstance(transaction_id, str) or not transaction_id.strip():
        raise SsiContractError("SSI OTP response has an invalid transactionId")
    return transaction_id.strip()


def extract_token_expiry(payload: object, *, now: datetime | None = None) -> datetime | None:
    """Read an optional SSI token expiry while rejecting malformed values."""
    body = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not isinstance(body, dict):
        raise SsiContractError("SSI token response has an invalid shape")
    raw_expiry = body.get("expiresAt")
    if isinstance(raw_expiry, (int, float)) and not isinstance(raw_expiry, bool):
        if raw_expiry <= 0:
            raise SsiContractError("SSI token response has an invalid expiresAt")
        seconds = float(raw_expiry) / 1000 if raw_expiry >= 10_000_000_000 else float(raw_expiry)
        return datetime.fromtimestamp(seconds, tz=UTC)
    if isinstance(raw_expiry, str) and raw_expiry:
        try:
            parsed = datetime.fromisoformat(raw_expiry.replace("Z", "+00:00"))
        except ValueError as exc:
            raise SsiContractError("SSI token response has an invalid expiresAt") from exc
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    raw_seconds = body.get("expiresIn")
    if isinstance(raw_seconds, (int, float)) and not isinstance(raw_seconds, bool):
        if raw_seconds <= 0:
            raise SsiContractError("SSI token response has an invalid expiresIn")
        base = now or datetime.now(UTC)
        return base.astimezone(UTC) + timedelta(seconds=float(raw_seconds))
    if raw_expiry is not None or raw_seconds is not None:
        raise SsiContractError("SSI token response has an invalid expiry")
    return None


class CredentialField(StrEnum):
    API_KEY = "api_key"
    API_SECRET = "api_secret"
    CONSUMER_ID = "consumer_id"
    CONSUMER_SECRET = "consumer_secret"
    PUBLIC_KEY = "public_key"
    PRIVATE_KEY = "private_key"


@dataclass(frozen=True, slots=True)
class SsiApiCredentialMapping:
    """Map a supplied four-field profile to the v3 token payload explicitly.

    SSI's v3 reference documents ``apiKey`` and ``apiSecret`` at the token
    endpoint, while the supplied profile is named ConsumerID, ConsumerSecret,
    PublicKey and PrivateKey. This mapping is supplied by server configuration
    after confirming the SSI product/SDK; the browser never chooses it and the
    adapter never guesses.
    """

    api_key_from: CredentialField
    api_secret_from: CredentialField

    @classmethod
    def from_environment(
        cls,
        api_key_value: str | None = None,
        api_secret_value: str | None = None,
    ) -> SsiApiCredentialMapping:
        """Load an explicit field mapping; refuse missing or unknown values."""
        api_key_value = (
            os.getenv("SSI_API_KEY_FIELD", "") if api_key_value is None else api_key_value
        )
        api_secret_value = (
            os.getenv("SSI_API_SECRET_FIELD", "") if api_secret_value is None else api_secret_value
        )
        try:
            api_key = CredentialField(api_key_value)
            api_secret = CredentialField(api_secret_value)
        except ValueError as exc:
            raise SsiContractError(
                "SSI credential mapping must use a supported credential field"
            ) from exc
        try:
            return cls(api_key_from=api_key, api_secret_from=api_secret)
        except ValueError as exc:
            raise SsiContractError(str(exc)) from exc

    @classmethod
    def documented_contract(cls) -> SsiApiCredentialMapping:
        return cls(CredentialField.API_KEY, CredentialField.API_SECRET)

    def __post_init__(self) -> None:
        if self.api_key_from == self.api_secret_from:
            raise ValueError("apiKey and apiSecret must map to different credential fields")

    def token_payload(self, credentials: SsiCredentials) -> dict[str, str]:
        values = {
            # The UI/API accepts SSI's four-field profile.  Some SSI profiles
            # additionally expose apiKey/apiSecret; prefer those when present,
            # but make the documented four-field profile usable by falling
            # back to ConsumerID/ConsumerSecret rather than failing locally.
            CredentialField.API_KEY: credentials.api_key or credentials.consumer_id,
            CredentialField.API_SECRET: credentials.api_secret or credentials.consumer_secret,
            CredentialField.CONSUMER_ID: credentials.consumer_id,
            CredentialField.CONSUMER_SECRET: credentials.consumer_secret,
            CredentialField.PUBLIC_KEY: credentials.public_key,
            CredentialField.PRIVATE_KEY: credentials.private_key,
        }
        api_key = values[self.api_key_from]
        api_secret = values[self.api_secret_from]
        if not isinstance(api_key, str) or not api_key:
            raise SsiContractError("apiKey credential is not configured")
        if not isinstance(api_secret, str) or not api_secret:
            raise SsiContractError("apiSecret credential is not configured")
        return {
            "apiKey": api_key,
            "apiSecret": api_secret,
        }


@dataclass(frozen=True, slots=True)
class SsiEndpointMap:
    """Verified SSI v3 endpoint names; unverified Trading paths stay unset."""

    # Resolve environment at instance creation time.  The previous class
    # default was evaluated when this module was imported, so values loaded
    # from .env (or injected by a service restart) could be silently ignored.
    api_base_url: str = field(
        default_factory=lambda: os.getenv("SSI_API_BASE_URL", "https://api.ssi.com.vn")
    )
    auth_token_path: str = "/api/v3/auth/token"
    auth_refresh_path: str = "/api/v3/auth/refresh"
    auth_request_otp_path: str = "/api/v3/auth/requestOtp"
    securities_by_board_path: str = "/api/v3/data/securitiesByBoard"
    master_data_path: str = "/api/v3/data/masterdata"
    securities_summary_path: str = "/api/v3/data/securitiesSummary"
    index_list_path: str = "/api/v3/data/indexList"
    index_summary_path: str = "/api/v3/data/indexSummary"
    ohlc_path: str = "/api/v3/data/ohlc"
    # The Developer Portal documents the stream host; deployments may override
    # this with the SDK's versioned path when SSI provisions that endpoint.
    stream_url: str = field(
        default_factory=lambda: os.getenv("SSI_STREAM_URL", "wss://stream.ssi.com.vn")
    )
    account_info_path: str = "/api/v3/account/info"
    balance_path: str | None = "/api/v3/trading/accountBalance"
    # Verified in the SSI Developer Portal. Balance and order paths remain
    # unset until their request/response fixtures are captured.
    positions_path: str | None = "/api/v3/trading/position"
    max_buy_sell_path: str | None = "/api/v3/trading/maxBuySell"
    ppmmr_account_path: str | None = "/api/v3/trading/ppmmrAccount"
    order_book_path: str | None = "/api/v3/trading/orderBook"
    orders_path: str | None = None

    def url(self, path: str) -> str:
        return self.api_base_url.rstrip("/") + path


class _SsiHttpClient:
    def __init__(self, endpoints: SsiEndpointMap | None = None, timeout: float = 12.0) -> None:
        self.endpoints = endpoints or SsiEndpointMap()
        self.timeout = timeout

    async def _get(self, path: str, *, token: str, params: dict[str, Any]) -> Any:
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept-Language": "vi",
            "Content-Type": "application/json",
        }
        # SSI endpoints must be reached directly. Inherited desktop proxy
        # variables frequently cause httpx.ConnectError before any HTTP
        # response (especially on Windows), so do not route API auth through
        # an ambient proxy.
        return await self._request("GET", path, headers=headers, params=params)

    async def _request(
        self, method: str, path: str, *, headers: dict[str, str], **kwargs: Any
    ) -> Any:
        """Call SSI with a direct route, then one OS-proxy retry.

        Windows desktops frequently have stale proxy variables; conversely
        some networks require them. Retry only transport failures and never
        retry an HTTP 4xx/5xx response (those are real SSI errors).
        """
        last_error: Exception | None = None
        # A desktop may require its HTTPS proxy while another network blocks
        # that proxy. Try each route once so a dead route cannot multiply the
        # full request timeout. Never retry an HTTP response: SSI errors
        # (401/403/429/etc.) are actionable provider responses.
        for trust_env in (False, True):
            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(self.timeout, connect=min(self.timeout, 5.0)),
                    trust_env=trust_env,
                    follow_redirects=True,
                    http2=False,
                ) as client:
                    response = await client.request(
                        method, self.endpoints.url(path), headers=headers, **kwargs
                    )
                    response.raise_for_status()
                    return response.json()
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as exc:
                last_error = exc
        if last_error is not None:
            raise last_error
        raise RuntimeError("SSI request failed")


class SsiAuthClient(_SsiHttpClient):
    async def _post(self, path: str, payload: dict[str, str]) -> dict[str, Any]:
        headers = {"Accept-Language": "vi", "Content-Type": "application/json"}
        result = await self._request("POST", path, headers=headers, json=payload)
        if not isinstance(result, dict):
            raise SsiContractError("SSI auth response has an invalid shape")
        return result

    async def request_otp(
        self, credentials: SsiCredentials, *, mapping: SsiApiCredentialMapping
    ) -> dict[str, Any]:
        """Request an SSI OTP transaction; callers keep the returned ID server-side."""
        return await self._post(
            self.endpoints.auth_request_otp_path, mapping.token_payload(credentials)
        )

    async def issue_token(
        self,
        credentials: SsiCredentials,
        *,
        mapping: SsiApiCredentialMapping,
        otp: str | None = None,
        transaction_id: str | None = None,
    ) -> dict[str, Any]:
        """Obtain a v3 access token without exposing the response to the browser."""
        payload = mapping.token_payload(credentials)
        if otp is not None:
            payload["otp"] = otp
        if transaction_id is not None:
            payload["transactionId"] = transaction_id
        return await self._post(self.endpoints.auth_token_path, payload)

    async def refresh_token(self, refresh_token: str) -> dict[str, Any]:
        return await self._post(self.endpoints.auth_refresh_path, {"refreshToken": refresh_token})


class SsiFcDataClient(_SsiHttpClient):
    _TIMEFRAMES = frozenset({"1m", "3m", "5m", "15m", "30m", "1h", "1d"})

    def __new__(cls, token: str, endpoints: SsiEndpointMap | None = None, timeout: float = 12.0):
        # Keep v3 deployments explicit while supporting the official FCData
        # consumer profile. Trading remains on its separate v3 client.
        from app.core.config import get_settings

        settings = get_settings()
        if endpoints is None and settings.ssi_fcdata_protocol == "v2":
            from app.contexts.market.infrastructure.ssi_v2_client import SsiV2FcDataClient

            return SsiV2FcDataClient(token, base_url=settings.ssi_fcdata_base_url, timeout=timeout)
        return super().__new__(cls)

    def __init__(
        self, token: str, endpoints: SsiEndpointMap | None = None, timeout: float = 12.0
    ) -> None:
        super().__init__(endpoints, timeout)
        self.token = token

    async def securities_by_board(self, board: str) -> dict[str, Any]:
        return await self._get(
            self.endpoints.securities_by_board_path, token=self.token, params={"board": board}
        )

    async def master_data(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        page_index: int | None = None,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        """Read SSI's provider master-data contract for basic security facts."""
        params: dict[str, Any] = {}
        if start is not None:
            params["from"] = start.strftime("%Y/%m/%d")
        if end is not None:
            params["to"] = end.strftime("%Y/%m/%d")
        if page_index is not None:
            params["pageIndex"] = page_index
        if page_size is not None:
            params["pageSize"] = page_size
        return await self._get(self.endpoints.master_data_path, token=self.token, params=params)

    async def securities_summary(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        *,
        page_index: int | None = None,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        params = {
            "symbol": symbol.upper(),
            "from": start.strftime("%Y/%m/%d"),
            "to": end.strftime("%Y/%m/%d"),
        }
        if page_index is not None:
            params["pageIndex"] = page_index
        if page_size is not None:
            params["pageSize"] = page_size
        return await self._get(
            self.endpoints.securities_summary_path, token=self.token, params=params
        )

    async def index_list(self, *, board: str | None = None) -> dict[str, Any] | list[Any]:
        """Read SSI index master data, optionally scoped to one board."""
        params: dict[str, Any] = {}
        if board:
            params["board"] = board.upper()
        return await self._get(self.endpoints.index_list_path, token=self.token, params=params)

    async def index_summary(
        self,
        *,
        index: str | None = None,
        board: str | None = None,
        trading_date: datetime | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Read one day's index summary using exactly one index or board."""
        if bool(index) == bool(board):
            raise ValueError("SSI indexSummary requires exactly one of index or board")
        params: dict[str, Any] = {"index": index.upper()} if index else {"board": board.upper()}
        if trading_date:
            params["tradingDate"] = trading_date.strftime("%Y/%m/%d")
        return await self._get(self.endpoints.index_summary_path, token=self.token, params=params)

    async def ohlc(
        self, ticker: str, start: datetime, end: datetime, timeframe: str = "1d"
    ) -> dict[str, Any]:
        """Read complete bounded history, never silently return SSI's first page."""
        normalized_timeframe = timeframe.lower()
        if normalized_timeframe not in self._TIMEFRAMES:
            raise ValueError("SSI OHLC timeframe is not supported")
        # Production SSI rejects date-only OHLC bounds with 400213, including
        # daily candles. Send explicit local datetimes for every timeframe.
        market_zone = ZoneInfo("Asia/Ho_Chi_Minh")
        wire_start = start.replace(tzinfo=market_zone) if start.tzinfo is None else start.astimezone(market_zone)
        wire_end = end.replace(tzinfo=market_zone) if end.tzinfo is None else end.astimezone(market_zone)
        if normalized_timeframe == "1d":
            wire_start = wire_start.replace(hour=0, minute=0, second=0, microsecond=0)
        date_format = "%Y/%m/%d %H:%M:%S"
        page_size, max_pages = 1000, 20
        rows: list[dict[str, Any]] = []
        seen_pages: set[str] = set()
        for page_index in range(1, max_pages + 1):
            payload = await self._get(
                self.endpoints.ohlc_path,
                token=self.token,
                params={
                    "symbol": ticker.upper(),
                    "from": wire_start.strftime(date_format),
                    "to": wire_end.strftime(date_format),
                    "timeFrame": normalized_timeframe,
                    "pageIndex": page_index,
                    "pageSize": page_size,
                },
            )
            # SSI v3 can send HTTP 200 with provider code 204 for an empty
            # history window. A later empty page cannot certify its completeness.
            if not isinstance(payload, dict):
                raise SsiContractError("SSI OHLC response did not contain data rows")
            page = payload.get("data")
            pages_count = payload.get("pagesCount")
            if (
                page_index == 1 and str(payload.get("code")) == "204" and page is None
                and (pages_count is None or type(pages_count) is int and pages_count in (0, 1))
            ):
                return {"code": 204, "data": []}
            if not isinstance(page, list):
                raise SsiContractError("SSI OHLC response did not contain data rows")
            if any(not isinstance(row, dict) for row in page):
                raise SsiContractError("SSI OHLC response contained an invalid row")
            if pages_count is not None and (
                isinstance(pages_count, bool) or not isinstance(pages_count, int)
                or pages_count < 1 or pages_count > max_pages
            ):
                raise SsiContractError("SSI OHLC pagination exceeds the supported bound")
            if page:
                signature = json.dumps(page, sort_keys=True, separators=(",", ":"))
                if signature in seen_pages:
                    raise SsiContractError("SSI OHLC pagination repeated a page")
                seen_pages.add(signature)
                rows.extend(page)
            if pages_count is not None:
                if page_index >= pages_count:
                    return {"data": rows}
                if not page:
                    raise SsiContractError("SSI OHLC pagination ended before the reported last page")
            elif len(page) < page_size:
                return {"data": rows}
        raise SsiContractError("SSI OHLC pagination exceeds the supported bound")


class SsiTradingClient(_SsiHttpClient, TradingProvider):
    """Read-only client activated only after the Trading schemas are captured."""

    provider_name = "ssi-trading"

    def __init__(
        self, token: str, endpoints: SsiEndpointMap | None = None, timeout: float = 20.0
    ) -> None:
        super().__init__(endpoints, timeout)
        self.token = token

    def _verified_path(self, path: str | None, capability: str) -> str:
        if path is None:
            raise SsiContractError(
                f"SSI Trading {capability} path is not verified; "
                "add a portal/SDK contract fixture first"
            )
        return path

    async def balance(
        self, account: str | None = None, *, client_id: str | None = None
    ) -> dict[str, Any]:
        if not account:
            raise ValueError("SSI Trading account balance requires accountNo")
        params = {"accountNo": account}
        if client_id:
            params["clientId"] = client_id
        return await self._get(
            self._verified_path(self.endpoints.balance_path, "balance"),
            token=self.token,
            params=params,
        )

    async def account_info(self) -> dict[str, Any] | list[dict[str, Any]]:
        """Return the provider's account list without exposing the token."""
        return await self._get(
            self.endpoints.account_info_path,
            token=self.token,
            params={},
        )

    async def positions(
        self,
        account: str | None = None,
        *,
        client_id: str | None = None,
        query_summary: bool | None = None,
    ) -> dict[str, Any]:
        if not account:
            raise ValueError("SSI Trading positions requires accountNo")
        params: dict[str, Any] = {"accountNo": account}
        if client_id:
            params["clientId"] = client_id
        if query_summary is not None:
            params["querySummary"] = query_summary
        return await self._get(
            self._verified_path(self.endpoints.positions_path, "positions"),
            token=self.token,
            params=params,
        )

    async def max_buy_sell(self, account: str, symbol: str, price: str) -> dict[str, Any]:
        """Read the provider-calculated maximum buy/sell quantities."""
        if not account or not symbol or not price:
            raise ValueError("SSI maxBuySell requires accountNo, symbol and price")
        return await self._get(
            self._verified_path(self.endpoints.max_buy_sell_path, "maxBuySell"),
            token=self.token,
            params={"accountNo": account, "symbol": symbol.upper(), "price": price},
        )

    async def ppmmr_account(self, account: str, *, client_id: str | None = None) -> dict[str, Any]:
        """Read purchasing-power and margin-ratio facts for an account."""
        if not account:
            raise ValueError("SSI ppmmrAccount requires accountNo")
        params: dict[str, Any] = {"accountNo": account}
        if client_id:
            params["clientId"] = client_id
        return await self._get(
            self._verified_path(self.endpoints.ppmmr_account_path, "ppmmrAccount"),
            token=self.token,
            params=params,
        )

    async def order_book(
        self,
        account: str,
        from_date: datetime,
        to_date: datetime,
        *,
        symbol: str | None = None,
        order_status: str | None = None,
        page_size: int | None = None,
        page_index: int | None = None,
    ) -> dict[str, Any]:
        """Read paginated order history; does not place or mutate orders."""
        if not account:
            raise ValueError("SSI orderBook requires accountNo")
        if to_date < from_date:
            raise ValueError("SSI orderBook to_date must not be before from_date")
        params: dict[str, Any] = {
            "accountNo": account,
            "from": from_date.isoformat(),
            "to": to_date.isoformat(),
        }
        if symbol:
            params["symbol"] = symbol.upper()
        if order_status:
            params["orderStatus"] = order_status
        if page_size is not None:
            params["pageSize"] = page_size
        if page_index is not None:
            params["pageIndex"] = page_index
        return await self._get(
            self._verified_path(self.endpoints.order_book_path, "orderBook"),
            token=self.token,
            params=params,
        )

    async def orders(
        self,
        account: str | None = None,
        *,
        from_date: datetime | None = None,
        to_date: datetime | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if account:
            params["account"] = account
        if from_date:
            params["from"] = from_date.isoformat()
        if to_date:
            params["to"] = to_date.isoformat()
        return await self._get(
            self._verified_path(self.endpoints.orders_path, "orders"),
            token=self.token,
            params=params,
        )
