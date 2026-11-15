"""Deterministic market-only backtesting primitives.

The simulator deliberately accepts canonical market bars and does not call an
LLM or a provider.  Strategies make decisions from information available at a
bar close and orders execute at the following bar open.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from typing import Literal

from app.contexts.market.domain.models import PriceBar

StrategyId = Literal["BKT-0", "BKT-1", "BKT-2"]


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    universe: tuple[str, ...]
    initial_cash: Decimal
    rebalance_every_sessions: int = 20
    fee_bps: Decimal = Decimal("10")
    sell_tax_bps: Decimal = Decimal("10")
    slippage_bps: Decimal = Decimal("5")
    lot_size: int = 1
    strategy_id: StrategyId = "BKT-0"
    dataset_snapshot_id: str = ""

    def __post_init__(self) -> None:
        if not self.universe or len(set(self.universe)) != len(self.universe):
            raise ValueError("universe must contain unique tickers")
        if self.initial_cash <= 0:
            raise ValueError("initial_cash must be positive")
        if self.rebalance_every_sessions <= 0:
            raise ValueError("rebalance_every_sessions must be positive")
        if self.lot_size <= 0:
            raise ValueError("lot_size must be positive")
        for name in ("fee_bps", "sell_tax_bps", "slippage_bps"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be non-negative")

    def resolved_hash(self) -> str:
        payload = {
            "universe": self.universe,
            "initial_cash": str(self.initial_cash),
            "rebalance_every_sessions": self.rebalance_every_sessions,
            "fee_bps": str(self.fee_bps),
            "sell_tax_bps": str(self.sell_tax_bps),
            "slippage_bps": str(self.slippage_bps),
            "lot_size": self.lot_size,
            "strategy_id": self.strategy_id,
            "dataset_snapshot_id": self.dataset_snapshot_id,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class BacktestTrade:
    timestamp: datetime
    ticker: str
    side: Literal["buy", "sell"]
    quantity: Decimal
    price: Decimal
    notional: Decimal
    fee: Decimal
    tax: Decimal


@dataclass(frozen=True, slots=True)
class EquityPoint:
    timestamp: datetime
    cash: Decimal
    market_value: Decimal
    equity: Decimal
    return_since_start: Decimal


@dataclass(frozen=True, slots=True)
class BacktestResult:
    strategy_id: StrategyId
    config_hash: str
    start_at: datetime
    end_at: datetime
    initial_cash: Decimal
    final_equity: Decimal
    total_return: Decimal
    max_drawdown: Decimal
    trades: tuple[BacktestTrade, ...]
    equity_curve: tuple[EquityPoint, ...]


def _quantize_lot(quantity: Decimal, lot_size: int) -> Decimal:
    lot = Decimal(lot_size)
    return (quantity / lot).to_integral_value(rounding=ROUND_DOWN) * lot


def run_equal_weight(
    bars_by_ticker: dict[str, tuple[PriceBar, ...]], config: BacktestConfig
) -> BacktestResult:
    """Run BKT-0 or BKT-1 on aligned canonical bars.

    The first bar is the initial execution bar.  For later rebalances, the
    rebalance decision is made at the previous close and executed at the next
    bar open, preventing same-bar look-ahead.
    """

    if set(bars_by_ticker) != set(config.universe):
        raise ValueError("bars must contain exactly the configured universe")
    if any(not bars_by_ticker[ticker] for ticker in config.universe):
        raise ValueError("every ticker needs at least one bar")
    timestamps = tuple(bar.timestamp for bar in bars_by_ticker[config.universe[0]])
    if len(set(timestamps)) != len(timestamps):
        raise ValueError("bars must not contain duplicate timestamps")
    for ticker in config.universe:
        bars = bars_by_ticker[ticker]
        if tuple(bar.timestamp for bar in bars) != timestamps:
            raise ValueError("all tickers must have aligned timestamps")

    cash = config.initial_cash
    positions = {ticker: Decimal("0") for ticker in config.universe}
    trades: list[BacktestTrade] = []
    equity_curve: list[EquityPoint] = []
    peak = config.initial_cash
    max_drawdown = Decimal("0")

    def execution_cost(notional: Decimal, side: Literal["buy", "sell"]) -> tuple[Decimal, Decimal]:
        fee = notional * config.fee_bps / Decimal("10000")
        tax = notional * config.sell_tax_bps / Decimal("10000") if side == "sell" else Decimal("0")
        return fee, tax

    def execute_rebalance(timestamp: datetime, index: int, targets: dict[str, Decimal]) -> None:
        nonlocal cash
        prices = {ticker: bars_by_ticker[ticker][index].open for ticker in config.universe}
        # Sell first so a rebalance cannot spend cash that is still invested.
        for ticker in config.universe:
            current_value = positions[ticker] * prices[ticker]
            desired_value = targets[ticker]
            delta = desired_value - current_value
            if delta >= 0:
                continue
            raw_qty = min(positions[ticker], (-delta) / prices[ticker])
            quantity = _quantize_lot(raw_qty, config.lot_size)
            if quantity <= 0:
                continue
            price = prices[ticker] * (Decimal("1") - config.slippage_bps / Decimal("10000"))
            notional = quantity * price
            fee, tax = execution_cost(notional, "sell")
            positions[ticker] -= quantity
            cash += notional - fee - tax
            trades.append(
                BacktestTrade(timestamp, ticker, "sell", quantity, price, notional, fee, tax)
            )
        # Then buy up to the target, limited by available cash.
        for ticker in config.universe:
            price = prices[ticker] * (Decimal("1") + config.slippage_bps / Decimal("10000"))
            current_value = positions[ticker] * prices[ticker]
            delta = target_value - current_value
            if delta <= 0 or cash <= 0:
                continue
            unit_cost = price * (Decimal("1") + config.fee_bps / Decimal("10000"))
            quantity = _quantize_lot(min(delta / unit_cost, cash / unit_cost), config.lot_size)
            if quantity <= 0:
                continue
            notional = quantity * price
            fee, tax = execution_cost(notional, "buy")
            total = notional + fee
            if total > cash:
                continue
            positions[ticker] += quantity
            cash -= total
            trades.append(
                BacktestTrade(timestamp, ticker, "buy", quantity, price, notional, fee, tax)
            )

    for index, timestamp in enumerate(timestamps):
        if index == 0 or (
            config.strategy_id in ("BKT-1", "BKT-2")
            and index % config.rebalance_every_sessions == 0
        ):
            if index == 0:
                target_value = config.initial_cash / Decimal(len(config.universe))
                targets = {ticker: target_value for ticker in config.universe}
            else:
                previous = {
                    ticker: bars_by_ticker[ticker][index - 1].close for ticker in config.universe
                }
                portfolio_value = cash + sum(
                    (positions[ticker] * previous[ticker] for ticker in config.universe),
                    Decimal("0"),
                )
                if config.strategy_id == "BKT-2":
                    selected: list[str] = []
                    for ticker in config.universe:
                        history = bars_by_ticker[ticker][:index]
                        closes = [bar.close for bar in history]
                        if len(closes) < 20:
                            continue
                        sma20 = sum(closes[-20:], Decimal("0")) / Decimal("20")
                        gains = [
                            max(closes[i] - closes[i - 1], Decimal("0"))
                            for i in range(1, len(closes))
                        ]
                        losses = [
                            max(closes[i - 1] - closes[i], Decimal("0"))
                            for i in range(1, len(closes))
                        ]
                        avg_gain = sum(gains[-14:], Decimal("0")) / Decimal("14")
                        avg_loss = sum(losses[-14:], Decimal("0")) / Decimal("14")
                        rsi14 = (
                            Decimal("100")
                            if avg_loss == 0
                            else Decimal("100")
                            - (Decimal("100") / (Decimal("1") + avg_gain / avg_loss))
                        )
                        returns = [
                            (closes[i] / closes[i - 1] - Decimal("1"))
                            for i in range(max(1, len(closes) - 20), len(closes))
                        ]
                        mean = sum(returns, Decimal("0")) / Decimal(len(returns))
                        variance = sum(
                            ((item - mean) ** 2 for item in returns), Decimal("0")
                        ) / Decimal(len(returns))
                        volatility = variance.sqrt()
                        if (
                            closes[-1] > sma20
                            and rsi14 < Decimal("70")
                            and volatility < Decimal("0.08")
                        ):
                            selected.append(ticker)
                    if not selected:
                        selected = list(config.universe)
                    target_value = portfolio_value / Decimal(len(selected))
                    targets = {
                        ticker: (target_value if ticker in selected else Decimal("0"))
                        for ticker in config.universe
                    }
                else:
                    target_value = portfolio_value / Decimal(len(config.universe))
                    targets = {ticker: target_value for ticker in config.universe}
            execute_rebalance(timestamp, index, targets)

        market_value = sum(
            (positions[ticker] * bars_by_ticker[ticker][index].close for ticker in config.universe),
            Decimal("0"),
        )
        equity = cash + market_value
        peak = max(peak, equity)
        drawdown = (equity - peak) / peak if peak else Decimal("0")
        max_drawdown = min(max_drawdown, drawdown)
        equity_curve.append(
            EquityPoint(
                timestamp,
                cash,
                market_value,
                equity,
                equity / config.initial_cash - Decimal("1"),
            )
        )

    final = equity_curve[-1]
    return BacktestResult(
        strategy_id=config.strategy_id,
        config_hash=config.resolved_hash(),
        start_at=equity_curve[0].timestamp,
        end_at=final.timestamp,
        initial_cash=config.initial_cash,
        final_equity=final.equity,
        total_return=final.equity / config.initial_cash - Decimal("1"),
        max_drawdown=max_drawdown,
        trades=tuple(trades),
        equity_curve=tuple(equity_curve),
    )
