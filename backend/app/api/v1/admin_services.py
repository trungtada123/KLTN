"""Operator-only readout of published data and passive service observations."""

from datetime import UTC, datetime

from fastapi import APIRouter
from sqlalchemy import select

from app.api.v1.market_full import read_market_status
from app.core.admin_security import Admin, Database, utc
from app.core.config import get_settings
from app.core.operations_status import financial_observation, gemini_observation, observed_time
from app.db.models import DatasetSnapshotRecord, MarketFullSnapshotRecord

router = APIRouter(prefix="/admin/services", tags=["admin"])

_LIVE_STATUS = {
    "streaming": "receiving",
    "connected_idle": "idle",
    "connecting": "connecting",
    "retrying_or_scope_denied": "interrupted",
    "stopped": "stopped",
    "not_connected": "unknown",
    "not_applicable": "unknown",
}


def ssi_observation(db, now: datetime) -> dict:
    snapshot = db.execute(
        select(
            DatasetSnapshotRecord.id, DatasetSnapshotRecord.as_of, DatasetSnapshotRecord.created_at,
        )
        .join(
            MarketFullSnapshotRecord,
            MarketFullSnapshotRecord.snapshot_id == DatasetSnapshotRecord.id,
        )
        .where(
            DatasetSnapshotRecord.slug == "market-full-v3",
            DatasetSnapshotRecord.status == "published",
            DatasetSnapshotRecord.as_of <= now,
        )
        .order_by(DatasetSnapshotRecord.as_of.desc(), DatasetSnapshotRecord.version.desc())
        .limit(1)
    ).one_or_none()
    market = read_market_status(db, operational=True)
    heartbeat = market.get("heartbeat_at")
    heartbeat = utc(heartbeat) if heartbeat is not None else None
    last_trade = observed_time(market.get("last_trade_at"))
    stream_state = market.get("stream_state")
    if not isinstance(stream_state, str) or stream_state not in _LIVE_STATUS:
        stream_state = None
    status = "unknown"
    if heartbeat is not None and 0 <= (now - heartbeat).total_seconds() < 30:
        if market.get("worker_running") or stream_state == "stopped":
            status = _LIVE_STATUS.get(stream_state, "unknown")
    if status == "receiving":
        if last_trade is None:
            status = "unknown"
        elif (now - last_trade).total_seconds() > 30:
            status = "idle"
    return {
        "history": {
            "status": "published" if snapshot is not None else "unknown",
            "snapshot_id": snapshot.id if snapshot is not None else None,
            "as_of": utc(snapshot.as_of) if snapshot is not None else None,
            "observed_at": utc(snapshot.created_at) if snapshot is not None else None,
            "source": "published_market_snapshot",
        },
        "realtime": {
            "status": status,
            "stream_state": stream_state,
            "last_trade_at": last_trade,
            "observed_at": heartbeat,
            "source": "market_collector",
        },
    }


@router.get("/status")
def service_status(current: Admin, db: Database) -> dict:
    now = datetime.now(UTC)
    directory = get_settings().operations_status_dir
    return {
        "checked_at": now,
        "ssi": ssi_observation(db, now),
        "financial": financial_observation(directory, now),
        "gemini": gemini_observation(directory, now),
    }
