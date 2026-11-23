from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.v1.market import provider as market_provider
from app.contexts.backtesting.domain import BacktestConfig, run_equal_weight
from app.contexts.market.infrastructure.sqlalchemy_provider import SqlAlchemyMarketDataProvider
from app.core.config import get_settings
from app.db.models import DatasetSnapshotRecord, MarketQueryScopeRecord, MarketFullSnapshotRecord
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
    dataset_snapshot_id: str | None = Field(default=None, min_length=1, max_length=128)


def _json_decimal(value: Decimal) -> float:
    return float(value)


def _resolve_provider(snapshot_id: str):
    """Resolve a provider whose rows are pinned to the requested snapshot."""

    if snapshot_id == "fixture-core-v0":
        if (
            get_settings().market_data_mode != "fixture"
            or market_provider.provider_name != "fixture"
        ):
            raise ValueError(
                "Dữ liệu mẫu không được dùng trong chế độ live/database. Hãy chọn snapshot SSI."
            )
        return market_provider, {
            "data_kind": "fixture",
            "provider": "fixture",
            "label": "Dữ liệu mẫu",
        }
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
        if session.get(MarketQueryScopeRecord, snapshot_id) is not None:
            raise ValueError(
                "Chọn snapshot ETL lịch sử; snapshot phạm vi SQL không phải đầu vào backtest."
            )
        from app.contexts.market.application.snapshot_catalog import describe_snapshot

        metadata = describe_snapshot(session, snapshot)
        if not metadata["row_count"]:
            raise ValueError("Snapshot không có lịch sử thị trường hợp lệ.")
        if metadata["data_kind"] == "fixture" and settings.market_data_mode != "fixture":
            raise ValueError("Dữ liệu mẫu không được dùng trong chế độ live/database.")
    return SqlAlchemyMarketDataProvider(factory, snapshot_id=snapshot_id), metadata


@router.post("")
def run_backtest(request: BacktestRequest) -> dict[str, object]:
    try:
        snapshot_id = request.dataset_snapshot_id
        if snapshot_id is None:
            if get_settings().market_data_mode != "fixture":
                raise ValueError(
                    "Hãy chọn dataset_snapshot_id trước khi chạy backtest dữ liệu thật."
                )
            snapshot_id = "fixture-core-v0"
        resolved_provider, snapshot_metadata = _resolve_provider(snapshot_id)
        requested_tickers = request.tickers or [
            item.ticker for item in resolved_provider.list_instruments()
        ]
        if len(requested_tickers)>50:
            raise ValueError("Snapshot toàn thị trường: hãy chọn rõ từ 1 đến 50 mã cho từng phép thử.")
        tickers = tuple(ticker.upper() for ticker in requested_tickers)
        if snapshot_id != 'fixture-core-v0':
            with _session_factory(get_settings().database_url)() as db:
                full=db.get(MarketFullSnapshotRecord,snapshot_id)
                if full:
                    unsupported=[t for t in tickers if full.manifest['symbols'].get(t,{}).get('asset_type') not in
                                 {'Stock'}]
                    if unsupported:
                        raise ValueError("Loại tài sản chưa được simulator hỗ trợ: "+', '.join(unsupported))
        if len(set(tickers)) != len(tickers):
            raise ValueError("backtest tickers must be unique")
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
        input_sessions = {ticker: len(rows) for ticker, rows in bars.items()}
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
                raise ValueError(
                    "Không có phiên giao dịch chung giữa các mã; không thể ghép dữ liệu khác ngày."
                )
        config = BacktestConfig(
            universe=tickers,
            initial_cash=request.initial_cash,
            rebalance_every_sessions=request.rebalance_every_sessions,
            fee_bps=request.fee_bps,
            sell_tax_bps=request.sell_tax_bps,
            slippage_bps=request.slippage_bps,
            lot_size=request.lot_size,
            strategy_id=request.strategy_id,  # type: ignore[arg-type]
            dataset_snapshot_id=snapshot_id,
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
                dataset_snapshot_id=snapshot_id,
            )
            benchmark = run_equal_weight(bars, benchmark_config)
    except (KeyError, LookupError, ValueError, IndexError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "strategy_id": result.strategy_id,
        "config_hash": result.config_hash,
        "dataset_snapshot_id": snapshot_id,
        "dataset_snapshot": snapshot_metadata,
        "calendar_alignment": {
            "policy": "exact_timestamp_intersection",
            "input_sessions": input_sessions,
            "common_sessions": len(next(iter(bars.values()), ())),
        },
        "start_at": result.start_at.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")),
        "end_at": result.end_at.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")),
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
                "timestamp": trade.timestamp.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")),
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
                "timestamp": point.timestamp.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")),
                "cash": _json_decimal(point.cash),
                "market_value": _json_decimal(point.market_value),
                "equity": _json_decimal(point.equity),
                "return_since_start": _json_decimal(point.return_since_start),
            }
            for point in result.equity_curve
        ],
    }
