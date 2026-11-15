from datetime import UTC, datetime
from decimal import Decimal

import pytest
from app.contexts.market.application.service import MarketService
from app.contexts.market.infrastructure.fixture_provider import UNIVERSE, FixtureMarketDataProvider
from app.contexts.portfolio.domain.models import (
    PortfolioTransaction,
    TransactionType,
    calculate_snapshot,
)


def test_fixture_universe_has_fifty_unique_tickers_and_deterministic_history() -> None:
    provider = FixtureMarketDataProvider()
    assert len(UNIVERSE) == 50
    assert len({row[0] for row in UNIVERSE}) == 50
    first = provider.history("FPT")
    second = provider.history("FPT")
    assert first == second
    assert len(first) >= 200


def test_market_service_returns_extended_indicators_and_fundamentals() -> None:
    detail = MarketService(FixtureMarketDataProvider()).detail("fpt")
    technicals = detail["technicals"]
    assert technicals.sma200 is not None
    assert technicals.rsi14 is not None
    assert detail["fundamentals"].ticker == "FPT"


def test_portfolio_snapshot_is_derived_from_ledger() -> None:
    as_of = datetime(2026, 9, 9, tzinfo=UTC)
    transactions = [
        PortfolioTransaction("d", as_of, TransactionType.DEPOSIT, cash_amount=Decimal("100000")),
        PortfolioTransaction(
            "b", as_of, TransactionType.BUY, ticker="FPT", quantity=Decimal("2"),
            unit_price=Decimal("20000"), fee=Decimal("100"),
        ),
        PortfolioTransaction(
            "s", as_of, TransactionType.SELL, ticker="FPT", quantity=Decimal("1"),
            unit_price=Decimal("25000"), fee=Decimal("50"),
        ),
    ]
    snapshot = calculate_snapshot(transactions, {"FPT": Decimal("30000")}, as_of=as_of)
    assert snapshot.cash == Decimal("84850")
    assert snapshot.holdings[0].quantity == Decimal("1")
    assert snapshot.realized_pnl == Decimal("4900")
    assert snapshot.unrealized_pnl == Decimal("9950")
    assert sum((holding.weight for holding in snapshot.holdings), Decimal("0")) < 1


def test_portfolio_rejects_over_sell() -> None:
    now = datetime(2026, 9, 9, tzinfo=UTC)
    tx = [
        PortfolioTransaction("d", now, TransactionType.DEPOSIT, cash_amount=Decimal("100000")),
        PortfolioTransaction(
            "s", now, TransactionType.SELL, ticker="FPT", quantity=Decimal("1"),
            unit_price=Decimal("10000"),
        ),
    ]
    with pytest.raises(ValueError, match="cannot sell"):
        calculate_snapshot(tx, {"FPT": Decimal("10000")}, as_of=now)
