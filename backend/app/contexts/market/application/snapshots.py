"""Create and validate immutable market dataset manifests.

Snapshots reference revisions and feature builds instead of copying their rows.
That keeps one canonical copy of each bar while making backtest inputs
explicit, auditable and point-in-time.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from app.db.models import (
    DatasetSnapshotRecord,
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
    SnapshotFeatureBuildRecord,
    SnapshotMarketRevisionRecord,
)
from sqlalchemy import select
from sqlalchemy.orm import Session


def market_utc(value: datetime) -> datetime:
    """Treat timezone-naive database values as UTC at the persistence boundary."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _snapshot_hash(
    *,
    snapshot_id: str,
    as_of: datetime,
    revision: MarketDataRevisionRecord,
    feature_build: MarketFeatureBuildRecord,
) -> str:
    payload = {
        "snapshot_id": snapshot_id,
        "as_of": as_of.isoformat(),
        "revision_id": revision.id,
        "revision_content_hash": revision.content_hash,
        "feature_build_id": feature_build.id,
        "feature_config_hash": feature_build.config_hash,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def publish_market_snapshot(
    session: Session,
    *,
    snapshot_id: str,
    revision_id: str,
    feature_build_id: str,
    as_of: datetime,
    slug: str = "market",
    version: int = 1,
) -> DatasetSnapshotRecord:
    """Create an immutable market snapshot or validate the existing one.

    Re-running the same publication is idempotent. Reusing an ID for a
    different revision/config is rejected so a backtest can never silently
    change its input underneath the same snapshot name.
    """

    if as_of.tzinfo is None:
        raise ValueError("snapshot as_of must be timezone-aware")
    normalized_as_of = as_of.astimezone(UTC)
    revision = session.get(MarketDataRevisionRecord, revision_id)
    if revision is None or revision.status != "published":
        raise LookupError("published market revision is required")
    feature_build = session.get(MarketFeatureBuildRecord, feature_build_id)
    if feature_build is None or feature_build.status != "published":
        raise LookupError("published market feature build is required")
    if feature_build.input_revision_set_hash != revision.content_hash:
        raise ValueError("feature build does not belong to the selected market revision")
    if market_utc(revision.retrieved_at) > normalized_as_of:
        raise ValueError("market revision was retrieved after snapshot as_of")
    if (
        feature_build.published_at is not None
        and market_utc(feature_build.published_at) > normalized_as_of
    ):
        raise ValueError("market feature build was published after snapshot as_of")
    content_hash = _snapshot_hash(
        snapshot_id=snapshot_id,
        as_of=normalized_as_of,
        revision=revision,
        feature_build=feature_build,
    )
    snapshot = session.get(DatasetSnapshotRecord, snapshot_id)
    if snapshot is not None:
        if snapshot.content_hash != content_hash or snapshot.status != "published":
            raise ValueError("dataset snapshot already exists with different content")
        return snapshot

    snapshot = DatasetSnapshotRecord(
        id=snapshot_id,
        slug=slug,
        version=version,
        as_of=normalized_as_of,
        content_hash=content_hash,
        status="published",
        created_at=datetime.now(UTC),
    )
    session.add(snapshot)
    session.flush()
    session.add(SnapshotMarketRevisionRecord(snapshot_id=snapshot_id, revision_id=revision_id))
    session.add(
        SnapshotFeatureBuildRecord(snapshot_id=snapshot_id, feature_build_id=feature_build_id)
    )
    session.flush()
    return snapshot


def snapshot_revision_ids(session: Session, snapshot_id: str) -> set[str]:
    """Return the published revisions referenced by one snapshot."""

    snapshot = session.get(DatasetSnapshotRecord, snapshot_id)
    if snapshot is None or snapshot.status != "published":
        raise LookupError("published dataset snapshot was not found")
    return set(
        session.scalars(
            select(SnapshotMarketRevisionRecord.revision_id).where(
                SnapshotMarketRevisionRecord.snapshot_id == snapshot_id
            )
        ).all()
    )


def snapshot_as_of(session: Session, snapshot_id: str) -> datetime:
    """Return the immutable point-in-time boundary for a published snapshot."""

    snapshot = session.get(DatasetSnapshotRecord, snapshot_id)
    if snapshot is None or snapshot.status != "published":
        raise LookupError("published dataset snapshot was not found")
    return market_utc(snapshot.as_of)


def snapshot_feature_build_ids(session: Session, snapshot_id: str) -> set[str]:
    """Return the feature builds pinned by a published snapshot."""

    snapshot_as_of(session, snapshot_id)
    return set(
        session.scalars(
            select(SnapshotFeatureBuildRecord.feature_build_id).where(
                SnapshotFeatureBuildRecord.snapshot_id == snapshot_id
            )
        ).all()
    )
