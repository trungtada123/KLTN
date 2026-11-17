"""Public provenance for immutable market snapshots, never private account data."""

from app.db.models import (
    DatasetSnapshotRecord,
    InstrumentRecord,
    MarketDataRevisionRecord,
    MarketFullSnapshotRecord,
    PriceBarRecord,
    SnapshotMarketRevisionRecord,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def describe_snapshot(db: Session, snapshot: DatasetSnapshotRecord) -> dict:
    full = db.get(MarketFullSnapshotRecord, snapshot.id)
    revisions = db.scalars(
        select(MarketDataRevisionRecord)
        .join(
            SnapshotMarketRevisionRecord,
            SnapshotMarketRevisionRecord.revision_id == MarketDataRevisionRecord.id,
        )
        .where(
            SnapshotMarketRevisionRecord.snapshot_id == snapshot.id,
            MarketDataRevisionRecord.status == "published",
        )
    ).all()
    ids = [r.id for r in revisions]
    manifest_symbols = full.manifest["symbols"] if full else {}
    complete_ranges = full and all(
        s["status"] == "no_data" or (s.get("start") and s.get("end"))
        for s in manifest_symbols.values()
    )
    coverage = (
        [
            (ticker, s["rows"], s["start"], s["end"])
            for ticker, s in sorted(manifest_symbols.items())
            if s["status"] == "ready"
        ]
        if complete_ranges
        else db.execute(
            select(
                InstrumentRecord.ticker,
                func.count(PriceBarRecord.id),
                func.min(PriceBarRecord.ts),
                func.max(PriceBarRecord.ts),
            )
            .join(
                PriceBarRecord,
                PriceBarRecord.instrument_id == InstrumentRecord.id,
            )
            .where(
                PriceBarRecord.revision_id.in_(ids),
                PriceBarRecord.timeframe == "1D",
                PriceBarRecord.available_at <= snapshot.as_of,
                PriceBarRecord.ts <= snapshot.as_of,
            )
            .group_by(InstrumentRecord.ticker)
            .order_by(InstrumentRecord.ticker)
        ).all()
    )
    providers = sorted({r.provider for r in revisions})
    fixture = any("fixture" in p for p in providers)
    return {
        "asset_scope": "stocks_only"
        if not full or all(s.get("asset_type") == "Stock" for s in manifest_symbols.values())
        else "mixed_assets",
        "rejected_count": sum(s.get("rejected_count", 0) for s in manifest_symbols.values()),
        "quality_warning_symbols": [
            t for t, s in manifest_symbols.items() if s.get("rejected_count", 0)
        ],
        "scope": "full_market" if full else "selected_symbols",
        "expected_count": full.manifest["expected_count"] if full else len(coverage),
        "no_data_symbols": [
            t for t, s in full.manifest["symbols"].items() if s["status"] == "no_data"
        ]
        if full
        else [],
        "id": snapshot.id,
        "as_of": snapshot.as_of,
        "content_hash": snapshot.content_hash,
        "data_kind": "fixture" if fixture else "stored",
        "providers": providers,
        "label": "Dữ liệu mẫu" if fixture else "Lịch sử đã lưu · " + ", ".join(providers),
        "tickers": [r[0] for r in coverage],
        "row_count": sum(r[1] for r in coverage),
        "coverage": [{"ticker": r[0], "rows": r[1], "start": r[2], "end": r[3]} for r in coverage],
        "revision_ids": ids,
        "availability_policy": sorted({r.availability_policy for r in revisions}),
        "replay_policy": "retrospective_observed_history",
        "replay_notice": (
            "Mô phỏng hồi cứu từ lịch sử đã thu thập; "
            "không chứng minh thời điểm SSI công bố từng bản sửa giá trong quá khứ."
        ),
    }
