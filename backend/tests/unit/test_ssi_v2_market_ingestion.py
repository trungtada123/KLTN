from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from app.contexts.market.domain.models import PriceBar
from app.contexts.market.infrastructure.ssi_v2_client import (
    SsiV2ContractError,
    SsiV2FcDataClient,
)
from app.db.models import Base, InstrumentRecord
from app.workers import market as market_worker
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session


@pytest.mark.asyncio
async def test_v2_client_uses_consumer_auth_and_maps_official_daily_summary() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/AccessToken"):
            return httpx.Response(200, json={"data": {"accessToken": "safe-test-token"}})
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "Symbol": "FPT",
                        "TradingDate": "02/10/2026",
                        "OpenPrice": 100,
                        "HighestPrice": 105,
                        "LowestPrice": 99,
                        "ClosePrice": 103,
                        "TotalMatchVol": 123456,
                    }
                ],
                "totalRecord": 1,
            },
        )

    transport = httpx.MockTransport(handler)
    token = await SsiV2FcDataClient.issue_token(
        "consumer-id", "consumer-secret", transport=transport
    )
    client = SsiV2FcDataClient(token["data"]["accessToken"], transport=transport)
    response = await client.securities_summary(
        "FPT",
        datetime(2026, 10, 1, tzinfo=UTC),
        datetime(2026, 10, 3, tzinfo=UTC),
        page_size=1000,
    )

    assert requests[0].method == "POST"
    assert (
        requests[0].read().decode()
        == '{"consumerID":"consumer-id","consumerSecret":"consumer-secret"}'
    )
    assert response["data"][0] == {
        "symbol": "FPT",
        "tradingDate": "2026-10-02",
        "open": "100",
        "high": "105",
        "low": "99",
        "close": "103",
        "volume": "123456",
    }
    assert requests[1].headers["Authorization"] == "Bearer safe-test-token"
    assert requests[1].url.params["symbol"] == "FPT"


@pytest.mark.asyncio
async def test_v2_client_rejects_wrong_symbol_and_out_of_range_rows() -> None:
    async def wrong_symbol(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"Symbol": "VCB", "TradingDate": "02/10/2026"}]})

    client = SsiV2FcDataClient("token", transport=httpx.MockTransport(wrong_symbol))
    with pytest.raises(SsiV2ContractError, match="different symbol"):
        await client.securities_summary("FPT", datetime(2026, 10, 1), datetime(2026, 10, 3))

    async def out_of_range(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"Symbol": "FPT", "TradingDate": "04/10/2026"}]})

    client = SsiV2FcDataClient("token", transport=httpx.MockTransport(out_of_range))
    with pytest.raises(SsiV2ContractError, match="outside the requested date range"):
        await client.securities_summary("FPT", datetime(2026, 10, 1), datetime(2026, 10, 3))


def test_trade_volume_is_daily_cumulative_and_not_single_execution_size() -> None:
    event = SimpleNamespace(
        data_type="X-TRADE",
        received_at=datetime(2026, 10, 2, 4, 0, tzinfo=UTC),
        content={
            "RType": "X-TRADE",
            "Symbol": "FPT",
            "TradingDate": "02/10/2026",
            "Time": "10:59:59",
            "LastPrice": "103.5",
            "LastVol": "25",
            "TotalVol": "950000",
        },
    )

    parsed = market_worker._stream_trade(event, {"FPT"})

    assert parsed is not None
    assert parsed[1].volume == 950000
    assert parsed[1].price == Decimal("103.5")
    assert parsed[1].event_time == datetime(2026, 10, 2, 3, 59, 59, tzinfo=UTC)
    assert parsed[1].channel == "signalr_x_trade"


@pytest.mark.parametrize("total_volume", ["NaN", "Infinity", "3.5", "-1"])
def test_trade_rejects_invalid_cumulative_volume(total_volume: str) -> None:
    event = SimpleNamespace(
        data_type="X-TRADE",
        received_at=datetime(2026, 10, 2, 4, 0, tzinfo=UTC),
        content={
            "RType": "X-TRADE",
            "Symbol": "FPT",
            "TradingDate": "02/10/2026",
            "Time": "10:59:59",
            "LastPrice": "103.5",
            "LastVol": "25",
            "TotalVol": total_volume,
        },
    )

    with pytest.raises(ValueError, match="volumes"):
        market_worker._stream_trade(event, {"FPT"})


def test_sqlite_timestamp_comparison_normalizes_timezone() -> None:
    local = datetime(2026, 10, 2, 10, 0, tzinfo=timezone(timedelta(hours=7)))
    sqlite_value = datetime(2026, 10, 2, 10, 0)
    assert market_worker._timestamp_key(local) == market_worker._timestamp_key(sqlite_value)


def test_history_persistence_is_idempotent_with_sqlite_naive_timestamps() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    timestamp = datetime(2026, 10, 2, 10, 0, tzinfo=timezone(timedelta(hours=7)))
    retrieved_at = datetime(2026, 10, 3, 1, 0, tzinfo=UTC)
    bar = PriceBar(
        ticker="FPT",
        timestamp=timestamp,
        open=Decimal("100"),
        high=Decimal("105"),
        low=Decimal("99"),
        close=Decimal("103"),
        volume=1000,
        available_at=retrieved_at,
    )
    try:
        with Session(engine, autoflush=False, expire_on_commit=False) as session:
            session.add(
                InstrumentRecord(
                    id="instrument-fpt",
                    ticker="FPT",
                    exchange="HOSE",
                    company_name="FPT",
                    sector="Unclassified",
                    currency="VND",
                    active=True,
                )
            )
            session.commit()
            first = market_worker._persist_history(
                session,
                histories={"FPT": [bar, bar]},
                tickers=("FPT",),
                history_days=30,
                retrieved_at=retrieved_at,
                failed_tickers={},
            )
            second = market_worker._persist_history(
                session,
                histories={"FPT": [bar]},
                tickers=("FPT",),
                history_days=30,
                retrieved_at=retrieved_at,
                failed_tickers={},
            )
            assert first["bars_inserted"] == 1
            assert first["features_inserted"] == 1
            assert second["bars_inserted"] == 0
            assert second["features_inserted"] == 0
            from app.db.models import PriceBarRecord

            assert session.scalar(select(func.count()).select_from(PriceBarRecord)) == 1
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.mark.asyncio
async def test_worker_one_shot_waits_without_credentials_and_writes_no_secrets(
    tmp_path, monkeypatch
) -> None:
    settings = SimpleNamespace(
        ssi_fcdata_protocol="v2",
        ssi_live_enabled=True,
        ssi_fcdata_consumer_id="",
        ssi_fcdata_consumer_secret="must-not-appear-in-status",
    )
    monkeypatch.setattr(market_worker, "_fresh_settings", lambda: settings)
    status_path = tmp_path / "ssi-status.json"

    status = await market_worker.run_market_worker(
        once=True, tickers=["FPT"], status_path=status_path
    )

    assert status is not None
    assert status["state"] == "waiting_for_configuration"
    assert "must-not-appear-in-status" not in status_path.read_text(encoding="utf-8")
