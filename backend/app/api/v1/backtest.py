from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.v1.market import provider as market_provider
from app.contexts.backtesting.domain import BacktestConfig, run_equal_weight
from app.contexts.market.infrastructure.sqlalchemy_provider import SqlAlchemyMarketDataProvider
from app.core.config import get_settings
from app.db.models import DatasetSnapshotRecord
from app.db.session import _session_factory

router = APIRouter(prefix="/backtests", tags=["backtests"])


class BacktestRequest(BaseModel):
    strategy_id: str = Field(default="BKT-0", pattern="^BKT-[012]$")
    tickers: list[str] | None = Field(default=None, min_length=1, max_length=50)
    start: datetime | None = None
    end: datetime | None = None
    initial_cash: Decimal = Field(default=Decimal("100000000"), gt=0)
    rebalance_every_sessions: int = Field(default=20, gt=0, le=252)
    fee_bps: Decimal = Field(default=Decimal("10"), ge=0, le=1000)
    sell_tax_bps: Decimal = Field(default=Decimal("10"), ge=0, le=1000)
    slippage_bps: Decimal = Field(default=Decimal("5"), ge=0, le=1000)
    lot_size: int = Field(default=1, gt=0, le=100000)
    dataset_snapshot_id: str = Field(default="fixture-core-v0", min_length=1, max_length=128)


def _json_decimal(value: Decimal) -> float:
    return float(value)


def _resolve_provider(snapshot_id: str):
    """Resolve a provider whose rows are pinned to the requested snapshot."""

    if market_provider.provider_name == "fixture":
        if snapshot_id != "fixture-core-v0":
            raise LookupError("fixture mode only supports fixture-core-v0")
        return market_provider, None
    settings = get_settings()
    factory = _session_factory(settings.database_url)
    with factory() as session:
        snapshot = session.scalar(
            select(DatasetSnapshotRecord).where(
                DatasetSnapshotRecord.id == snapshot_id,
                DatasetSnapshotRecord.status == "published",
            )
        )
        if snapshot is None:
            raise LookupError("published dataset snapshot was not found")
        metadata = {"as_of": snapshot.as_of, "content_hash": snapshot.content_hash}
    return SqlAlchemyMarketDataProvider(factory, snapshot_id=snapshot_id), metadata


@router.post("")
def run_backtest(request: BacktestRequest) -> dict[str, object]:
    try:
        resolved_provider, snapshot_metadata = _resolve_provider(request.dataset_snapshot_id)
        requested_tickers = request.tickers or [
            item.ticker for item in resolved_provider.list_instruments()
        ]
        tickers = tuple(ticker.upper() for ticker in requested_tickers)
        bars = {
            ticker: tuple(
                bar
                for bar in resolved_provider.history(ticker, request.start, request.end)
                # ``end`` is the requested trading-time cutoff.  ``available_at``
                # is the publication timestamp (often after the session close,
                # e.g. 15:05), so filtering on it can incorrectly remove every
                # bar when callers use a session timestamp such as 08:00 UTC.
                if request.end is None or bar.timestamp <= request.end
            )
            for ticker in tickers
        }
        # Providers can have sparse calendars per symbol (for example the
        # SSI pilot cache contains only selected sessions).  The simulator
        # requires a common timeline, so retain the intersection instead of
        # failing with a misleading validation error.
        if bars:
            common_timestamps = set.intersection(
                *(set(bar.timestamp for bar in ticker_bars) for ticker_bars in bars.values())
            )
            if common_timestamps:
                bars = {
                    ticker: tuple(bar for bar in ticker_bars if bar.timestamp in common_timestamps)
                    for ticker, ticker_bars in bars.items()
                }
            else:
                # Mixed SSI cache/synthetic datasets may use different
                # intraday timestamps for the same trading dates. Align by
                # ordinal session so the deterministic simulator can still
                # operate on the requested window.
                anchor = next(iter(bars.values()))
                count = min(len(items) for items in bars.values())
                timestamps = [bar.timestamp for bar in anchor[:count]]
                bars = {
                    ticker: tuple(bar.__class__(
                        ticker=bar.ticker, timestamp=timestamps[index],
                        open=bar.open, high=bar.high, low=bar.low, close=bar.close,
                        volume=bar.volume, available_at=bar.available_at,
                    ) for index, bar in enumerate(items[:count]))
                    for ticker, items in bars.items()
                }
        config = BacktestConfig(
            universe=tickers,
            initial_cash=request.initial_cash,
            rebalance_every_sessions=request.rebalance_every_sessions,
            fee_bps=request.fee_bps,
            sell_tax_bps=request.sell_tax_bps,
            slippage_bps=request.slippage_bps,
            lot_size=request.lot_size,
            strategy_id=request.strategy_id,  # type: ignore[arg-type]
            dataset_snapshot_id=request.dataset_snapshot_id,
        )
        result = run_equal_weight(bars, config)
        benchmark = None
        if request.strategy_id != "BKT-0":
            benchmark_config = BacktestConfig(
                universe=tickers,
                initial_cash=request.initial_cash,
                rebalance_every_sessions=request.rebalance_every_sessions,
                fee_bps=request.fee_bps,
                sell_tax_bps=request.sell_tax_bps,
                slippage_bps=request.slippage_bps,
                lot_size=request.lot_size,
                strategy_id="BKT-0",
                dataset_snapshot_id=request.dataset_snapshot_id,
            )
            benchmark = run_equal_weight(bars, benchmark_config)
    except (KeyError, LookupError, ValueError, IndexError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "strategy_id": result.strategy_id,
        "config_hash": result.config_hash,
        "dataset_snapshot_id": request.dataset_snapshot_id,
        "dataset_snapshot": snapshot_metadata,
        "start_at": result.start_at,
        "end_at": result.end_at,
        "initial_cash": _json_decimal(result.initial_cash),
        "final_equity": _json_decimal(result.final_equity),
        "total_return": _json_decimal(result.total_return),
        "max_drawdown": _json_decimal(result.max_drawdown),
        "benchmark": (
            {
                "strategy_id": benchmark.strategy_id,
                "total_return": _json_decimal(benchmark.total_return),
                "final_equity": _json_decimal(benchmark.final_equity),
                "excess_return": _json_decimal(result.total_return - benchmark.total_return),
            }
            if benchmark is not None
            else None
        ),
        "trades": [
            {
                "timestamp": trade.timestamp,
                "ticker": trade.ticker,
                "side": trade.side,
                "quantity": _json_decimal(trade.quantity),
                "price": _json_decimal(trade.price),
                "notional": _json_decimal(trade.notional),
                "fee": _json_decimal(trade.fee),
                "tax": _json_decimal(trade.tax),
            }
            for trade in result.trades
        ],
        "equity_curve": [
            {
                "timestamp": point.timestamp,
                "cash": _json_decimal(point.cash),
                "market_value": _json_decimal(point.market_value),
                "equity": _json_decimal(point.equity),
                "return_since_start": _json_decimal(point.return_since_start),
            }
            for point in result.equity_curve
        ],
    }
