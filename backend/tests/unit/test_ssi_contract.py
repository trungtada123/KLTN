from datetime import UTC, datetime
from decimal import Decimal

import pytest
from app.api.v1 import credentials as credentials_api
from app.api.v1 import market as market_api
from app.api.v1.portfolio import _normalize_ssi_accounts
from app.contexts.identity.application.credential_vault import SsiCredentials
from app.contexts.market.infrastructure.realtime import SsiRealtimeClient
from app.contexts.market.infrastructure.ssi_client import (
    CredentialField,
    SsiApiCredentialMapping,
    SsiAuthClient,
    SsiContractError,
    SsiEndpointMap,
    SsiFcDataClient,
    SsiTradingClient,
    extract_optional_otp_transaction_id,
    extract_otp_transaction_id,
    extract_token_expiry,
    extract_token_response,
)
from app.contexts.portfolio.application import live_service


def test_token_payload_uses_an_explicit_mapping() -> None:
    credentials = SsiCredentials("consumer-id", "consumer-secret", "public", "private")
    mapping = SsiApiCredentialMapping(
        api_key_from=CredentialField.CONSUMER_ID,
        api_secret_from=CredentialField.CONSUMER_SECRET,
    )
    assert mapping.token_payload(credentials) == {
        "apiKey": "consumer-id",
        "apiSecret": "consumer-secret",
    }


def test_four_field_profile_falls_back_to_consumer_credentials() -> None:
    credentials = SsiCredentials("consumer-id", "consumer-secret", "public", "private")
    mapping = SsiApiCredentialMapping.documented_contract()
    assert mapping.token_payload(credentials) == {
        "apiKey": "consumer-id",
        "apiSecret": "consumer-secret",
    }


def test_token_mapping_rejects_duplicate_credential_field() -> None:
    with pytest.raises(ValueError, match="different credential fields"):
        SsiApiCredentialMapping(
            api_key_from=CredentialField.CONSUMER_ID,
            api_secret_from=CredentialField.CONSUMER_ID,
        )


def test_token_mapping_from_environment_requires_explicit_fields(monkeypatch) -> None:
    monkeypatch.setenv("SSI_API_KEY_FIELD", "consumer_id")
    monkeypatch.setenv("SSI_API_SECRET_FIELD", "consumer_secret")

    mapping = SsiApiCredentialMapping.from_environment()

    assert mapping.api_key_from == CredentialField.CONSUMER_ID
    assert mapping.api_secret_from == CredentialField.CONSUMER_SECRET


def test_token_mapping_from_environment_rejects_missing_or_unknown_fields(monkeypatch) -> None:
    monkeypatch.delenv("SSI_API_KEY_FIELD", raising=False)
    monkeypatch.delenv("SSI_API_SECRET_FIELD", raising=False)

    with pytest.raises(RuntimeError, match="mapping"):
        SsiApiCredentialMapping.from_environment()


def test_api_mapping_uses_documented_contract_without_overrides(monkeypatch) -> None:
    monkeypatch.delenv("SSI_API_KEY_FIELD", raising=False)
    monkeypatch.delenv("SSI_API_SECRET_FIELD", raising=False)

    mapping = credentials_api._ssi_mapping()

    assert mapping.api_key_from == CredentialField.API_KEY
    assert mapping.api_secret_from == CredentialField.API_SECRET


def test_api_mapping_honors_explicit_legacy_override(monkeypatch) -> None:
    monkeypatch.setenv("SSI_API_KEY_FIELD", "consumer_id")
    monkeypatch.setenv("SSI_API_SECRET_FIELD", "consumer_secret")

    mapping = credentials_api._ssi_mapping()

    assert mapping.api_key_from == CredentialField.CONSUMER_ID
    assert mapping.api_secret_from == CredentialField.CONSUMER_SECRET


def test_api_mapping_rejects_partial_override(monkeypatch) -> None:
    monkeypatch.setenv("SSI_API_KEY_FIELD", "consumer_id")
    monkeypatch.delenv("SSI_API_SECRET_FIELD", raising=False)

    with pytest.raises(SsiContractError, match="mapping"):
        credentials_api._ssi_mapping()


