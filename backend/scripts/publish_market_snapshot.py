"""Publish one immutable market snapshot after ingestion has passed its gates."""

from __future__ import annotations

import json
import sys
from argparse import ArgumentParser
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.contexts.market.application.snapshots import publish_market_snapshot
from app.db.models import MarketDataRevisionRecord, MarketFeatureBuildRecord
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


def main() -> None:
    parser = ArgumentParser(description="Publish an immutable SSI market dataset snapshot")
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--as-of", required=True, help="Timezone-aware ISO-8601 boundary")
    parser.add_argument("--revision-id")
    parser.add_argument("--feature-build-id")
    args = parser.parse_args()
    as_of = datetime.fromisoformat(args.as_of)
    if as_of.tzinfo is None:
        parser.error("--as-of must include a timezone")
    engine = create_engine(args.database_url, pool_pre_ping=True)
    with Session(engine, expire_on_commit=False) as session, session.begin():
        revision_id = args.revision_id
        if revision_id is None:
            revision_id = session.scalar(
                select(MarketDataRevisionRecord.id)
                .where(MarketDataRevisionRecord.status == "published")
                .order_by(MarketDataRevisionRecord.retrieved_at.desc())
                .limit(1)
            )
        feature_build_id = args.feature_build_id
        if feature_build_id is None:
            feature_build_id = session.scalar(
                select(MarketFeatureBuildRecord.id)
                .where(MarketFeatureBuildRecord.status == "published")
                .order_by(MarketFeatureBuildRecord.published_at.desc())
                .limit(1)
            )
        if revision_id is None or feature_build_id is None:
            raise SystemExit("published revision and feature build are required")
        snapshot = publish_market_snapshot(
            session,
            snapshot_id=args.snapshot_id,
            revision_id=revision_id,
            feature_build_id=feature_build_id,
            as_of=as_of.astimezone(UTC),
        )
    print(
        json.dumps(
            {
                "snapshot_id": snapshot.id,
                "as_of": snapshot.as_of.isoformat(),
                "content_hash": snapshot.content_hash,
                "revision_id": revision_id,
                "feature_build_id": feature_build_id,
            }
        )
    )


if __name__ == "__main__":
    main()
