"""Publish and validate immutable SQL scopes, without inferring legacy universes.

Only IDs, public metadata, row counts and content hashes are stored. Observations
remain in canonical Market tables. Every load verifies the pinned universe and
eligible source rows before handing the scope to a projection/executor.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.contexts.market.application.data_catalog import MarketDataScope
from app.db.models import (
    DatasetSnapshotRecord,
    InstrumentRecord,
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
    MarketFeatureRecord,
    MarketFundamentalRecord,
    MarketQueryScopeRecord,
    PriceBarRecord,
    QuoteEventRecord,
    SnapshotFeatureBuildRecord,
    SnapshotMarketRevisionRecord,
    UniverseMembershipRecord,
    UniverseVersionRecord,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

SCOPE_FORMAT = "market-query-scope-v1"
MAX_SCOPE_ROWS = 1_000_000
PINNED_SCOPE_LIMITATIONS = (
    "unrevisioned_quotes_unsupported_by_immutable_snapshot",
    "unrevisioned_fundamentals_excluded_from_immutable_snapshot",
)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _value(value: Any) -> Any:
    if isinstance(value, datetime):
        return _utc(value).isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _encoded(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _hash(value: Any) -> str:
    return hashlib.sha256(_encoded(value)).hexdigest()


def _record(row: Any) -> dict[str, Any]:
    return {column.name: _value(getattr(row, column.name)) for column in row.__table__.columns}


def _canonical_scope(scope: MarketDataScope) -> MarketDataScope:
    if scope.as_of.utcoffset() is None:
        raise ValueError("Market query scope cutoff must be timezone-aware")
    if scope.adjustment_type not in {"unadjusted", "adjusted"}:
        raise ValueError("Market query scope needs an explicit adjustment basis")
    providers = tuple(sorted(set(scope.providers)))
    if any(
        not isinstance(provider, str) or not provider.strip() or provider != provider.strip()
        for provider in providers
    ):
        raise ValueError("Market query scope providers must be explicit canonical names")
    return replace(
        scope,
        as_of=_utc(scope.as_of),
        providers=providers,
        revision_ids=tuple(sorted(set(scope.revision_ids))),
        feature_build_ids=tuple(sorted(set(scope.feature_build_ids))),
    )


def _source_rows(session: Session, scope: MarketDataScope, instrument_ids: list[str]):
    models = (
        (
            PriceBarRecord,
            [
                PriceBarRecord.revision_id.in_(scope.revision_ids),
                PriceBarRecord.adjustment_type == scope.adjustment_type,
                PriceBarRecord.ts <= scope.as_of,
            ],
        ),
        (
            QuoteEventRecord,
            [
                QuoteEventRecord.revision_id.in_(scope.revision_ids),
                QuoteEventRecord.provider.in_(scope.providers),
                QuoteEventRecord.event_time <= scope.as_of,
            ],
        ),
        (
            MarketFundamentalRecord,
            [
                MarketFundamentalRecord.revision_id.in_(scope.revision_ids),
                MarketFundamentalRecord.provider.in_(scope.providers),
                MarketFundamentalRecord.as_of <= scope.as_of,
            ],
        ),
        (
            MarketFeatureRecord,
            [
                MarketFeatureRecord.feature_build_id.in_(scope.feature_build_ids),
                MarketFeatureRecord.ts <= scope.as_of,
            ],
        ),
    )
    total = 0
    fingerprints = {}
    for model, conditions in models:
        query = (
            select(*model.__table__.columns)
            .where(
                model.instrument_id.in_(instrument_ids),
                model.available_at <= scope.as_of,
                *conditions,
            )
            .order_by(*model.__table__.primary_key.columns)
        )
        digest = hashlib.sha256()
        count = 0
        for row in session.execute(query.execution_options(yield_per=1000)).mappings():
            count += 1
            total += 1
            if total > MAX_SCOPE_ROWS:
                raise ValueError("Market query scope exceeds its immutable row budget")
            digest.update(_encoded({key: _value(value) for key, value in row.items()}))
            digest.update(b"\n")
        fingerprints[model.__tablename__] = {"row_count": count, "sha256": digest.hexdigest()}
    return fingerprints


def _manifest(session: Session, scope: MarketDataScope) -> dict[str, Any]:
    universe = session.get(UniverseVersionRecord, scope.universe_id, populate_existing=True)
    if (
        universe is None
        or universe.status != "published"
        or _utc(universe.effective_at) > scope.as_of
    ):
        raise ValueError("Pinned Market universe is not published at the cutoff")
    memberships = session.execute(
        select(UniverseMembershipRecord, InstrumentRecord)
        .join(InstrumentRecord, InstrumentRecord.id == UniverseMembershipRecord.instrument_id)
        .where(UniverseMembershipRecord.universe_version_id == scope.universe_id)
        .order_by(UniverseMembershipRecord.instrument_id)
        .execution_options(populate_existing=True)
    ).all()
    member_count = session.scalars(
        select(UniverseMembershipRecord.instrument_id).where(
            UniverseMembershipRecord.universe_version_id == scope.universe_id,
        )
    ).all()
    if not memberships or len(member_count) != len(memberships):
        raise ValueError("Pinned Market universe membership is empty or incomplete")
    members = [
        {"membership": _record(member), "instrument": _record(instrument)}
        for member, instrument in memberships
    ]
    revisions = list(
        session.scalars(
            select(MarketDataRevisionRecord)
            .where(
                MarketDataRevisionRecord.id.in_(scope.revision_ids),
            )
            .order_by(MarketDataRevisionRecord.id)
            .execution_options(populate_existing=True)
        )
    )
    if len(revisions) != len(scope.revision_ids) or any(
        row.status != "published"
        or row.provider not in scope.providers
        or _utc(row.retrieved_at) > scope.as_of
        for row in revisions
    ):
        raise ValueError("Pinned Market revisions are missing or ineligible at the cutoff")
    bases: dict[str, set[str]] = {}
    for revision_id, basis in session.execute(
        select(
            PriceBarRecord.revision_id,
            PriceBarRecord.adjustment_type,
        )
        .where(
            PriceBarRecord.revision_id.in_(scope.revision_ids),
            PriceBarRecord.available_at <= scope.as_of,
            PriceBarRecord.ts <= scope.as_of,
        )
        .distinct()
    ):
        bases.setdefault(revision_id, set()).add(basis)
    compatible = {
        row.content_hash for row in revisions if bases.get(row.id) == {scope.adjustment_type}
    }
    builds = list(
        session.scalars(
            select(MarketFeatureBuildRecord)
            .where(
                MarketFeatureBuildRecord.id.in_(scope.feature_build_ids),
            )
            .order_by(MarketFeatureBuildRecord.id)
            .execution_options(populate_existing=True)
        )
    )
    if len(builds) != len(scope.feature_build_ids) or any(
        row.status != "published"
        or row.published_at is None
        or _utc(row.published_at) > scope.as_of
        or row.input_revision_set_hash not in compatible
        for row in builds
    ):
        raise ValueError(
            "Pinned feature builds are missing, unavailable or adjustment-incompatible"
        )
    cutoff = scope.as_of.isoformat()
    return {
        "format": SCOPE_FORMAT,
        "as_of": cutoff,
        "providers": list(scope.providers),
        "revision_ids": list(scope.revision_ids),
        "feature_build_ids": list(scope.feature_build_ids),
        "adjustment_type": scope.adjustment_type,
        "universe_id": scope.universe_id,
        "universe": _record(universe),
        "membership_hash": _hash(members),
        "membership_count": len(members),
        "revisions": [_record(row) for row in revisions],
        "feature_builds": [_record(row) for row in builds],
        "observation_bounds": {
            "available_at_lte": cutoff,
            "data_time_lte": cutoff,
            "unrevisioned_observations": "excluded",
            "limitations": list(PINNED_SCOPE_LIMITATIONS),
        },
        "source_rows": _source_rows(
            session, scope, [instrument.id for _, instrument in memberships]
        ),
    }


def _scope_from_manifest(manifest: dict[str, Any], snapshot_id: str) -> MarketDataScope:
    try:
        scope = MarketDataScope(
            as_of=datetime.fromisoformat(manifest["as_of"]),
            providers=tuple(manifest["providers"]),
            revision_ids=tuple(manifest["revision_ids"]),
            feature_build_ids=tuple(manifest["feature_build_ids"]),
            universe_id=manifest["universe_id"],
            snapshot_id=snapshot_id,
            adjustment_type=manifest["adjustment_type"],
        )
        return _canonical_scope(scope)
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise ValueError("Stored Market query scope has an invalid contract") from exc


def load_market_query_scope(
    session: Session,
    snapshot_id: str,
    as_of: datetime | None = None,
) -> MarketDataScope:
    """Validate a durable pin; never synthesize universe identity for legacy IDs."""
    snapshot = session.get(DatasetSnapshotRecord, snapshot_id, populate_existing=True)
    stored = session.get(MarketQueryScopeRecord, snapshot_id, populate_existing=True)
    if snapshot is None or stored is None:
        raise LookupError("Snapshot has no durable Market SQL scope; legacy universe is unknown")
    manifest = stored.manifest
    if not isinstance(manifest, dict) or manifest.get("format") != SCOPE_FORMAT:
        raise ValueError("Unknown Market query scope format")
    digest = _hash(manifest)
    if (
        digest != stored.manifest_hash
        or snapshot.content_hash != digest
        or snapshot.id != "market-sql-" + digest
        or snapshot.status != "published"
    ):
        raise ValueError("Market query scope identity, content hash or publication state changed")
    scope = _scope_from_manifest(manifest, snapshot_id)
    if _utc(snapshot.as_of) != scope.as_of:
        raise ValueError("Market query snapshot cutoff disagrees with its scope")
    if as_of is not None:
        if as_of.utcoffset() is None:
            raise ValueError("Requested as_of must be timezone-aware")
        if _utc(as_of) < scope.as_of:
            raise ValueError("Requested as_of is earlier than the selected snapshot")
    revision_ids = set(
        session.scalars(
            select(SnapshotMarketRevisionRecord.revision_id).where(
                SnapshotMarketRevisionRecord.snapshot_id == snapshot_id,
            )
        )
    )
    build_ids = set(
        session.scalars(
            select(SnapshotFeatureBuildRecord.feature_build_id).where(
                SnapshotFeatureBuildRecord.snapshot_id == snapshot_id,
            )
        )
    )
    if revision_ids != set(scope.revision_ids) or build_ids != set(scope.feature_build_ids):
        raise ValueError("Market query snapshot associations changed")
    if _manifest(session, scope) != manifest:
        raise ValueError("Pinned Market universe, members or source content changed")
    return scope


def publish_market_query_scope(session: Session, scope: MarketDataScope) -> str:
    """Publish a current scope idempotently, without committing the caller's transaction.

    Publication deliberately excludes unrevisioned live observations. Consumers
    must retain ``PINNED_SCOPE_LIMITATIONS`` when describing quote equivalence.
    An already pinned input is validated, never republished under invented scope.
    """
    scope = _canonical_scope(scope)
    if scope.snapshot_id is not None:
        loaded = load_market_query_scope(session, scope.snapshot_id, as_of=scope.as_of)
        if loaded != scope:
            raise ValueError("Supplied Market scope contradicts its published snapshot")
        return scope.snapshot_id
    manifest = _manifest(session, scope)
    digest = _hash(manifest)
    snapshot_id = "market-sql-" + digest
    existing = session.get(DatasetSnapshotRecord, snapshot_id)
    if existing is not None:
        load_market_query_scope(session, snapshot_id)
        return snapshot_id
    now = datetime.now(UTC)
    session.add(
        DatasetSnapshotRecord(
            id=snapshot_id,
            slug="market-sql-" + digest[:48],
            version=1,
            as_of=scope.as_of,
            content_hash=digest,
            status="published",
            created_at=now,
        )
    )
    session.flush()
    session.add(
        MarketQueryScopeRecord(
            snapshot_id=snapshot_id,
            manifest=manifest,
            manifest_hash=digest,
            created_at=now,
        )
    )
    session.add_all(
        [
            SnapshotMarketRevisionRecord(snapshot_id=snapshot_id, revision_id=revision_id)
            for revision_id in scope.revision_ids
        ]
    )
    session.add_all(
        [
            SnapshotFeatureBuildRecord(snapshot_id=snapshot_id, feature_build_id=build_id)
            for build_id in scope.feature_build_ids
        ]
    )
    session.flush()
    return snapshot_id
