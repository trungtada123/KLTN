"""Verify raw-row accounting and publication timing for the measured real cold load."""

import argparse
import json
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--repo", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
sys.path.insert(0, str(args.repo / "backend"))
os.chdir(args.repo / "backend")
from app.core.config import Settings
from app.db.models import DatasetSnapshotRecord, MarketEtlRunRecord

data = json.loads(args.output.read_text(encoding="utf-8"))
engine = create_engine(Settings().database_url)
with Session(engine) as db:
    receipt = db.scalar(
        select(MarketEtlRunRecord).order_by(MarketEtlRunRecord.started_at).limit(1)
    )
    counts = {
        k: getattr(receipt, k)
        for k in (
            "received_count",
            "accepted_count",
            "rejected_count",
            "duplicate_count",
            "bars_inserted",
        )
    }
    counts["excluded_non_trading_count"] = sum(
        q.get("excluded_non_trading_count", 0) for q in receipt.quality.values()
    )
    assert counts["received_count"] == sum(
        counts[k]
        for k in (
            "accepted_count",
            "rejected_count",
            "duplicate_count",
            "excluded_non_trading_count",
        )
    )
    assert counts["bars_inserted"] == data["valid_history_rows"]
    assert receipt.snapshot_id == data["coverage"]["snapshot_id"]
    snapshot = db.get(DatasetSnapshotRecord, receipt.snapshot_id)
    data["etl_receipt"] = {
        **counts,
        "id": receipt.id,
        "status": receipt.status,
        "requested_symbols": len(receipt.requested_tickers),
        "requested_start": receipt.requested_start.isoformat(),
        "requested_end": receipt.requested_end.isoformat(),
        "snapshot_published_at": snapshot.created_at.isoformat(),
        "seconds_until_snapshot_published": (
            snapshot.created_at - receipt.started_at
        ).total_seconds(),
    }
args.output.write_text(json.dumps(data, indent=2), encoding="utf-8")
print(json.dumps(data["etl_receipt"]))
engine.dispose()