def test_token_response_parser_accepts_official_data_wrapper() -> None:
    assert extract_token_response(
        {"data": {"accessToken": "access", "refreshToken": "refresh"}}
    ) == ("access", "refresh")


def test_token_response_parser_rejects_missing_access_token() -> None:
    with pytest.raises(SsiContractError, match="accessToken"):
        extract_token_response({"data": {"refreshToken": "refresh"}})


def test_otp_transaction_parser_accepts_data_wrapper_and_rejects_missing_id() -> None:
    assert extract_otp_transaction_id({"data": {"transactionId": "txn-1"}}) == "txn-1"
    with pytest.raises(SsiContractError, match="transactionId"):
        extract_otp_transaction_id({"data": {}})


def test_optional_otp_transaction_parser_accepts_sms_response() -> None:
    assert extract_optional_otp_transaction_id({"message": "Thành công"}) is None
    assert extract_optional_otp_transaction_id({"data": {"transactionId": "txn-1"}}) == "txn-1"


@pytest.mark.asyncio
async def test_auth_client_uses_documented_challenge_token_and_refresh_payloads() -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    class RecordingAuth(SsiAuthClient):
        async def _post(self, path: str, payload: dict[str, str]):
            calls.append((path, payload))
            return {"data": {"transactionId": "txn-1"}}

    credentials = SsiCredentials(
        "consumer-id",
        "consumer-secret",
        "public-key",
        "private-key",
        api_key="api-key",
        api_secret="api-secret",
    )
    mapping = SsiApiCredentialMapping.documented_contract()
    client = RecordingAuth()

    await client.request_otp(credentials, mapping=mapping)
    await client.issue_token(
        credentials,
        mapping=mapping,
        otp="123456",
        transaction_id="txn-1",
    )
    await client.refresh_token("refresh-1")

    assert calls == [
        (
            "/api/v3/auth/requestOtp",
            {"apiKey": "api-key", "apiSecret": "api-secret"},
        ),
        (
            "/api/v3/auth/token",
            {
                "apiKey": "api-key",
                "apiSecret": "api-secret",
                "otp": "123456",
                "transactionId": "txn-1",
            },
        ),
        ("/api/v3/auth/refresh", {"refreshToken": "refresh-1"}),
    ]


def test_token_expiry_parser_supports_iso_and_seconds() -> None:
    assert extract_token_expiry({"expiresAt": "2026-09-12T10:00:00Z"}) == datetime(
        2026, 9, 12, 10, tzinfo=UTC
    )
    assert extract_token_expiry(
        {"expiresIn": 60}, now=datetime(2026, 9, 12, 9, tzinfo=UTC)
    ) == datetime(2026, 9, 12, 9, 1, tzinfo=UTC)
    assert extract_token_expiry({"expiresAt": 1779806203}) == datetime.fromtimestamp(
        1779806203, tz=UTC
    )
    assert extract_token_expiry({"expiresAt": 1772075293023}) == datetime.fromtimestamp(
        1772075293.023, tz=UTC
    )


def test_token_expiry_parser_rejects_malformed_expiry() -> None:
    with pytest.raises(SsiContractError, match="expiresIn"):
        extract_token_expiry({"expiresIn": 0})


def test_v3_market_paths_and_ohlc_contract() -> None:
    endpoints = SsiEndpointMap()
    assert endpoints.url(endpoints.auth_token_path) == "https://api.ssi.com.vn/api/v3/auth/token"
    assert endpoints.ohlc_path == "/api/v3/data/ohlc"
    assert endpoints.stream_url == "wss://stream.ssi.com.vn"
    assert endpoints.account_info_path == "/api/v3/account/info"
    assert endpoints.balance_path == "/api/v3/trading/accountBalance"

    client = SsiFcDataClient("server-only-token")
    assert client.token == "server-only-token"
    assert datetime(2026, 9, 9, tzinfo=UTC).isoformat().endswith("+00:00")


