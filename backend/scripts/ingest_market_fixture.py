"""Persist deterministic market history, fundamentals and latest quotes."""

from __future__ import annotations

import json
import sys
from argparse import ArgumentParser
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.contexts.market.application.ingestion import ingest_market_snapshot
from app.contexts.market.infrastructure.fixture_provider import FixtureMarketDataProvider
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


def _time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def main() -> None:
    parser = ArgumentParser(
        description="Ingest deterministic SSI market fixture into canonical tables"
    )
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--ticker", action="append", dest="tickers")
    parser.add_argument("--start", help="ISO-8601 event-time lower bound")
    parser.add_argument("--end", help="ISO-8601 event-time upper bound")
    parser.add_argument(
        "--retrieved-at",
        help="ISO-8601 retrieval time used for the immutable revision (defaults to now)",
    )
    args = parser.parse_args()
    engine = create_engine(args.database_url, pool_pre_ping=True)
    with Session(engine) as session:
        result = ingest_market_snapshot(
            session,
            FixtureMarketDataProvider(),
            tickers=args.tickers,
            start=_time(args.start),
            end=_time(args.end),
            retrieved_at=_time(args.retrieved_at) or datetime.now(UTC),
        )
    print(
        json.dumps(
            {
                "revision_id": result.revision_id,
                "feature_build_id": result.feature_build_id,
                "instruments_seen": result.instruments_seen,
                "bars_inserted": result.bars_inserted,
                "fundamentals_inserted": result.fundamentals_inserted,
                "quote_events_inserted": result.quote_events_inserted,
            }
        )
    )


if __name__ == "__main__":
    main()
