import os
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.contexts.market.infrastructure.full_market_store import PROVIDER as FULL_MARKET_PROVIDER
from app.core.config import get_settings
from app.db.models import (
    DatasetSnapshotRecord,
    MarketDataRevisionRecord,
    MarketFullSnapshotRecord,
    PriceBarRecord,
    SnapshotMarketRevisionRecord,
    UniverseMembershipRecord,
    UniverseVersionRecord,
)
from app.db.session import _session_factory

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def read_ssi_history(session: Session, now: datetime):
    """Return the latest published snapshot and whether its SSI history is queryable."""
    snapshot = session.execute(
        select(
            DatasetSnapshotRecord.id,
            DatasetSnapshotRecord.as_of,
            DatasetSnapshotRecord.created_at,
            MarketFullSnapshotRecord.universe_id,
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
    if snapshot is None:
        return None, False

    history_id = session.scalar(
        select(PriceBarRecord.id)
        .join(
            MarketDataRevisionRecord,
            PriceBarRecord.revision_id == MarketDataRevisionRecord.id,
        )
        .join(
            SnapshotMarketRevisionRecord,
            SnapshotMarketRevisionRecord.revision_id == MarketDataRevisionRecord.id,
        )
        .join(
            UniverseMembershipRecord,
            UniverseMembershipRecord.instrument_id == PriceBarRecord.instrument_id,
        )
        .join(UniverseVersionRecord)
        .where(
            SnapshotMarketRevisionRecord.snapshot_id == snapshot.id,
            UniverseVersionRecord.id == snapshot.universe_id,
            UniverseVersionRecord.status == "published",
            UniverseVersionRecord.effective_at <= snapshot.as_of,
            MarketDataRevisionRecord.provider == FULL_MARKET_PROVIDER,
            MarketDataRevisionRecord.status == "published",
            MarketDataRevisionRecord.retrieved_at <= snapshot.as_of,
            PriceBarRecord.timeframe == "1D",
            PriceBarRecord.available_at <= snapshot.as_of,
            PriceBarRecord.ts <= snapshot.as_of,
        )
        .limit(1)
    )
    return snapshot, history_id is not None


def _full_market_ready(database_url: str) -> dict[str, str]:
    try:
        with _session_factory(database_url)() as session:
            snapshot, history_ready = read_ssi_history(session, datetime.now(UTC))
            if snapshot is None:
                raise LookupError("Published Full Market snapshot is missing")
            if not history_ready:
                raise LookupError("Published Full Market snapshot has no queryable SSI history")
    except LookupError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Full Market database is unavailable") from exc
    return {
        "status": "ready",
        "mode": "live",
        "provider": "ssi-fcdata",
        "dataset_snapshot_id": snapshot.id,
        "market_data": "published_history",
    }


@router.get("/ready")
def ready() -> dict[str, str]:
    """Report readiness only after the selected data profile is queryable."""

    settings = get_settings()
    mode = os.getenv("MARKET_DATA_MODE", settings.market_data_mode).lower()
    if mode == "live":
        from app.api.v1.credentials import _global_fcdata_credentials
        from app.contexts.market.infrastructure.ssi_client import SsiContractError

        try:
            configured = _global_fcdata_credentials() is not None
        except SsiContractError:
            configured = False
        if not settings.ssi_live_enabled or not configured:
            raise HTTPException(
                status_code=503,
                detail="SSI FCData credentials are required; fixture fallback is disabled",
            )
        if settings.market_auto_enabled:
            return _full_market_ready(settings.database_url)
        from app.api.v1.market import ingestion_status

        observed = ingestion_status()
        if not observed["history_bars"] or not observed["quote_events"]:
            raise HTTPException(
                status_code=503,
                detail="SSI is configured but real history and quotes have not been ingested",
            )
        return {"status": "ready", "mode": "live", "provider": "ssi-fcdata"}
    if mode != "database":
        return {"status": "ready", "mode": "fixture", "dataset_snapshot_id": "fixture-core-v0"}

    snapshot_id = os.getenv("MARKET_DATA_SNAPSHOT_ID")
    try:
        factory = _session_factory(settings.database_url)
        with factory() as session:
            session.execute(text("SELECT 1"))
            universe = session.scalar(
                select(UniverseVersionRecord.id).where(
                    UniverseVersionRecord.slug == "popular-50",
                    UniverseVersionRecord.version == 1,
                    UniverseVersionRecord.status == "published",
                )
            )
            if universe is None:
                raise LookupError("published market universe is missing")
            snapshot_query = select(DatasetSnapshotRecord.id).where(
                DatasetSnapshotRecord.status == "published"
            )
            if snapshot_id:
                snapshot_query = snapshot_query.where(DatasetSnapshotRecord.id == snapshot_id)
            else:
                snapshot_query = snapshot_query.order_by(DatasetSnapshotRecord.created_at.desc())
            resolved_snapshot_id = session.scalar(snapshot_query.limit(1))
            if resolved_snapshot_id is None:
                raise LookupError("published market snapshot is missing")
    except (LookupError, SQLAlchemyError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "status": "ready",
        "mode": "database",
        "dataset_snapshot_id": resolved_snapshot_id,
    }
