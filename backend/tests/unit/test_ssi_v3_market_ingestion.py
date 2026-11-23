from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from app.contexts.identity.application.credential_vault import (
    CredentialCipher,
    ProviderService,
    SqlAlchemyCredentialVault,
    SsiCredentials,
)
from app.contexts.market.infrastructure.ssi_v3_market import (
    SsiV3MarketContractError,
    SsiV3MarketDataAdapter,
)
from app.db.models import Base
from app.workers import market as market_worker
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


class _FakeV3RestClient:
    def __init__(self, pages):
        self.endpoints = SimpleNamespace(ohlc_path="/api/v3/data/ohlc")
        self.pages = pages
        self.requests: list[dict[str, object]] = []

    async def _get(self, path, *, token, params):
        self.requests.append({"path": path, "token": token, **params})
        return self.pages[int(params["pageIndex"]) - 1]

    async def securities_by_board(self, board):
        return []

    async def securities_summary(self, *args, **kwargs):
        return {"data": []}


def _bar(symbol: str, day: str, close: int) -> dict[str, object]:
    return {
        "symbol": symbol,
        "tradingDate": day,
        "open": close - 1,
        "high": close + 1,
        "low": close - 2,
        "close": close,
        "volume": 1000,
        "value": 2000,
    }


def _ssi_daily_bar(day: str, close: int = 103) -> dict[str, object]:
    return {
        "symbol": "FPT",
        "tradingDate": day,
        "open": close - 3,
        "high": close + 2,
        "low": close - 5,
        "close": close,
        "volume": 1000,
    }