def test_account_discovery_normalizes_ssi_data_wrapper() -> None:
    accounts = _normalize_ssi_accounts(
        {"data": [{"accountNo": "001C", "accountType": "CASH"}, {"ignored": True}]}
    )

    assert accounts[0].account_no == "001C"
    assert accounts[0].account_type == "CASH"
    assert len(accounts) == 1


def test_account_discovery_rejects_invalid_response_shape() -> None:
    with pytest.raises(ValueError, match="invalid shape"):
        _normalize_ssi_accounts({"data": "not-a-list"})


@pytest.mark.asyncio
async def test_trading_balance_requires_account_no() -> None:
    client = SsiTradingClient("server-only-token")
    with pytest.raises(ValueError, match="accountNo"):
        await client.balance()


@pytest.mark.asyncio
async def test_verified_trading_balance_uses_official_account_no_query() -> None:
    class RecordingClient(SsiTradingClient):
        async def _get(
            self, path: str, *, token: str, params: dict[str, object]
        ) -> dict[str, object]:
            return {"path": path, "token": token, "params": params}

    client = RecordingClient("server-only-token")
    assert await client.balance("001") == {
        "path": "/api/v3/trading/accountBalance",
        "token": "server-only-token",
        "params": {"accountNo": "001"},
    }

    assert await client.balance("001", client_id="client-7") == {
        "path": "/api/v3/trading/accountBalance",
        "token": "server-only-token",
        "params": {"accountNo": "001", "clientId": "client-7"},
    }


@pytest.mark.asyncio
async def test_account_info_uses_verified_path() -> None:
    class RecordingClient(SsiTradingClient):
        async def _get(
            self, path: str, *, token: str, params: dict[str, object]
        ) -> dict[str, object]:
            return {"path": path, "token": token, "params": params}

    assert await RecordingClient("server-only-token").account_info() == {
        "path": "/api/v3/account/info",
        "token": "server-only-token",
        "params": {},
    }


@pytest.mark.asyncio
async def test_fetch_ssi_portfolio_keeps_token_inside_server_side_service(monkeypatch) -> None:
    class FakeAuth:
        async def issue_token(self, credentials, *, mapping, otp, transaction_id):
            assert credentials.consumer_id == "consumer-id"
            assert otp == "123456"
            return {"accessToken": "server-only-token"}

    class FakeTrading:
        def __init__(self, token, endpoints=None):
            assert token == "server-only-token"

        async def balance(self, account):
            return {"equity": {"accountNo": account, "accountBalance": "1000"}}

        async def positions(self, account):
            return {"data": {"equity": []}}

    monkeypatch.setattr(live_service, "SsiTradingClient", FakeTrading)
    result = await live_service.fetch_ssi_portfolio(
        SsiCredentials("consumer-id", "consumer-secret", "public", "private"),
        account_no="001",
        mapping=SsiApiCredentialMapping(
            api_key_from=CredentialField.CONSUMER_ID,
            api_secret_from=CredentialField.CONSUMER_SECRET,
        ),
        auth_client=FakeAuth(),
        otp="123456",
    )
    assert result.account == "001"
    assert result.cash == Decimal("1000")


@pytest.mark.asyncio
async def test_verified_trading_positions_use_official_account_no_query() -> None:
    class RecordingClient(SsiTradingClient):
        async def _get(
            self, path: str, *, token: str, params: dict[str, object]
        ) -> dict[str, object]:
            return {"path": path, "token": token, "params": params}

    client = RecordingClient("server-only-token")
    payload = await client.positions("001", client_id="client-7", query_summary=True)

    assert payload == {
        "path": "/api/v3/trading/position",
        "token": "server-only-token",
        "params": {
            "accountNo": "001",
            "clientId": "client-7",
            "querySummary": True,
        },
    }


