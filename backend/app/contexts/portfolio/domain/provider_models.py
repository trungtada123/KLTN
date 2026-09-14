from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True, slots=True)
class ProviderPosition:
    ticker: str
    quantity: Decimal
    average_cost: Decimal
    market_price: Decimal | None = None
    market_value: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ProviderPortfolio:
    account: str | None
    cash: Decimal
    positions: tuple[ProviderPosition, ...]
    source: str


def _value(payload: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in payload and payload[key] is not None:
            return payload[key]
    return default


def normalize_trading_portfolio(
    balance_payload: dict[str, Any], positions_payload: dict[str, Any], *, source: str
) -> ProviderPortfolio:
    """Normalize SSI payload variants behind the adapter boundary.

    Exact SSI field names must be confirmed by the official contract fixture;
    this function intentionally accepts only a small, explicit alias set.
    """
    balance_rows = _value(
        balance_payload, "data", "Data", "result", "Result", default=balance_payload
    )
    balance = balance_rows[0] if isinstance(balance_rows, list) and balance_rows else balance_rows
    if not isinstance(balance, dict):
        balance = {}
    # SSI v3 accountBalance wraps cash facts under ``equity``.  Use total
    # accountBalance as the canonical cash/equity input; withdrawable is a
    # separate provider fact and must not be substituted for total equity.
    balance_equity = _value(balance, "equity", "Equity", default=balance)
    if not isinstance(balance_equity, dict):
        balance_equity = balance
    cash = Decimal(
        str(
            _value(
                balance_equity,
                "accountBalance",
                "AccountBalance",
                "cash",
                "Cash",
                "available_cash",
                "AvailableCash",
                default="0",
            )
        )
    )
    account = _value(
        balance_equity,
        "accountNo",
        "AccountNo",
        "account",
        "Account",
        "account_no",
    )
    rows = _value(positions_payload, "data", "Data", "result", "Result", default=[])
    if isinstance(rows, dict):
        # SSI Trading's verified position response groups holdings under
        # ``data.equity``; keep the wire-specific shape at this boundary.
        if account is None:
            account = _value(rows, "accountNo", "AccountNo", "account", "Account")
        rows = _value(
            rows,
            "equity",
            "Equity",
            "positions",
            "Positions",
            "items",
            "Items",
            default=[],
        )
    positions: list[ProviderPosition] = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            ticker = str(_value(row, "ticker", "Ticker", "symbol", "Symbol", default="")).upper()
            quantity = Decimal(
                str(_value(row, "quantity", "Quantity", "volume", "Volume", default="0"))
            )
            average_cost = Decimal(
                str(
                    _value(
                        row,
                        "average_cost",
                        "AverageCost",
                        "avg_price",
                        "AvgPrice",
                        "costPrice",
                        "CostPrice",
                        default="0",
                    )
                )
            )
            if account is None:
                account = _value(row, "accountNo", "AccountNo")
            if not ticker or quantity <= 0:
                continue
            market_price_raw = _value(
                row,
                "market_price",
                "MarketPrice",
                "last_price",
                "LastPrice",
                "marketPrice",
            )
            market_value_raw = _value(
                row, "market_value", "MarketValue", "value", "Value", "marketValue"
            )
            positions.append(
                ProviderPosition(
                    ticker=ticker,
                    quantity=quantity,
                    average_cost=average_cost,
                    market_price=(
                        Decimal(str(market_price_raw)) if market_price_raw is not None else None
                    ),
                    market_value=(
                        Decimal(str(market_value_raw)) if market_value_raw is not None else None
                    ),
                )
            )
    return ProviderPortfolio(
        account=str(account) if account is not None else None,
        cash=cash,
        positions=tuple(positions),
        source=source,
    )