@pytest.mark.asyncio
async def test_v3_ohlc_uses_verified_query_and_collects_pages_without_pages_count() -> None:
    raw = _FakeV3RestClient(
        [
            {
                "pageIndex": 1,
                "pageSize": 2,
                "data": [_bar("FPT", "2026/10/01", 100), _bar("FPT", "2026/10/02", 101)],
            },
            {"pageIndex": 2, "pageSize": 2, "data": [_bar("FPT", "2026/10/03", 102)]},
        ]
    )
    adapter = SsiV3MarketDataAdapter("opaque-test-token", client=raw, page_size=2)

    result = await adapter.ohlc(
        "FPT",
        datetime(2026, 10, 1, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")),
        datetime(2026, 10, 3, 12, 34, 56, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")),
    )

    assert len(result["data"]) == 3
    assert result["data"][0]["timestamp"] == "2026-10-01T00:00:00+07:00"
    assert len(raw.requests) == 2
    assert raw.requests[0] == {
        "path": "/api/v3/data/ohlc",
        "token": "opaque-test-token",
        "symbol": "FPT",
        "from": "2026/10/01 00:00:00",
        "to": "2026/10/03 12:34:56",
        "timeFrame": "1d",
        "pageIndex": 1,
        "pageSize": 2,
    }


@pytest.mark.asyncio
async def test_history_collapses_exact_provider_duplicates_and_rejects_conflicts() -> None:
    class _Provider:
        def __init__(self, rows):
            self.rows = rows

        async def ohlc(self, *_args, **_kwargs):
            return {"data": self.rows}

    start = datetime(2026, 10, 1, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    end = datetime(2026, 10, 3, 12, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    available_at = datetime(2026, 10, 3, 5, tzinfo=UTC)
    repeated = _ssi_daily_bar("2026-10-02")

    bars = await market_worker._fetch_one_history(
        _Provider([repeated, dict(repeated)]), "FPT", start, end, available_at
    )
    assert len(bars) == 1
    assert bars[0].close == Decimal("103")

    with pytest.raises(market_worker.MarketWorkerDataError, match="conflicting duplicate bars"):
        await market_worker._fetch_one_history(
            _Provider([repeated, _ssi_daily_bar("2026-10-02", close=104)]),
            "FPT",
            start,
            end,
            available_at,
        )


@pytest.mark.asyncio
async def test_v3_ohlc_fails_on_symbol_mismatch_repeated_page_or_false_zero_count() -> None:
    wrong = _FakeV3RestClient([{"data": [_bar("VCB", "2026/10/02", 101)]}])
    with pytest.raises(SsiV3MarketContractError, match="different symbol"):
        await SsiV3MarketDataAdapter("token", client=wrong, page_size=2).ohlc(
            "FPT", datetime(2026, 10, 1), datetime(2026, 10, 3)
        )

    repeated = _FakeV3RestClient(
        [
            {"data": [_bar("FPT", "2026/10/02", 101)] * 2},
            {"data": [_bar("FPT", "2026/10/02", 101)] * 2},
        ]
    )
    with pytest.raises(SsiV3MarketContractError, match="repeated a page"):
        await SsiV3MarketDataAdapter("token", client=repeated, page_size=2).ohlc(
            "FPT", datetime(2026, 10, 1), datetime(2026, 10, 3)
        )

    false_zero = _FakeV3RestClient([{"pagesCount": 0, "data": [_bar("FPT", "2026/10/02", 101)]}])
    with pytest.raises(SsiV3MarketContractError, match="pagesCount=0"):
        await SsiV3MarketDataAdapter("token", client=false_zero).ohlc(
            "FPT", datetime(2026, 10, 1), datetime(2026, 10, 3)
        )


@pytest.mark.asyncio
async def test_v3_auth_uses_api_pair_without_consumer_or_signing_keys(monkeypatch) -> None:
    calls = []

    class _Auth:
        def __init__(self, endpoints):
            self.endpoints = endpoints

        async def issue_token(self, credentials, *, mapping):
            calls.append((self.endpoints.api_base_url, mapping.token_payload(credentials)))
            return {"accessToken": "opaque-test-token", "expiresAt": "2026-10-03T12:00:00Z"}

    settings = SimpleNamespace(
        ssi_live_enabled=True,
        ssi_fcdata_protocol="v3",
        ssi_fcdata_api_key="test-api-key",
        ssi_fcdata_api_secret="test-api-secret",
        ssi_fcdata_consumer_id="",
        ssi_fcdata_consumer_secret="",
        ssi_fcdata_public_key="",
        ssi_fcdata_private_key="",
        ssi_api_base_url="https://api.ssi.com.vn",
    )
    monkeypatch.setattr(market_worker, "SsiAuthClient", _Auth)

    returned_settings, token = await market_worker._issue_token(settings)

    assert returned_settings is settings
    assert token == "opaque-test-token"
    assert calls == [
        (
            "https://api.ssi.com.vn",
            {"apiKey": "test-api-key", "apiSecret": "test-api-secret"},
        )
    ]


@pytest.mark.parametrize(("provider_time", "microsecond"), [
    ("2026/10/03 10:59:59", 0),
    ("2026/10/03 10:59:59.379", 379000),
])
def test_v3_trade_keeps_provider_price_volume_and_event_availability_distinct(
    provider_time: str, microsecond: int,
) -> None:
    event = SimpleNamespace(
        topic="trade.FPT",
        received_at=datetime(2026, 10, 3, 4, 0, tzinfo=UTC),
        content={
            "s": "FPT",
            "t": provider_time,
            "p": "45.50",
            "q": 25,
            "si": "B",
            "v": 950000,
        },
    )

    parsed = market_worker._stream_v3_trade(event, {"FPT"})

    assert parsed is not None
    assert parsed[1].price == Decimal("45.50")
    assert parsed[1].volume == 950000
    assert parsed[1].event_time == datetime(2026, 10, 3, 3, 59, 59, microsecond, tzinfo=UTC)
    assert parsed[1].available_at == event.received_at
    assert parsed[1].channel == "ssi_v3_trade"


@pytest.mark.asyncio
async def test_missing_v3_credentials_reports_v3_protocol_without_fallback(
    tmp_path, monkeypatch
) -> None:
    settings = SimpleNamespace(
        ssi_fcdata_protocol="v3",
        ssi_live_enabled=True,
        ssi_fcdata_api_key="",
        ssi_fcdata_api_secret="",
    )
    monkeypatch.setattr(market_worker, "_fresh_settings", lambda: settings)

    status = await market_worker.run_market_worker(
        once=True,
        tickers=["FPT"],
        status_path=tmp_path / "ssi-status.json",
    )

    assert status is not None
    assert status["state"] == "waiting_for_configuration"
    assert status["protocol"] == "v3"
    assert status["provider"] == "ssi-fcdata-v3"
    assert status["fixture_fallback"] is False
    assert status["history_bars"] == 0


def test_otp_stream_token_requires_matching_current_credential_and_session(tmp_path) -> None:
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode("ascii")
    engine = create_engine(f"sqlite:///{tmp_path / 'market.sqlite'}")
    Base.metadata.create_all(engine)
    settings = SimpleNamespace(
        credential_encryption_key=key,
        ssi_fcdata_api_key="api-key",
        ssi_fcdata_api_secret="api-secret",
        ssi_fcdata_consumer_id="",
        ssi_fcdata_consumer_secret="",
        ssi_fcdata_public_key="",
        ssi_fcdata_private_key="",
    )
    configured = SsiCredentials("", "", "", "", "api-key", "api-secret")
    try:
        with Session(engine) as session:
            vault = SqlAlchemyCredentialVault(session, CredentialCipher(key))
            vault.save("demo-user", ProviderService.TRADING, configured)
            trading = vault.start_trading_session("demo-user")
            vault.authenticate_session(
                trading.id,
                "demo-user",
                "opaque-otp-session-token",
                expires_at=datetime.now(UTC) + timedelta(minutes=15),
            )

        session_id, access_token, refresh_token = market_worker._otp_session_secret(
            engine, settings
        )

        assert session_id == trading.id
        assert access_token == "opaque-otp-session-token"
        assert refresh_token is None

        wrong_settings = SimpleNamespace(**vars(settings))
        wrong_settings.ssi_fcdata_api_key = "other-api-key"
        assert market_worker._otp_session_secret(engine, wrong_settings) == (None, None, None)
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