@pytest.mark.asyncio
async def test_trading_read_endpoints_use_documented_query_names() -> None:
    class RecordingClient(SsiTradingClient):
        async def _get(self, path, *, token, params):
            return {"path": path, "params": params}

    client = RecordingClient("server-only-token")
    assert await client.max_buy_sell("001", "ssi", "66000") == {
        "path": "/api/v3/trading/maxBuySell",
        "params": {"accountNo": "001", "symbol": "SSI", "price": "66000"},
    }
    assert await client.ppmmr_account("001", client_id="client-7") == {
        "path": "/api/v3/trading/ppmmrAccount",
        "params": {"accountNo": "001", "clientId": "client-7"},
    }
    start = datetime(2026, 9, 1, tzinfo=UTC)
    end = datetime(2026, 9, 12, tzinfo=UTC)
    assert await client.order_book("001", start, end, symbol="ssi", page_size=10) == {
        "path": "/api/v3/trading/orderBook",
        "params": {
            "accountNo": "001",
            "from": "2026-09-01T00:00:00+00:00",
            "to": "2026-09-12T00:00:00+00:00",
            "symbol": "SSI",
            "pageSize": 10,
        },
    }


@pytest.mark.asyncio
async def test_trading_positions_require_account_no() -> None:
    client = SsiTradingClient("server-only-token")
    with pytest.raises(ValueError, match="accountNo"):
        await client.positions()


@pytest.mark.asyncio
async def test_ssi_realtime_sends_subscription_and_normalizes_json_transport() -> None:
    sent: list[str] = []
    received: list[dict[str, object]] = []

    class Socket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def send(self, value):
            sent.append(value)

        def __aiter__(self):
            return self

        async def __anext__(self):
            if sent and len(received) == 0:
                return '{"event":"quote","symbol":"SSI"}'
            raise StopAsyncIteration

    calls = 0

    def connector(url, **kwargs):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise RuntimeError("stop after reconnect assertion")
        assert url == "wss://stream.ssi.com.vn"
        assert kwargs["additional_headers"]["Authorization"] == "Bearer token"
        return Socket()

    with pytest.raises(RuntimeError, match="stop"):
        await SsiRealtimeClient("token", max_retries=1, backoff_seconds=0).run(
            {"action": "subscribe", "topics": ["quote.SSI"]},
            lambda payload: _record(payload, received),
            connector=connector,
        )
    assert sent == ['{"action":"subscribe","topics":["quote.SSI"]}']
    assert received == [{"event": "quote", "symbol": "SSI"}]


async def _record(payload: dict[str, object], received: list[dict[str, object]]) -> None:
    received.append(payload)


@pytest.mark.asyncio
async def test_fcdata_queries_use_official_parameter_names_and_date_format() -> None:
    class RecordingClient(SsiFcDataClient):
        async def _get(self, path, *, token, params):
            self.last_params = params
            if path == self.endpoints.ohlc_path:
                return {"data": []}
            return {"path": path, "token": token, "params": params}

    client = RecordingClient("server-only-token")
    start = datetime(2026, 9, 1, 12, tzinfo=UTC)
    end = datetime(2026, 9, 12, 12, tzinfo=UTC)
    assert await client.securities_summary("ssi", start, end) == {
        "path": "/api/v3/data/securitiesSummary",
        "token": "server-only-token",
        "params": {"symbol": "SSI", "from": "2026/09/01", "to": "2026/09/12"},
    }
    assert await client.ohlc("ssi", start, end, "1D") == {"data": []}
    assert client.last_params == {
        "symbol": "SSI", "from": "2026/09/01 00:00:00", "to": "2026/09/12 19:00:00",
        "timeFrame": "1d", "pageIndex": 1, "pageSize": 1000,
    }
    with pytest.raises(ValueError, match="timeframe"):
        await client.ohlc("ssi", start, end, "2h")


@pytest.mark.asyncio
async def test_ssi_http_uses_one_direct_attempt_then_one_proxy_fallback(monkeypatch) -> None:
    attempts: list[bool] = []

    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, str]:
            return {"status": "ok"}

    class Client:
        def __init__(self, *, trust_env: bool, **_kwargs) -> None:
            self.trust_env = trust_env

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def request(self, *_args, **_kwargs):
            attempts.append(self.trust_env)
            if not self.trust_env:
                import httpx

                raise httpx.ConnectError("direct route unavailable")
            return Response()

    import httpx

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    result = await SsiFcDataClient("server-only-token")._request("GET", "/test", headers={})

    assert result == {"status": "ok"}
    assert attempts == [False, True]


