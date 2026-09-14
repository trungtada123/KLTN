"""Print deterministic seed rows for the SSI market universe.

The command is intentionally side-effect free; persistence code can consume the
JSON output in a reviewed migration/loader and remains idempotent by ticker.
"""

from __future__ import annotations

import hashlib
import json
import sys
from argparse import ArgumentParser
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.contexts.market.infrastructure.fixture_provider import UNIVERSE

EFFECTIVE_AT = datetime(2026, 9, 9, 8, tzinfo=UTC)


def seed_payload() -> dict[str, object]:
    rows = [
        {
            "ticker": ticker,
            "exchange": exchange,
            "company_name": company_name,
            "sector": sector,
            "currency": "VND",
            "rank": rank,
        }
        for rank, (ticker, exchange, company_name, sector) in enumerate(UNIVERSE, start=1)
    ]
    canonical = json.dumps(rows, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return {
        "slug": "popular-50",
        "version": 1,
        "effective_at": EFFECTIVE_AT,
        "content_hash": hashlib.sha256(canonical.encode()).hexdigest(),
        "items": rows,
    }


def seed_database(session) -> tuple[int, int]:
    """Insert the universe without mutating an existing revision or instrument."""
    from app.db.models import InstrumentRecord, UniverseMembershipRecord, UniverseVersionRecord
    from sqlalchemy import select

    payload = seed_payload()
    rows = payload["items"]
    assert isinstance(rows, list)
    universe = session.scalar(
        select(UniverseVersionRecord).where(
            UniverseVersionRecord.slug == payload["slug"],
            UniverseVersionRecord.version == payload["version"],
        )
    )
    if universe is not None:
        if universe.content_hash != payload["content_hash"]:
            raise ValueError("popular-50 v1 already exists with a different content hash")
    else:
        universe = UniverseVersionRecord(
            id=str(uuid5(NAMESPACE_URL, "finagent:universe:popular-50:1")),
            slug=str(payload["slug"]),
            version=int(payload["version"]),
            effective_at=payload["effective_at"],
            criteria_json={"source": "fixture", "selection": "pinned-50", "ranked": True},
            content_hash=str(payload["content_hash"]),
            status="published",
        )
        session.add(universe)
        session.flush()

    inserted_instruments = 0
    inserted_memberships = 0
    for row in rows:
        ticker = str(row["ticker"])
        exchange = str(row["exchange"])
        instrument = session.scalar(
            select(InstrumentRecord).where(
                InstrumentRecord.ticker == ticker,
                InstrumentRecord.exchange == exchange,
            )
        )
        if instrument is None:
            instrument = InstrumentRecord(
                id=str(uuid5(NAMESPACE_URL, f"finagent:instrument:{exchange}:{ticker}")),
                ticker=ticker,
                exchange=exchange,
                company_name=str(row["company_name"]),
                sector=str(row["sector"]),
                currency=str(row["currency"]),
                active=True,
            )
            session.add(instrument)
            session.flush()
            inserted_instruments += 1
        elif (
            instrument.company_name != row["company_name"]
            or instrument.sector != row["sector"]
            or instrument.currency != row["currency"]
        ):
            raise ValueError(f"instrument metadata conflict for {exchange}:{ticker}")

        membership = session.get(
            UniverseMembershipRecord,
            {"universe_version_id": universe.id, "instrument_id": instrument.id},
        )
        if membership is None:
            session.add(
                UniverseMembershipRecord(
                    universe_version_id=universe.id,
                    instrument_id=instrument.id,
                    rank=int(row["rank"]),
                    inclusion_reason="pinned popular-50 fixture",
                )
            )
            inserted_memberships += 1
    return inserted_instruments, inserted_memberships


def main() -> None:
    parser = ArgumentParser(description="Print or idempotently seed the SSI market universe")
    parser.add_argument("--database-url", help="SQLAlchemy URL; required with --apply")
    parser.add_argument("--apply", action="store_true", help="write the seed to the database")
    args = parser.parse_args()
    if not args.apply:
        output = seed_payload()
        output["effective_at"] = EFFECTIVE_AT.isoformat()
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return
    if not args.database_url:
        parser.error("--database-url is required with --apply")
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine(args.database_url, pool_pre_ping=True)
    with Session(engine) as session, session.begin():
        instruments, memberships = seed_database(session)
    print(json.dumps({"instruments_inserted": instruments, "memberships_inserted": memberships}))


if __name__ == "__main__":
    main()
