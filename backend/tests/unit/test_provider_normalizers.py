from decimal import Decimal

import pytest
from app.contexts.portfolio.application.live_service import enrich_provider_portfolio
from app.contexts.portfolio.domain.provider_models import (
    normalize_ppmmr,
    normalize_trading_portfolio,
)


def test_normalizes_explicit_provider_aliases_without_copying_raw_payload() -> None:
    portfolio = normalize_trading_portfolio(
        {"Data": [{"Account": "001", "accountBalance": "1000000"}]},
        {"Data": [{"Symbol": "FPT", "Quantity": "10", "costPrice": "100", "LastPrice": "110"}]},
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
    assert portfolio.positions[0].provider_market_value is None


def test_complete_arithmetic_does_not_claim_verified_ssi_units() -> None:
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "0", "totalDebt": "0"}},
        {"equity": [{"accountNo": "001", "symbol": "FPT", "quantity": "2", "costPrice": "90"}]},
        source="ssi-trading",
    )
    overview = enrich_provider_portfolio(
        portfolio, None, price_overrides={"FPT": Decimal("100")}, allow_market_fallback=False
    )
    assert overview["valuation_complete"] is True
    assert overview["pnl_complete"] is True
    assert overview["market_value"] == Decimal("200")
    assert overview["valuation_kind"] == "application_estimate"
    assert overview["valuation_units_status"] == "unverified"
    assert "market_price_and_cost_price_share_scale" in overview["valuation_assumptions"]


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


def test_does_not_guess_account_specific_quantity_or_cost_aliases() -> None:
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
    assert portfolio.positions[0].quantity is None
    assert portfolio.positions[0].average_cost is None
    assert portfolio.positions[0].market_price == Decimal("90000")
    assert portfolio.positions[0].provider_market_value == Decimal("11250000")


def test_preserves_primary_zero_and_reports_conflicts_with_ppmmr() -> None:
    portfolio = normalize_trading_portfolio(
        {
            "equity": {
                "accountNo": "001",
                "accountBalance": "0",
                "totalDebt": "0",
                "totalEquity": "0",
            }
        },
        {"data": {"equity": []}},
        source="ssi-trading",
        ppmmr_payload={
            "equity": {
                "accountNo": "001",
                "accountBalance": "500",
                "totalDebt": "900",
                "totalEquity": "800",
                "lmv": "700",
                "liability": "1200",
            }
        },
    )
    assert portfolio.cash == Decimal("0")
    assert portfolio.total_debt == Decimal("0")
    assert portfolio.total_equity == Decimal("0")
    assert portfolio.ppmmr["accountBalance"] == Decimal("500")
    assert portfolio.ppmmr["totalDebt"] == Decimal("900")
    assert portfolio.ppmmr["liability"] == Decimal("1200")
    assert "source_conflict:cash:accountBalance_vs_ppmmrAccount" in portfolio.warnings
    assert "source_conflict:total_debt:accountBalance_vs_ppmmrAccount" in portfolio.warnings
    assert portfolio.field_provenance["cash"] == "accountBalance.accountBalance"


def test_missing_cash_stays_unknown_without_a_documented_fallback() -> None:
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "withdrawable": "250"}},
        {"data": {"equity": []}},
        source="ssi-trading",
    )
    assert portfolio.cash is None
    assert portfolio.account_balance_available is False
    assert "missing_or_invalid_field:cash" in portfolio.warnings


def test_invalid_nonfinite_and_grouped_numbers_are_not_parsed_as_money() -> None:
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "NaN", "totalDebt": "1,000"}},
        {
            "data": {
                "equity": [
                    {
                        "accountNo": "001",
                        "symbol": "FPT",
                        "quantity": "Infinity",
                        "costPrice": "100",
                    },
                ]
            }
        },
        source="ssi-trading",
    )
    assert portfolio.cash is None
    assert portfolio.total_debt is None
    assert portfolio.positions[0].quantity is None
    assert any(warning.startswith("invalid_decimal:cash:") for warning in portfolio.warnings)
    assert any(warning.startswith("invalid_decimal:total_debt:") for warning in portfolio.warnings)
    assert "invalid_decimal:FPT.quantity" in portfolio.positions[0].warnings


def test_rejects_source_account_identity_mismatch_without_echoing_identifiers() -> None:
    with pytest.raises(ValueError, match="identities do not match") as error:
        normalize_trading_portfolio(
            {"equity": {"accountNo": "001", "accountBalance": "1000"}},
            {
                "data": {
                    "equity": [
                        {"accountNo": "002", "symbol": "FPT", "quantity": "1", "costPrice": "100"},
                    ]
                }
            },
            source="ssi-trading",
            ppmmr_payload={"equity": {"accountNo": "001", "lmv": "100"}},
        )
    assert "001" not in str(error.value)
    assert "002" not in str(error.value)


def test_equity_weights_ignore_cash_and_debt_and_keep_hhi_bounded() -> None:
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "100", "totalDebt": "300"}},
        {
            "data": {
                "equity": [
                    {"accountNo": "001", "symbol": "FPT", "quantity": "3", "costPrice": "80"},
                    {"accountNo": "001", "symbol": "VCB", "quantity": "2", "costPrice": "80"},
                ]
            }
        },
        source="ssi-trading",
    )
    overview = enrich_provider_portfolio(
        portfolio,
        object(),
        price_overrides={"FPT": Decimal("100"), "VCB": Decimal("100")},
        allow_market_fallback=False,
    )
    rows = {row["ticker"]: row for row in overview["holdings"]}
    assert overview["market_value"] == Decimal("500")
    assert overview["calculated_net_value"] == Decimal("300")
    assert overview["total_value"] == Decimal("300")
    assert overview["total_value_source"] == "calculated-net-value"
    assert overview["weight_basis"] == "priced_equity_positions"
    assert rows["FPT"]["weight"] == Decimal("0.6")
    assert rows["VCB"]["weight"] == Decimal("0.4")
    assert overview["hhi"] == Decimal("0.52")
    assert Decimal("0") <= overview["hhi"] <= Decimal("1")