@pytest.mark.asyncio
async def test_fcdata_index_queries_use_documented_parameters() -> None:
    class RecordingClient(SsiFcDataClient):
        async def _get(self, path, *, token, params):
            return {"path": path, "params": params}

    client = RecordingClient("server-only-token")
    assert await client.index_list(board="hose") == {
        "path": "/api/v3/data/indexList",
        "params": {"board": "HOSE"},
    }
    assert await client.index_summary(
        index="vnindex", trading_date=datetime(2026, 9, 12, tzinfo=UTC)
    ) == {
        "path": "/api/v3/data/indexSummary",
        "params": {"index": "VNINDEX", "tradingDate": "2026/09/12"},
    }
    with pytest.raises(ValueError, match="exactly one"):
        await client.index_summary()
    with pytest.raises(ValueError, match="exactly one"):
        await client.index_summary(index="VNINDEX", board="HOSE")


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [204, "204"])
async def test_v3_history_normalizes_initial_no_content_as_empty_bars(monkeypatch, code):
    class NoContentClient(SsiFcDataClient):
        async def _get(self, path, *, token, params):
            assert path == self.endpoints.ohlc_path
            assert params["pageIndex"] == 1
            return {"code": code, "data": None}

    date = datetime(2026, 9, 12, tzinfo=UTC)
    client = NoContentClient("server-only-token", endpoints=SsiEndpointMap())
    monkeypatch.setattr(market_api, "SsiFcDataClient", lambda _token: client)
    monkeypatch.setattr(market_api, "_fcdata_token", lambda *_args: "server-only-token")
    result = await market_api.ssi_ohlc("session", "SSI", date, date, "1d")
    assert result == {"provider": "ssi-fcdata", "ticker": "SSI", "timeframe": "1d", "bars": []}


@pytest.mark.asyncio
@pytest.mark.parametrize("first_page", [True, False])
async def test_v3_history_rejects_no_content_conflicting_with_pagination(first_page):
    class TruncatedClient(SsiFcDataClient):
        async def _get(self, path, *, token, params):
            if first_page or params["pageIndex"] == 2:
                return {"code": 204, "data": None, "pagesCount": 2}
            return {"data": [{"symbol": "SSI", "row": 1}], "pagesCount": 2}

    date = datetime(2026, 9, 12, tzinfo=UTC)
    client = TruncatedClient("server-only-token", endpoints=SsiEndpointMap())
    with pytest.raises(SsiContractError, match="data rows"):
        await client.ohlc("SSI", date, date)


@pytest.mark.asyncio
async def test_v3_history_collects_following_page_without_pages_count():
    calls = []

    class PagedClient(SsiFcDataClient):
        async def _get(self, path, *, token, params):
            calls.append(params["pageIndex"])
            if params["pageIndex"] == 1:
                return {"data": [{"symbol": "SSI", "row": i} for i in range(1000)]}
            return {"data": [{"symbol": "SSI", "row": 1000}]}

    client = PagedClient("server-only-token", endpoints=SsiEndpointMap())
    payload = await client.ohlc("SSI", datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 10, 1, tzinfo=UTC))
    assert len(payload["data"]) == 1001
    assert calls == [1, 2]


@pytest.mark.asyncio
async def test_v3_history_rejects_server_repeating_first_page():
    class RepeatingClient(SsiFcDataClient):
        async def _get(self, path, *, token, params):
            return {"data": [{"symbol": "SSI", "row": i} for i in range(1000)]}

    client = RepeatingClient("server-only-token", endpoints=SsiEndpointMap())
    with pytest.raises(SsiContractError, match="repeated"):
        await client.ohlc("SSI", datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 10, 1, tzinfo=UTC))
