"""Read local whole-market progress without exposing configuration or credentials."""

import json
import sys
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.core.config import Settings
from app.db.models import (
    InstrumentRecord,
    MarketRuntimeRecord,
    MarketSymbolSyncRecord,
)

engine = create_engine(Settings().database_url)
with Session(engine) as db:
    record = db.get(MarketRuntimeRecord, "full-market")
    failures = db.execute(
        select(InstrumentRecord.ticker, MarketSymbolSyncRecord.error_code)
        .join(
            MarketSymbolSyncRecord,
            InstrumentRecord.id == MarketSymbolSyncRecord.instrument_id,
        )
        .where(MarketSymbolSyncRecord.status == "retry")
    ).all()
    result = {
        "heartbeat_at": str(record.heartbeat_at) if record else None,
        "runtime": record.data if record else {},
        "failures": [list(r) for r in failures],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
engine.dispose()