def test_duplicate_ticker_rows_are_not_summed_or_assumed_to_be_lots() -> None:
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "0", "totalDebt": "0"}},
        {
            "data": {
                "equity": [
                    {"accountNo": "001", "symbol": "FPT", "quantity": "10", "costPrice": "100"},
                    {"accountNo": "001", "symbol": "FPT", "quantity": "10", "costPrice": "100"},
                ]
            }
        },
        source="ssi-trading",
    )
    overview = enrich_provider_portfolio(
        portfolio, object(), price_overrides={"FPT": Decimal("110")}, allow_market_fallback=False
    )
    assert len(overview["holdings"]) == 1
    assert overview["holdings"][0]["quantity"] == Decimal("10")
    assert overview["market_value"] == Decimal("1100")
    assert "duplicate_identical_position_row_deduplicated" in overview["warnings"]


def test_conflicting_duplicate_ticker_rows_fail_closed_instead_of_inflating_quantity() -> None:
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "0", "totalDebt": "0"}},
        {
            "data": {
                "equity": [
                    {"accountNo": "001", "symbol": "FPT", "quantity": "10", "costPrice": "100"},
                    {"accountNo": "001", "symbol": "FPT", "quantity": "20", "costPrice": "90"},
                ]
            }
        },
        source="ssi-trading",
    )
    with pytest.raises(ValueError, match="conflicting duplicate ticker"):
        enrich_provider_portfolio(
            portfolio,
            object(),
            price_overrides={"FPT": Decimal("110")},
            allow_market_fallback=False,
        )


def test_empty_positions_have_zero_market_value_but_no_stock_hhi() -> None:
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "0", "totalDebt": "0"}},
        {"data": {"equity": []}},
        source="ssi-trading",
    )
    overview = enrich_provider_portfolio(portfolio, object(), allow_market_fallback=False)
    assert overview["valuation_complete"] is True
    assert overview["pnl_complete"] is True
    assert overview["market_value"] == Decimal("0")
    assert overview["unrealized_pnl"] == Decimal("0")
    assert overview["hhi"] is None
    assert "allocation_undefined_no_equity_positions" in overview["warnings"]


def test_zero_quantity_needs_no_price_or_cost_to_establish_zero_exposure() -> None:
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "0", "totalDebt": "0"}},
        {
            "data": {
                "equity": [
                    {"accountNo": "001", "symbol": "FPT", "quantity": "0"},
                ]
            }
        },
        source="ssi-trading",
    )
    overview = enrich_provider_portfolio(portfolio, object(), allow_market_fallback=False)
    row = overview["holdings"][0]
    assert row["market_price"] is None
    assert row["average_cost"] is None
    assert row["market_value"] == Decimal("0")
    assert row["unrealized_pnl"] == Decimal("0")
    assert overview["market_value"] == Decimal("0")
    assert overview["unrealized_pnl"] == Decimal("0")
    assert overview["valuation_complete"] is True
    assert overview["pnl_complete"] is True


def test_literal_zero_total_equity_is_not_replaced_by_a_positive_calculated_net() -> None:
    portfolio = normalize_trading_portfolio(
        {
            "equity": {
                "accountNo": "001",
                "accountBalance": "1000",
                "totalDebt": "0",
                "totalEquity": "0",
            }
        },
        {"data": {"equity": []}},
        source="ssi-trading",
        ppmmr_payload={"equity": {"accountNo": "001", "totalEquity": "500"}},
    )
    overview = enrich_provider_portfolio(portfolio, object(), allow_market_fallback=False)
    assert overview["calculated_net_value"] == Decimal("1000")
    assert overview["total_value"] == Decimal("0")
    assert overview["total_value_source"] == "ssi-account-balance-total-equity"
    assert overview["field_provenance"]["total_value"] == "accountBalance.totalEquity"


def test_negative_cost_is_unknown_but_explicit_zero_cost_is_preserved() -> None:
    negative = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "0"}},
        {
            "data": {
                "equity": [
                    {"accountNo": "001", "symbol": "FPT", "quantity": "1", "costPrice": "-5"},
                ]
            }
        },
        source="ssi-trading",
    )
    zero = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "0"}},
        {
            "data": {
                "equity": [
                    {"accountNo": "001", "symbol": "FPT", "quantity": "1", "costPrice": "0"},
                ]
            }
        },
        source="ssi-trading",
    )
    assert negative.positions[0].average_cost is None
    assert "invalid_negative_cost:FPT" in negative.positions[0].warnings
    assert zero.positions[0].average_cost == Decimal("0")


def test_malformed_position_row_makes_the_valuation_incomplete() -> None:
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": "001", "accountBalance": "0"}},
        {
            "data": {
                "equity": [
                    {"accountNo": "001", "symbol": "FPT", "quantity": "1", "costPrice": "10"},
                    None,
                ]
            }
        },
        source="ssi-trading",
    )
    overview = enrich_provider_portfolio(
        portfolio, object(), price_overrides={"FPT": Decimal("11")}, allow_market_fallback=False
    )
    assert overview["valuation_complete"] is False
    assert overview["market_value"] is None
    assert overview["priced_market_value"] == Decimal("11")
    assert "position_row_unrecognized" in overview["warnings"]
