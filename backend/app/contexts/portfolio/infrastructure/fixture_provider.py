from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.contexts.portfolio.domain.models import PortfolioTransaction, TransactionType


class FixturePortfolioProvider:
    provider_name = "fixture"

    def transactions(self) -> list[PortfolioTransaction]:
        as_of = datetime(2026, 9, 9, 8, tzinfo=UTC)
        return [
            PortfolioTransaction(
                "deposit-1",
                as_of - timedelta(days=90),
                TransactionType.DEPOSIT,
                cash_amount=Decimal("500000000"),
            ),
            PortfolioTransaction(
                "buy-fpt",
                as_of - timedelta(days=65),
                TransactionType.BUY,
                ticker="FPT",
                quantity=Decimal("1000"),
                unit_price=Decimal("118000"),
                fee=Decimal("118000"),
            ),
            PortfolioTransaction(
                "buy-vcb",
                as_of - timedelta(days=40),
                TransactionType.BUY,
                ticker="VCB",
                quantity=Decimal("500"),
                unit_price=Decimal("92000"),
                fee=Decimal("46000"),
            ),
            PortfolioTransaction(
                "dividend-1",
                as_of - timedelta(days=10),
                TransactionType.DIVIDEND,
                cash_amount=Decimal("3500000"),
            ),
        ]
