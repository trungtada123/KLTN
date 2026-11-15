from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from app.contexts.backtesting.domain import BacktestConfig, run_equal_weight
from app.contexts.market.domain.models import PriceBar


def _bars(ticker: str, closes: list[int]) -> tuple[PriceBar, ...]:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    return tuple(
        PriceBar(
            ticker=ticker,
            timestamp=start + timedelta(days=index),
            open=Decimal(str(close)),
            high=Decimal(str(close + 1)),
            low=Decimal(str(close - 1)),
            close=Decimal(str(close)),
            volume=100,
            available_at=start + timedelta(days=index),
        )
        for index, close in enumerate(closes)
    )


def test_bkt0_is_reproducible_and_uses_next_bar_execution_model() -> None:
    bars = {"AAA": _bars("AAA", [100, 110, 120]), "BBB": _bars("BBB", [100, 90, 80])}
    config = BacktestConfig(
        universe=("AAA", "BBB"),
        initial_cash=Decimal("100000"),
        fee_bps=Decimal("0"),
        sell_tax_bps=Decimal("0"),
        slippage_bps=Decimal("0"),
        strategy_id="BKT-0",
        dataset_snapshot_id="fixture-v1",
    )
    first = run_equal_weight(bars, config)
    second = run_equal_weight(bars, config)
    assert first == second
    assert first.config_hash == config.resolved_hash()
    assert first.total_return == Decimal("0")
    assert len(first.equity_curve) == 3


def test_bkt1_rebalances_and_costs_reduce_equity() -> None:
    bars = {"AAA": _bars("AAA", [100, 120, 140]), "BBB": _bars("BBB", [100, 80, 60])}
    config = BacktestConfig(
        universe=("AAA", "BBB"),
        initial_cash=Decimal("100000"),
        rebalance_every_sessions=1,
        fee_bps=Decimal("100"),
        sell_tax_bps=Decimal("50"),
        slippage_bps=Decimal("100"),
        strategy_id="BKT-1",
    )
    result = run_equal_weight(bars, config)
    assert result.strategy_id == "BKT-1"
    assert result.trades
    assert result.final_equity < Decimal("100000")


def test_backtest_rejects_unaligned_bars() -> None:
    bars = {"AAA": _bars("AAA", [100, 110]), "BBB": _bars("BBB", [100])}
    config = BacktestConfig(universe=("AAA", "BBB"), initial_cash=Decimal("100"))
    with pytest.raises(ValueError, match="aligned"):
        run_equal_weight(bars, config)


def test_bkt2_uses_market_signals_and_remains_reproducible() -> None:
    # AAA trends upward with low volatility; BBB trends downward. With 20
    # completed bars, the decision can only affect execution at the next open.
    bars = {
        "AAA": _bars("AAA", [100 + index for index in range(30)]),
        "BBB": _bars("BBB", [140 - index for index in range(30)]),
    }
    config = BacktestConfig(
        universe=("AAA", "BBB"),
        initial_cash=Decimal("100000"),
        rebalance_every_sessions=5,
        fee_bps=Decimal("0"),
        sell_tax_bps=Decimal("0"),
        slippage_bps=Decimal("0"),
        strategy_id="BKT-2",
        dataset_snapshot_id="fixture-bkt2",
    )
    first = run_equal_weight(bars, config)
    second = run_equal_weight(bars, config)
    assert first == second
    assert first.strategy_id == "BKT-2"
    assert first.config_hash == config.resolved_hash()
    assert len(first.equity_curve) == 30
    assert any(trade.timestamp == bars["AAA"][20].timestamp for trade in first.trades)


def test_bkt2_is_not_available_before_signal_history_exists() -> None:
    bars = {"AAA": _bars("AAA", [100, 101, 102]), "BBB": _bars("BBB", [100, 99, 98])}
    config = BacktestConfig(
        universe=("AAA", "BBB"),
        initial_cash=Decimal("100000"),
        strategy_id="BKT-2",
        rebalance_every_sessions=1,
        fee_bps=Decimal("0"),
        sell_tax_bps=Decimal("0"),
        slippage_bps=Decimal("0"),
    )
    result = run_equal_weight(bars, config)
    # With fewer than 20 completed closes, BKT-2 must use its documented
    # equal-weight fallback and still produce a valid accounting result.
    assert result.final_equity > Decimal("0")
    assert len(result.equity_curve) == 3
