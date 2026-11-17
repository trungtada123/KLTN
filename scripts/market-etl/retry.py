"""Requeue explicitly selected failed symbols after correcting a source/ETL issue."""

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.core.config import Settings
from app.db.models import InstrumentRecord, MarketSymbolSyncRecord
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("tickers", nargs="+")
args = parser.parse_args()
engine = create_engine(Settings().database_url)
with Session(engine) as db:
    rows = db.scalars(
        select(MarketSymbolSyncRecord)
        .join(InstrumentRecord)
        .where(
            InstrumentRecord.ticker.in_([t.upper() for t in args.tickers]),
            MarketSymbolSyncRecord.status == "retry",
        )
    ).all()
    for row in rows:
        row.next_retry_at = datetime.now(UTC)
        row.attempts = 0
    db.commit()
    print(f"Requeued {len(rows)} failed symbols. Existing history was preserved.")
engine.dispose()
