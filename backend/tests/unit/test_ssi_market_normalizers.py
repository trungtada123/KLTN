from datetime import UTC, datetime
from decimal import Decimal

import pytest
from app.contexts.market.infrastructure.ssi_normalizers import (
    SsiPayloadError,
    normalize_daily_summary,
    normalize_master_data,
    normalize_ohlc,
    normalize_quote,
    normalize_securities_summary,
)


def test_master_data_normalizer_maps_daily_reference_prices() -> None:
    rows = normalize_master_data(
        {
            "data": [
                {
                    "symbol": "FPT",
                    "exchange": "HOSE",
                    "tradingDate": "2026/09/11",
                    "ceiling": "155000",
                    "floor": "135000",
                    "refPrice": "145000",
                }
            ]
        }
    )
    assert rows == [
        {
            "symbol": "FPT",
            "trading_date": "2026/09/11",
            "ceiling": "155000",
            "floor": "135000",
            "ref_price": "145000",
            "exchange": "HOSE",
        }
    ]


def test_normalize_daily_summary_uses_provider_neutral_names() -> None:
    rows = normalize_daily_summary(
        {
            "pageSize": 10,
            "data": [
                {
                    "symbol": "SSI",
                    "tradingDate": "2026-09-12",
                    "priceChange": "1.2",
                    "open": "30",
                }
            ],
        },
        ticker="SSI",
    )
    assert rows == [
        {
            "symbol": "SSI",
            "trading_date": "2026-09-12",
            "price_change": "1.2",
            "open": "30",
        }
    ]


def test_normalize_daily_summary_maps_ssi_total_match_to_volume() -> None:
    rows = normalize_daily_summary(
        {
            "data": [
                {"symbol": "FPT", "tradingDate": "2026/09/11", "totalMatch": "3549500"}
            ]
        },
        ticker="FPT",
    )
    assert rows[0]["volume"] == "3549500"


def test_normalizes_ssi_security_summary_and_drops_incomplete_rows() -> None:
    result = normalize_securities_summary(
        {
            "data": [
                {"symbol": "FPT", "exchange": "HOSE", "securityName": "FPT Corp"},
                {"symbol": ""},
            ]
        }
    )
    assert result == [result[0]]
    assert result[0].ticker == "FPT"
    assert result[0].company_name == "FPT Corp"


def test_normalizes_documented_plain_array_security_response() -> None:
    result = normalize_securities_summary(
        [{"symbol": "SSI", "symbolNameVi": "Chứng khoán SSI", "board": "HOSE"}]
    )
    assert result[0].ticker == "SSI"
    assert result[0].exchange == "HOSE"


def test_normalizes_ohlc_with_epoch_milliseconds() -> None:
    result = normalize_ohlc(
        {
            "data": {
                "ohlc": [
                    {
                        "time": 1_757_376_000_000,
                        "open": "100",
                        "high": "110",
                        "low": "95",
                        "close": "105",
                        "volume": "2,000",
                    }
                ]
            }
        },
        ticker="fpt",
    )
    assert result[0].ticker == "FPT"
    assert result[0].close == Decimal("105")
    assert result[0].volume == 2000


def test_normalizes_ssi_documented_ohlc_field_names() -> None:
    result = normalize_ohlc(
        {
            "data": [
                {
                    "tradingDate": "2026-09-12",
                    "openPrice": "100",
                    "highPrice": "110",
                    "lowPrice": "95",
                    "closePrice": "105",
                    "volume": "2000",
                }
            ]
        },
        ticker="SSI",
    )
    assert result[0].timestamp == datetime(2026, 9, 12, tzinfo=UTC)
    assert result[0].open == Decimal("100")
    assert result[0].close == Decimal("105")


def test_normalizes_slash_separated_trading_date() -> None:
    result = normalize_ohlc(
        {
            "data": [
                {
                    "tradingDate": "2026/09/12",
                    "openPrice": "100",
                    "highPrice": "110",
                    "lowPrice": "95",
                    "closePrice": "105",
                    "volume": "1000",
                }
            ]
        },
        ticker="SSI",
    )
    assert result[0].timestamp == datetime(2026, 9, 12, tzinfo=UTC)


def test_normalizes_realtime_quote_and_preserves_available_at() -> None:
    available = datetime(2026, 9, 12, 2, 0, tzinfo=UTC)
    result = normalize_quote(
        {
            "data": [
                {
                    "symbol": "VCB",
                    "matchPrice": "90.5",
                    "matchQuantity": 12,
                    "eventTime": "2026-09-12T01:59:00Z",
                }
            ]
        },
        available_at=available,
        channel="ssi-stream",
    )
    assert result[0].price == Decimal("90.5")
    assert result[0].available_at == available
    assert result[0].channel == "ssi-stream"


def test_rejects_malformed_ohlc_instead_of_persisting_partial_data() -> None:
    with pytest.raises(SsiPayloadError, match="missing high"):
        normalize_ohlc(
            {"data": [{"time": "2026-09-12T01:00:00Z", "open": 1, "low": 1, "close": 1}]},
            ticker="FPT",
        )


def test_rejects_empty_ohlc_payload_instead_of_returning_fake_data() -> None:
    with pytest.raises(SsiPayloadError, match="no rows"):
        normalize_ohlc({"data": {"ohlc": []}}, ticker="FPT")
