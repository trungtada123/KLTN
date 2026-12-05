"""Persist technical versions without rewriting the original price revision."""

import hashlib
import json
from dataclasses import asdict
from datetime import UTC, datetime

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.contexts.market.application.technical_series import FEATURE_SET_VERSION, technical_series
from app.db.models import (
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
    MarketFeatureRecord,
    MarketSymbolSyncRecord,
    PriceBarRecord,
)

_CONFIG_HASH = hashlib.sha256(
    json.dumps({"feature_set_version": FEATURE_SET_VERSION}, sort_keys=True).encode()
).hexdigest()


def get_feature_build(db, source_hash, retrieved_at, *, published):
    build = db.scalar(
        select(MarketFeatureBuildRecord).where(
            MarketFeatureBuildRecord.feature_set_version == FEATURE_SET_VERSION,
            MarketFeatureBuildRecord.input_revision_set_hash == source_hash,
            MarketFeatureBuildRecord.config_hash == _CONFIG_HASH,
        )
    )
    if build is None:
        key = json.dumps(
            {"revision": source_hash, "config": _CONFIG_HASH}, sort_keys=True, separators=(",", ":")
        )
        build = MarketFeatureBuildRecord(
            id="mfb_" + hashlib.sha256(key.encode()).hexdigest()[:28],
            feature_set_version=FEATURE_SET_VERSION,
            input_revision_set_hash=source_hash,
            config_hash=_CONFIG_HASH,
            code_commit="market-technicals-v2",
            status="published" if published else "staged",
            published_at=retrieved_at if published else None,
        )
        db.add(build)
        db.flush()
    return build


def upgrade_market_feature_builds(engine, instrument_ids):
    with Session(engine) as db:
        pending = db.scalars(
            select(MarketSymbolSyncRecord.instrument_id)
            .outerjoin(MarketFeatureBuildRecord,
                       MarketSymbolSyncRecord.feature_build_id == MarketFeatureBuildRecord.id)
            .where(
                MarketSymbolSyncRecord.instrument_id.in_(instrument_ids),
                MarketSymbolSyncRecord.status == "ready",
                MarketFeatureBuildRecord.feature_set_version.is_distinct_from(FEATURE_SET_VERSION),
            )
        ).all()
    for instrument_id in pending:
        with Session(engine) as db, db.begin():
            state = db.get(MarketSymbolSyncRecord, instrument_id, with_for_update=True)
            revision = db.get(MarketDataRevisionRecord, state.revision_id)
            if state.status != "ready" or revision is None or revision.status != "published":
                continue
            bars = db.scalars(select(PriceBarRecord).where(
                PriceBarRecord.instrument_id == instrument_id,
                PriceBarRecord.revision_id == revision.id,
                PriceBarRecord.timeframe == "1D",
            ).order_by(PriceBarRecord.ts)).all()
            if not bars:
                continue
            build = get_feature_build(db, revision.content_hash, datetime.now(UTC), published=True)
            existing = set(db.scalars(select(MarketFeatureRecord.ts).where(
                MarketFeatureRecord.instrument_id == instrument_id,
                MarketFeatureRecord.feature_build_id == build.id,
                MarketFeatureRecord.timeframe == "1D",
            )))
            rows = [
                {
                    "instrument_id": instrument_id, "feature_build_id": build.id,
                    "timeframe": "1D", "ts": bar.ts, "available_at": bar.available_at, **asdict(tech),
                }
                for bar, tech in zip(bars, technical_series(bars), strict=True)
                if bar.ts not in existing
            ]
            if rows:
                db.execute(insert(MarketFeatureRecord.__table__), rows)
            state.feature_build_id = build.id
