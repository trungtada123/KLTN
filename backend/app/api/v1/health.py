import os

from fastapi import APIRouter, HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.db.models import DatasetSnapshotRecord, UniverseVersionRecord
from app.db.session import _session_factory

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
def ready() -> dict[str, str]:
    """Report readiness only after the selected data profile is queryable."""

    mode = os.getenv("MARKET_DATA_MODE", "fixture").lower()
    if mode != "database":
        return {"status": "ready", "mode": "fixture", "dataset_snapshot_id": "fixture-core-v0"}

    snapshot_id = os.getenv("MARKET_DATA_SNAPSHOT_ID")
    try:
        factory = _session_factory(get_settings().database_url)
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
