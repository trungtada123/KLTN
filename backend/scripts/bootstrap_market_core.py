"""Build the deterministic database-backed market core profile."""

from __future__ import annotations

import json
import sys
from argparse import ArgumentParser
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.contexts.market.application.ingestion import ingest_market_snapshot
from app.contexts.market.application.snapshots import publish_market_snapshot
from app.contexts.market.infrastructure.fixture_provider import FixtureMarketDataProvider
from app.db.models import Base, DatasetSnapshotRecord
from scripts.seed_market_universe import seed_database
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

DEFAULT_AS_OF = datetime(2026, 9, 9, 8, tzinfo=UTC)


def main() -> None:
    parser = ArgumentParser(description="Seed, ingest and publish the market core snapshot")
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--snapshot-id", default="market-fixture-2026-09-09-v1")
    parser.add_argument("--as-of", default=DEFAULT_AS_OF.isoformat())
    parser.add_argument("--create-schema", action="store_true")
    parser.add_argument("--skip-published", action="store_true")
    args = parser.parse_args()
    as_of = datetime.fromisoformat(args.as_of)
    if as_of.tzinfo is None:
        parser.error("--as-of must include a timezone")
    engine = create_engine(args.database_url, pool_pre_ping=True)
    if args.create_schema:
        Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        if args.skip_published:
            existing = session.get(DatasetSnapshotRecord, args.snapshot_id)
            if existing is not None and existing.status == "published":
                print(json.dumps({"snapshot_id": existing.id, "status": "already_published"}))
                return
        instruments, memberships = seed_database(session)
        session.commit()
        result = ingest_market_snapshot(
            session,
            FixtureMarketDataProvider(as_of=as_of),
            retrieved_at=as_of,
        )
        snapshot = publish_market_snapshot(
            session,
            snapshot_id=args.snapshot_id,
            revision_id=result.revision_id,
            feature_build_id=result.feature_build_id,
            as_of=as_of,
        )
        session.commit()
    print(
        json.dumps(
            {
                "instruments_inserted": instruments,
                "memberships_inserted": memberships,
                "revision_id": result.revision_id,
                "feature_build_id": result.feature_build_id,
                "snapshot_id": snapshot.id,
                "snapshot_content_hash": snapshot.content_hash,
            }
        )
    )


if __name__ == "__main__":
    main()
