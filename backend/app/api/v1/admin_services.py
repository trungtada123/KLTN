"""Operator-only readout of published data and passive service observations."""

import json
import re
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
from fastapi import APIRouter
from sqlalchemy import select

from app.api.v1.admin_financial_etl import read_financial_etl
from app.api.v1.health import read_ssi_history
from app.api.v1.market_full import read_market_status
from app.contexts.news.infrastructure.worker_control import read_worker_control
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

_TELEGRAM_STATES = {
    "polling", "reconnecting", "stopped", "failed", "unauthorized", "conflict", "webhook_conflict",
}


def main_market_status(base_url: str | None) -> dict:
    if base_url:
        try:
            with httpx.Client(timeout=2, trust_env=False, follow_redirects=False) as client:
                response = client.get(f"{base_url.rstrip('/')}/api/v1/market/full/status")
                response.raise_for_status()
                enabled = response.json().get("enabled")
                if type(enabled) is bool:
                    return {"enabled": enabled, "source": "main_api"}
        except (httpx.HTTPError, ValueError, AttributeError):
            pass
    return {"enabled": None, "source": "unconfirmed"}


def telegram_observation(directory: Path | None, now: datetime) -> dict:
    unknown = {
        "status": "unknown", "observed_at": None, "active_updates": None, "failed_updates": None,
    }
    if directory is None:
        return unknown
    observations = []
    try:
        for path in directory.glob("state-*.status.json"):
            if not re.fullmatch(r"state-[0-9]{6,20}\.status\.json", path.name):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            try:
                with path.open("rb") as stream:
                    raw = stream.read(4097)
                if len(raw) > 4096:
                    continue
                payload = json.loads(raw)
            except (OSError, ValueError, RecursionError):
                continue
            if not isinstance(payload, dict):
                continue
            timestamp = observed_time(payload.get("updated_at"))
            state = payload.get("state")
            if not timestamp or timestamp > now or not isinstance(state, str):
                continue
            if state not in _TELEGRAM_STATES:
                continue
            updates = payload.get("active_updates")
            failures = payload.get("failed_updates")
            fresh = (now - timestamp).total_seconds() <= 120
            observations.append({
                "status": state if fresh else "stale",
                "observed_at": timestamp,
                "active_updates": updates if fresh and type(updates) is int and updates >= 0 else None,
                "failed_updates": failures if fresh and type(failures) is int and failures >= 0 else None,
            })
    except OSError:
        return unknown
    return max(observations, key=lambda item: item["observed_at"]) if observations else unknown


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
    settings = get_settings()
    directory = settings.operations_status_dir
    prefect = read_financial_etl(settings)
    rss = read_worker_control(db)
    return {
        "checked_at": now,
        "ssi": ssi_observation(db, now),
        "financial": financial_observation(directory, now),
        "prefect": {key: prefect[key] for key in (
            "configured", "runner", "last_polled_at", "schedule", "latest_run",
        )},
        "telegram": telegram_observation(settings.admin_telegram_state_dir, now),
        "rss": {key: rss[key] for key in (
            "status", "heartbeat_at", "interval_seconds", "next_due_at",
        )},
        "gemini": gemini_observation(directory, now),
    }
