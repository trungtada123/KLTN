from decimal import Decimal

import pytest

from app.contexts.portfolio.application.live_service import enrich_provider_portfolio
from app.contexts.portfolio.domain.provider_models import normalize_ppmmr, normalize_trading_portfolio


def test_normalizes_explicit_provider_aliases_without_copying_raw_payload() -> None:
    portfolio = normalize_trading_portfolio(
        {"Data": [{"Account": "001", "AvailableCash": "1000000"}]},
        {"Data": [{"Symbol": "FPT", "Quantity": "10", "AvgPrice": "100", "LastPrice": "110"}]},
        source="ssi-trading",
    )
    assert portfolio.account == "001"
    assert portfolio.cash == Decimal("1000000")
    assert portfolio.positions[0].ticker == "FPT"
    assert portfolio.positions[0].quantity == Decimal("10")


def test_normalizes_verified_ssi_equity_shape() -> None:
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "2500000", "withdrawable": "1800000"}},
        {
            "data": {
                "equity": [
                    {
                        "accountNo": "001",
                        "symbol": "FPT",
                        "quantity": "12",
                        "costPrice": "101.5",
                    }
                ]
            }
        },
        source="ssi-trading",
    )

    assert portfolio.account == "001"
    assert portfolio.cash == Decimal("2500000")
    assert portfolio.positions[0].average_cost == Decimal("101.5")
    assert portfolio.positions[0].market_value is None


def test_normalizes_ssi_account_balance_equity_shape() -> None:
    portfolio = normalize_trading_portfolio(
        {
            "equity": {
                "accountNo": "001",
                "accountBalance": "125000000",
                "withdrawable": "90000000",
                "totalDebt": "25000000",
            }
        },
        {"data": {"equity": []}},
        source="ssi-trading",
    )
    assert portfolio.account == "001"
    assert portfolio.cash == Decimal("125000000")
    assert portfolio.positions == ()
    assert portfolio.positions_available is True


def test_rejects_position_payload_without_a_recognized_collection() -> None:
    with pytest.raises(ValueError, match="position collection"):
        normalize_trading_portfolio(
            {"equity": {"accountNo": "001", "accountBalance": "1000"}},
            {"data": {"unexpected": "shape"}},
            source="ssi-trading",
        )


def test_rejects_balance_payload_without_account_fields() -> None:
    with pytest.raises(ValueError, match="account balance fields"):
        normalize_trading_portfolio(
            {"data": {"unexpected": "shape"}},
            {"data": {"equity": []}},
            source="ssi-trading",
        )


def test_missing_live_price_does_not_create_a_fake_zero_pnl() -> None:
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "1000"}},
        {
            "data": {
                "equity": [
                    {"accountNo": "001", "symbol": "FPT", "quantity": "10", "costPrice": "100"}
                ]
            }
        },
        source="ssi-trading",
    )
    overview = enrich_provider_portfolio(
        portfolio,
        object(),  # market provider is deliberately unused in strict live mode
        allow_market_fallback=False,
    )
    assert overview["holdings"][0]["market_price"] is None
    assert overview["holdings"][0]["unrealized_pnl"] is None


def test_ppmmr_maps_complete_documented_shape_and_preserves_missing_vs_zero() -> None:
    result = normalize_ppmmr(
        {
            "data": {
                "equity": {
                    "accountNo": "001",
                    "totalAssets": "151243980",
                    "purchasingPower": "4264875",
                    "marginCall": 0,
                }
            }
        }
    )
    assert result["accountNo"] == "001"
    assert result["totalAssets"] == Decimal("151243980")
    assert result["purchasingPower"] == Decimal("4264875")
    assert result["marginCall"] == Decimal("0")
    assert result["forceLMV"] is None
    assert result["collateralNonSSI"] is None
    assert normalize_ppmmr({"data": {"unexpected": "shape"}}) == {}


def test_normalizes_account_specific_position_list_wrapper() -> None:
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "1000"}},
        {
            "data": {
                "positionList": [
                    {
                        "securityCode": "VCB",
                        "totalQty": "125",
                        "buyPrice": "88000",
                        "lastTradedPrice": "90000",
                        "totalValue": "11250000",
                    }
                ]
            }
        },
        source="ssi-trading",
    )
    assert portfolio.positions[0].ticker == "VCB"
    assert portfolio.positions[0].quantity == Decimal("125")
    assert portfolio.positions[0].market_price == Decimal("90000")
    assert portfolio.positions[0].market_value == Decimal("11250000")
