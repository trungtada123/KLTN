"""Verify live discovery against pinned full-market data, without modifying it."""

import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.contexts.market.infrastructure.full_market_client import (
    FullMarketClient,
)
from app.contexts.market.infrastructure.full_market_store import (
    fingerprint,
)
from app.core.config import Settings
from app.db.models import (
    DatasetSnapshotRecord,
    InstrumentRecord,
    MarketFullSnapshotRecord,
    MarketRuntimeRecord,
    MarketSymbolSyncRecord,
    PriceBarRecord,
    UniverseMembershipRecord,
)
from app.workers.full_market import discover


async def main():
    client = FullMarketClient(Settings())
    try:
        master = await discover(client)
    finally:
        await client.close()
    engine = create_engine(Settings().database_url)
    for _ in range(60):
        with Session(engine) as check:
            current = check.get(MarketRuntimeRecord, "full-market")
            if current and current.data.get("phase") == "ready":
                break
        await asyncio.sleep(0.5)
    with Session(engine) as db:
        runtime = db.get(MarketRuntimeRecord, "full-market").data
        assert runtime["phase"] == "ready"
        full = db.get(MarketFullSnapshotRecord, runtime["snapshot_id"])
        snapshot = db.get(DatasetSnapshotRecord, full.snapshot_id)
        manifest = full.manifest
        assert all(s.get("asset_type") == "Stock" for s in manifest["symbols"].values())
        active = db.execute(
            select(InstrumentRecord.ticker, MarketSymbolSyncRecord.quality)
            .join(MarketSymbolSyncRecord)
            .where(InstrumentRecord.active.is_(True))
        ).all()
        assert {t for t, _ in active} == set(master)
        assert all(q.get("asset_type") == "Stock" for _, q in active)
        assert fingerprint(manifest) == snapshot.content_hash
        assert set(master) == set(manifest["symbols"])
        members = set(
            db.scalars(
                select(InstrumentRecord.ticker)
                .join(UniverseMembershipRecord)
                .where(UniverseMembershipRecord.universe_version_id == full.universe_id)
            )
        )
        assert members == set(master)
        counts = dict(
            db.execute(
                select(PriceBarRecord.revision_id, func.count())
                .where(
                    PriceBarRecord.revision_id.in_(
                        [
                            s["revision_id"]
                            for s in manifest["symbols"].values()
                            if s["revision_id"]
                        ]
                    )
                )
                .group_by(PriceBarRecord.revision_id)
            ).all()
        )
        for ticker, state in manifest["symbols"].items():
            assert state["status"] in {"ready", "no_data"}
            assert state["asset_type"] == master[ticker]["asset_type"]
            assert counts.get(state["revision_id"], 0) == state["rows"]
        result = {
            "snapshot_id": full.snapshot_id,
            "content_hash": snapshot.content_hash,
            "expected_count": len(master),
            "ready_count": sum(
                s["status"] == "ready" for s in manifest["symbols"].values()
            ),
            "no_data_count": sum(
                s["status"] == "no_data" for s in manifest["symbols"].values()
            ),
            "history_rows": sum(s["rows"] for s in manifest["symbols"].values()),
            "rejected_count": sum(
                s.get("rejected_count", 0) for s in manifest["symbols"].values()
            ),
            "verification": "provider_master_membership_manifest_revision_counts_match",
        }
        failures = db.scalar(
            select(func.count())
            .select_from(MarketSymbolSyncRecord)
            .join(
                UniverseMembershipRecord,
                UniverseMembershipRecord.instrument_id
                == MarketSymbolSyncRecord.instrument_id,
            )
            .where(
                UniverseMembershipRecord.universe_version_id == full.universe_id,
                MarketSymbolSyncRecord.status.not_in(["ready", "no_data"]),
            )
        )
        assert failures == 0
    engine.dispose()
    output = repo / "artifacts/qa/full-market"
    output.mkdir(parents=True, exist_ok=True)
    (output / "acceptance.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    print(json.dumps(result))


asyncio.run(main())
