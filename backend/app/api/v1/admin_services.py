"""Operator-only readout of published data and passive service observations."""

from datetime import UTC, date, datetime

from fastapi import APIRouter
from sqlalchemy import select

from app.api.v1.health import read_ssi_history
from app.api.v1.market_full import read_market_status
from app.core.admin_security import Admin, Database, utc
from app.core.config import get_settings
from app.core.operations_status import financial_observation, gemini_observation, observed_time
from app.db.models import MarketFullSnapshotRecord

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


def ssi_observation(db, now: datetime, *, market: dict | None = None) -> dict:
    snapshot, history_ready = read_ssi_history(db, now)
    if market is None:
        market = read_market_status(db, operational=True)
    closed_session = None
    if snapshot is not None:
        history_end = db.scalar(
            select(MarketFullSnapshotRecord.manifest["history_end"].as_string())
            .where(MarketFullSnapshotRecord.snapshot_id == snapshot.id)
        )
        if isinstance(history_end, str) and len(history_end) == 10:
            try:
                parsed = date.fromisoformat(history_end)
            except ValueError:
                pass
            else:
                if parsed.isoformat() == history_end:
                    closed_session = history_end
    heartbeat = market.get("heartbeat_at")
    heartbeat = utc(heartbeat) if heartbeat is not None else None
    if heartbeat is not None and heartbeat > now:
        heartbeat = None
    last_trade = observed_time(market.get("last_trade_at"))
    if last_trade is not None and last_trade > now:
        last_trade = None
    stream_state = market.get("stream_state")
    if not isinstance(stream_state, str) or stream_state not in _LIVE_STATUS:
        stream_state = None
    status = "unknown"
    if heartbeat is not None and (now - heartbeat).total_seconds() < 30:
        if market.get("worker_running") or stream_state == "stopped":
            status = _LIVE_STATUS.get(stream_state, "unknown")
    if status == "receiving":
        if last_trade is None:
            status = "unknown"
        elif (now - last_trade).total_seconds() > 30:
            status = "idle"
    return {
        "history": {
            "status": "published" if history_ready else "unknown",
            "snapshot_id": snapshot.id if snapshot is not None else None,
            "as_of": utc(snapshot.as_of) if snapshot is not None else None,
            "closed_session": closed_session,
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
