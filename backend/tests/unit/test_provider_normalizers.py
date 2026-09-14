from decimal import Decimal

from app.contexts.portfolio.domain.provider_models import normalize_trading_portfolio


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
