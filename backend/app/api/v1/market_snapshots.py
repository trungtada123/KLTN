"""Shared public market replay endpoints with explicit immutable lineage."""

from dataclasses import asdict
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contexts.market.application.public_quality import quality_summary, reason_code
from app.contexts.market.application.snapshot_catalog import describe_snapshot
from app.contexts.market.infrastructure.sqlalchemy_provider import SqlAlchemyMarketDataProvider
from app.core.config import get_settings
from app.db.models import (
    DatasetSnapshotRecord,
    MarketEtlRunRecord,
    MarketFullSnapshotRecord,
    MarketQueryScopeRecord,
    SnapshotMarketRevisionRecord,
)
from app.db.session import get_db

router = APIRouter(prefix="/market", tags=["market-snapshots"])
Database = Annotated[Session, Depends(get_db)]


def etl_runs(db: Database, limit: int = Query(default=20, ge=1, le=100)):
    rows = db.scalars(
        select(MarketEtlRunRecord)
        .order_by(MarketEtlRunRecord.started_at.desc(), MarketEtlRunRecord.id.desc())
        .limit(limit)
    ).all()
    columns = [
        "id",
        "provider",
        "status",
        "started_at",
        "finished_at",
        "requested_start",
        "requested_end",
        "requested_tickers",
        "received_count",
        "accepted_count",
        "rejected_count",
        "duplicate_count",
        "bars_inserted",
        "revision_id",
        "snapshot_id",
    ]
    return {
        "scope": "daily_ohlcv",
        "runs": [
            {
                **{k: getattr(row, k) for k in columns},
                "error_code": reason_code(row.error_code),
                "quality": {
                    ticker: quality_summary(value) for ticker, value in row.quality.items()
                },
            }
            for row in rows
        ],
    }


@router.get("/snapshots")
def snapshots(db: Database, limit: int = Query(default=20, ge=1, le=100)):
    return list_market_snapshots(db, limit, mode=get_settings().market_data_mode)


def list_market_snapshots(db, limit: int, *, mode: str):
    rows = db.scalars(
        select(DatasetSnapshotRecord)
        .where(
            DatasetSnapshotRecord.status == "published",
            DatasetSnapshotRecord.id.not_in(select(MarketQueryScopeRecord.snapshot_id)),
            DatasetSnapshotRecord.id.in_(select(SnapshotMarketRevisionRecord.snapshot_id)),
        )
        .order_by(DatasetSnapshotRecord.created_at.desc(), DatasetSnapshotRecord.id.desc())
        .limit(limit)
    ).all()
    items = []
    for row in rows:
        full = db.get(MarketFullSnapshotRecord, row.id)
        if full and any(s.get("asset_type") != "Stock" for s in full.manifest["symbols"].values()):
            continue
        items.append(describe_snapshot(db, row))
    # Fixture revisions in a database must not silently become live choices.
    items = [
        item
        for item in items
        if item["row_count"]
        and item.get("asset_scope") != "mixed_assets"
        and (mode == "fixture" or item["data_kind"] != "fixture")
    ]
    if mode == "fixture":
        from app.contexts.market.infrastructure.fixture_provider import FixtureMarketDataProvider

        provider = FixtureMarketDataProvider()
        items.append(
            {
                "id": "fixture-core-v0",
                "label": "Dữ liệu mẫu · không phải giá SSI thật",
                "data_kind": "fixture",
                "providers": ["fixture"],
                "tickers": [i.ticker for i in provider.list_instruments()],
                "content_hash": None,
                "as_of": provider.as_of,
                "row_count": None,
                "coverage": [],
            }
        )
    return {"mode": mode, "snapshots": items}


@router.get("/snapshots/{snapshot_id}/history/{ticker}")
def snapshot_history(snapshot_id: str, ticker: str, db: Database):
    return read_snapshot_history(
        db, snapshot_id, ticker, allow_fixture=get_settings().market_data_mode == "fixture",
    )


def read_snapshot_history(db, snapshot_id: str, ticker: str, *, allow_fixture: bool):
    snapshot = db.get(DatasetSnapshotRecord, snapshot_id)
    if (
        snapshot is None
        or snapshot.status != "published"
        or db.get(MarketQueryScopeRecord, snapshot_id) is not None
    ):
        raise HTTPException(404, "published market snapshot not found")
    metadata = describe_snapshot(db, snapshot)
    if ticker.upper() not in metadata["tickers"]:
        raise HTTPException(404, "ticker has no bars in the selected snapshot")
    if metadata["data_kind"] == "fixture" and not allow_fixture:
        raise HTTPException(422, "fixture snapshot cannot be used in live/database mode")
    provider = SqlAlchemyMarketDataProvider(lambda: Session(db.get_bind()), snapshot_id=snapshot_id)
    bars = provider.history(ticker)
    return {
        "dataset_snapshot_id": snapshot_id,
        "ticker": ticker.upper(),
        "snapshot": metadata,
        "bars": [
            {
                **asdict(bar),
                "timestamp": bar.timestamp.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")),
                "trading_date": bar.timestamp.astimezone(ZoneInfo("Asia/Ho_Chi_Minh"))
                .date()
                .isoformat(),
            }
            for bar in bars
        ],
    }
