from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from app.contexts.portfolio.domain.models import (
    PortfolioSnapshot,
    PortfolioTransaction,
    calculate_snapshot,
)


class PortfolioService:
    def __init__(self, transactions: list[PortfolioTransaction]) -> None:
        self.transactions = transactions

    def snapshot(
        self, prices: dict[str, Decimal], as_of: datetime | None = None
    ) -> PortfolioSnapshot:
        return calculate_snapshot(self.transactions, prices, as_of=as_of)
