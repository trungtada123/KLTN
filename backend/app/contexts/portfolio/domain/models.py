from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum


class TransactionType(StrEnum):
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    BUY = "buy"
    SELL = "sell"
    DIVIDEND = "dividend"
    FEE = "fee"


@dataclass(frozen=True, slots=True)
class PortfolioTransaction:
    id: str
    occurred_at: datetime
    type: TransactionType
    cash_amount: Decimal = Decimal("0")
    ticker: str | None = None
    quantity: Decimal = Decimal("0")
    unit_price: Decimal = Decimal("0")
    fee: Decimal = Decimal("0")
    external_id: str | None = None

    def __post_init__(self) -> None:
        if self.cash_amount < 0 or self.quantity < 0 or self.unit_price < 0 or self.fee < 0:
            raise ValueError("portfolio amounts must be non-negative")
        if self.type in (TransactionType.BUY, TransactionType.SELL):
            if not self.ticker or self.quantity <= 0 or self.unit_price <= 0:
                raise ValueError("trade transactions require ticker, quantity and unit_price")
        elif (
            self.type
            in (
                TransactionType.DEPOSIT,
                TransactionType.WITHDRAWAL,
                TransactionType.DIVIDEND,
                TransactionType.FEE,
            )
            and self.cash_amount <= 0
        ):
            raise ValueError("cash transactions require a positive cash_amount")


@dataclass(frozen=True, slots=True)
class Holding:
    ticker: str
    quantity: Decimal
    average_cost: Decimal
    market_price: Decimal
    market_value: Decimal
    unrealized_pnl: Decimal
    weight: Decimal


@dataclass(frozen=True, slots=True)
class PortfolioSnapshot:
    as_of: datetime
    cash: Decimal
    market_value: Decimal
    total_value: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    hhi: Decimal
    holdings: tuple[Holding, ...]


@dataclass(slots=True)
class _Position:
    quantity: Decimal = Decimal("0")
    cost: Decimal = Decimal("0")

    @property
    def average_cost(self) -> Decimal:
        return self.cost / self.quantity if self.quantity else Decimal("0")


def calculate_snapshot(
    transactions: list[PortfolioTransaction],
    prices: dict[str, Decimal],
    *,
    as_of: datetime | None = None,
) -> PortfolioSnapshot:
    positions: dict[str, _Position] = {}
    cash = Decimal("0")
    realized = Decimal("0")
    ordered = sorted(
        (tx for tx in transactions if as_of is None or tx.occurred_at <= as_of),
        key=lambda tx: (tx.occurred_at, tx.id),
    )
    snapshot_time = as_of or (ordered[-1].occurred_at if ordered else datetime.min)
    for tx in ordered:
        if tx.type is TransactionType.DEPOSIT:
            cash += tx.cash_amount
        elif tx.type is TransactionType.WITHDRAWAL:
            cash -= tx.cash_amount
        elif tx.type is TransactionType.DIVIDEND:
            cash += tx.cash_amount
        elif tx.type is TransactionType.FEE:
            cash -= tx.cash_amount
        elif tx.type is TransactionType.BUY:
            position = positions.setdefault(tx.ticker or "", _Position())
            total_cost = tx.quantity * tx.unit_price + tx.fee
            position.quantity += tx.quantity
            position.cost += total_cost
            cash -= total_cost
        elif tx.type is TransactionType.SELL:
            position = positions.setdefault(tx.ticker or "", _Position())
            if tx.quantity > position.quantity:
                raise ValueError(f"cannot sell more {tx.ticker} than held")
            average_cost = position.average_cost
            proceeds = tx.quantity * tx.unit_price - tx.fee
            realized += proceeds - average_cost * tx.quantity
            position.quantity -= tx.quantity
            position.cost -= average_cost * tx.quantity
            cash += proceeds

    market_value = Decimal("0")
    holdings: list[Holding] = []
    for ticker, position in positions.items():
        if position.quantity <= 0:
            continue
        price = prices.get(ticker)
        if price is None or price <= 0:
            raise ValueError(f"missing market price for {ticker}")
        value = position.quantity * price
        market_value += value
        holdings.append(
            Holding(
                ticker,
                position.quantity,
                position.average_cost,
                price,
                value,
                value - position.cost,
                Decimal("0"),
            )
        )
    total_value = cash + market_value
    weights = tuple(
        holding.market_value / total_value if total_value else Decimal("0") for holding in holdings
    )
    normalized = tuple(
        Holding(
            holding.ticker,
            holding.quantity,
            holding.average_cost,
            holding.market_price,
            holding.market_value,
            holding.unrealized_pnl,
            weight,
        )
        for holding, weight in zip(holdings, weights, strict=True)
    )
    hhi = sum((weight * weight for weight in weights), Decimal("0"))
    unrealized = sum((holding.unrealized_pnl for holding in normalized), Decimal("0"))
    return PortfolioSnapshot(
        snapshot_time,
        cash,
        market_value,
        total_value,
        realized,
        unrealized,
        hhi,
        normalized,
    )
