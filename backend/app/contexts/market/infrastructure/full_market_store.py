"""Durable whole-market discovery, checkpoints, manifests and quote projection."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.db.models import (
    DatasetSnapshotRecord,
    InstrumentRecord,
    MarketEtlRunRecord,
    MarketFullSnapshotRecord,
    MarketLatestQuoteRecord,
    MarketRuntimeRecord,
    MarketSymbolSyncRecord,
    PriceBarRecord,
    QuoteEventRecord,
    SnapshotFeatureBuildRecord,
    SnapshotMarketRevisionRecord,
    UniverseMembershipRecord,
    UniverseVersionRecord,
)
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.orm import Session

FULL_SLUG = "ssi-market-all"
PROVIDER = "ssi-fcdata-v3"
LOCK_ID = 73732711


def utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


def known_stocks(engine, closed_day):
    """Use verified Stock metadata for active or recently synced instruments."""
    recent_start = (closed_day - timedelta(days=7)).isoformat()
    with Session(engine) as db:
        rows = db.execute(
            select(InstrumentRecord, MarketSymbolSyncRecord)
            .join(MarketSymbolSyncRecord)
            .where(
                InstrumentRecord.exchange.in_(("HOSE", "HNX", "UPCOM")),
                or_(
                    InstrumentRecord.active.is_(True),
                    MarketSymbolSyncRecord.last_history_end.between(
                        recent_start, closed_day.isoformat()
                    ),
                ),
            )
        ).all()
    stocks = {}
    ambiguous = set()
    for instrument, checkpoint in rows:
        if checkpoint.quality.get("asset_type") != "Stock":
            continue
        ticker = instrument.ticker
        if ticker in stocks:
            ambiguous.add(ticker)
        stocks[ticker] = {
            "exchange": instrument.exchange,
            "source_board": instrument.exchange,
            "name": instrument.company_name,
            "sector": instrument.sector,
            "asset_type": "Stock",
        }
    return {ticker: meta for ticker, meta in stocks.items() if ticker not in ambiguous}


def published_stock_scope(engine, now):
    """Read the last published full-market scope without changing listing state."""
    with Session(engine) as db:
        scope = db.execute(
            select(DatasetSnapshotRecord.id, UniverseVersionRecord)
            .select_from(DatasetSnapshotRecord)
            .join(MarketFullSnapshotRecord)
            .join(UniverseVersionRecord)
            .where(
                DatasetSnapshotRecord.slug == "market-full-v3",
                DatasetSnapshotRecord.status == "published",
                DatasetSnapshotRecord.as_of <= now,
                UniverseVersionRecord.slug == FULL_SLUG,
                UniverseVersionRecord.status == "published",
                UniverseVersionRecord.effective_at <= DatasetSnapshotRecord.as_of,
            )
            .order_by(DatasetSnapshotRecord.as_of.desc(), DatasetSnapshotRecord.version.desc())
            .limit(1)
        ).one_or_none()
        if scope is None:
            return None
        snapshot_id, universe = scope
        rows = db.execute(
            select(InstrumentRecord, MarketSymbolSyncRecord)
            .join(UniverseMembershipRecord)
            .join(MarketSymbolSyncRecord)
            .where(
                UniverseMembershipRecord.universe_version_id == universe.id,
                InstrumentRecord.active.is_(True),
                InstrumentRecord.exchange.in_(("HOSE", "HNX", "UPCOM")),
            )
        ).all()
        stocks = {
            instrument.ticker: {
                "instrument_id": instrument.id,
                "exchange": instrument.exchange,
                "source_board": instrument.exchange,
                "name": instrument.company_name,
                "sector": instrument.sector,
                "asset_type": "Stock",
            }
            for instrument, checkpoint in rows
            if checkpoint.quality.get("asset_type") == "Stock"
        }
        return snapshot_id, universe.id, utc(universe.effective_at), stocks


def save_discovery(engine, master, now):
    if not master:
        raise ValueError("empty_master")
    if any(
        m.get("asset_type") != "Stock" or m.get("exchange") not in {"HOSE", "HNX", "UPCOM"}
        for m in master.values()
    ):
        raise ValueError("stock_only_universe_required")
    with Session(engine, expire_on_commit=False) as db:
        records = {r.ticker: r for r in db.scalars(select(InstrumentRecord)).all()}
        for ticker, meta in master.items():
            row = records.get(ticker)
            if row is None:
                row = InstrumentRecord(
                    id=str(uuid4()),
                    ticker=ticker,
                    exchange=meta["exchange"],
                    company_name=meta["name"],
                    sector=meta.get("sector") or "Unclassified",
                    currency="VND",
                    active=True,
                )
                db.add(row)
                records[ticker] = row
            else:
                row.exchange = meta["exchange"]
                row.company_name = meta["name"]
                row.sector = meta.get("sector") or "Unclassified"
                row.active = True
        # The caller reconciles known-stock omissions before deactivation.
        for ticker, row in records.items():
            if row.exchange in {"HOSE", "HNX", "UPCOM", "DERIVATIVES"} and ticker not in master:
                row.active = False
        digest = fingerprint(master)
        universe = db.scalar(
            select(UniverseVersionRecord).where(
                UniverseVersionRecord.slug == FULL_SLUG,
                UniverseVersionRecord.content_hash == digest,
            )
        )
        db.flush()
        if universe is None:
            version = (
                db.scalar(
                    select(func.max(UniverseVersionRecord.version)).where(
                        UniverseVersionRecord.slug == FULL_SLUG
                    )
                )
                or 0
            ) + 1
            universe = UniverseVersionRecord(
                id=str(uuid4()),
                slug=FULL_SLUG,
                version=version,
                effective_at=now,
                criteria_json={
                    "source": PROVIDER,
                    "selection": "all_provider_stocks_only",
                    "asset_type": "Stock",
                    "boards": ["HOSE", "HNX", "UPCOM"],
                },
                content_hash=digest,
                status="published",
            )
            db.add(universe)
            db.flush()
            for rank, ticker in enumerate(sorted(master), 1):
                db.add(
                    UniverseMembershipRecord(
                        universe_version_id=universe.id,
                        instrument_id=records[ticker].id,
                        rank=rank,
                        inclusion_reason=(
                            master[ticker].get("inclusion_reason") or "SSI full board discovery"
                        ),
                    )
                )
        for ticker in master:
            checkpoint = db.get(MarketSymbolSyncRecord, records[ticker].id)
            if checkpoint is None:
                db.add(
                    MarketSymbolSyncRecord(
                        instrument_id=records[ticker].id,
                        status="pending",
                        quality={"asset_type": master[ticker].get("asset_type", "UNKNOWN")},
                    )
                )
            else:
                checkpoint.quality = {
                    **checkpoint.quality,
                    "asset_type": master[ticker].get("asset_type", "UNKNOWN"),
                }
        db.commit()
        return universe.id, {t: records[t].id for t in master}


def checkpoints(engine, ids):
    with Session(engine) as db:
        return {
            r.instrument_id: {c.name: getattr(r, c.name) for c in r.__table__.columns}
            for r in db.scalars(
                select(MarketSymbolSyncRecord).where(MarketSymbolSyncRecord.instrument_id.in_(ids))
            ).all()
        }


def runtime(engine, data):
    with Session(engine) as db:
        row = db.get(MarketRuntimeRecord, "full-market", with_for_update=True)
        if row is None:
            row = MarketRuntimeRecord(id="full-market", heartbeat_at=datetime.now(UTC), data={})
            db.add(row)
        row.heartbeat_at = datetime.now(UTC)
        # A heartbeat may have captured its dict before begin_run committed.
        # Keep the durable receipt link rather than overwriting it with stale state.
        active = row.data.get("active_run_id")
        row.data = {
            **json.loads(json.dumps(data, default=str)),
            **({"active_run_id": active} if active else {}),
        }
        db.commit()


def recover_interrupted(engine):
    """Called only after acquiring the exclusive collector database lock."""
    with Session(engine) as db:
        previous = db.get(MarketRuntimeRecord, "full-market")
        run_id = (
            (previous.data.get("active_run_id") or previous.data.get("run_id"))
            if previous
            else None
        )
        receipt = db.get(MarketEtlRunRecord, run_id) if run_id else None
        if receipt is not None and receipt.status == "running":
            receipt.status = "failed"
            receipt.error_code = "collector_interrupted"
            receipt.finished_at = datetime.now(UTC)
            db.commit()


def coverage(engine, ids):
    with Session(engine) as db:
        rows = db.execute(
            select(
                MarketSymbolSyncRecord.status, func.count(), func.sum(MarketSymbolSyncRecord.rows)
            )
            .where(MarketSymbolSyncRecord.instrument_id.in_(ids))
            .group_by(MarketSymbolSyncRecord.status)
        ).all()
        result = {
            "ready_count": 0,
            "no_data_count": 0,
            "failed_count": 0,
            "pending_count": 0,
            "history_rows": 0,
        }
        for status, count, total in rows:
            key = {"ready": "ready_count", "no_data": "no_data_count", "retry": "failed_count"}.get(
                status, "pending_count"
            )
            result[key] += count
            result["history_rows"] += total or 0
        return result


def store_symbol(engine, ticker, instrument_id, bars, end, now, *, full, quality, history_days):
    from app.workers.market import _persist_history

    with Session(engine, autoflush=False, expire_on_commit=False) as db:
        state = db.get(MarketSymbolSyncRecord, instrument_id)
        if bars:
            result = _persist_history(
                db,
                histories={ticker: bars},
                tickers=(ticker,),
                history_days=history_days,
                retrieved_at=now,
                failed_tickers={},
                provider=PROVIDER,
                protocol="v3",
                publish=False,
            )
            state.revision_id = result["revision_id"]
            state.feature_build_id = result["feature_build_id"]
            state.status = "ready"
            # Historical close is explicitly not an observed realtime trade.
            last = bars[-1]
            previous = bars[-2].close if len(bars) > 1 else None
            projection = {
                "instrument_id": instrument_id,
                "event_time": last.timestamp,
                "available_at": now,
                "price": last.close,
                "volume": last.volume,
                "ref_price": previous,
                "channel": "historical_close",
            }
            upsert_latest(db, [projection])
        else:
            result = {"bars_inserted": 0, "features_inserted": 0}
            state.status = "no_data"
            state.revision_id = None
            state.feature_build_id = None
        state.rows = len(bars)
        state.last_history_end = end.date().isoformat()
        state.last_success_at = now
        if full:
            state.last_full_at = now
        state.attempts = 0
        state.error_code = None
        state.next_retry_at = None
        state.quality = quality
        state.quality = {
            **quality,
            "rejected_count": quality.get(
                "retained_rejected_count", quality.get("rejected_count", 0)
            ),
            "retained_start": bars[0].timestamp.isoformat() if bars else None,
            "retained_end": bars[-1].timestamp.isoformat() if bars else None,
        }
        db.commit()
        return result


def store_failure(engine, instrument_id, code, now, base_delay):
    with Session(engine) as db:
        row = db.get(MarketSymbolSyncRecord, instrument_id)
        row.attempts += 1
        row.status = "retry"
        row.error_code = code
        row.next_retry_at = now + timedelta(
            seconds=min(3600, base_delay * (2 ** min(row.attempts - 1, 6)))
        )
        db.commit()


def old_history(engine, ticker, revision_id):
    if not revision_id:
        return []
    from app.contexts.market.domain.models import PriceBar

    with Session(engine) as db:
        instrument = db.scalar(select(InstrumentRecord).where(InstrumentRecord.ticker == ticker))
        rows = db.scalars(
            select(PriceBarRecord)
            .where(
                PriceBarRecord.instrument_id == instrument.id,
                PriceBarRecord.revision_id == revision_id,
                PriceBarRecord.timeframe == "1D",
            )
            .order_by(PriceBarRecord.ts)
        ).all()
        return [
            PriceBar(
                ticker,
                utc(r.ts),
                r.open,
                r.high,
                r.low,
                r.close,
                r.volume,
                utc(r.available_at),
                r.value,
            )
            for r in rows
        ]


def publish_full(engine, universe_id, mapping, end, *, finalize=None):
    with Session(engine, expire_on_commit=False) as db:
        states = db.scalars(
            select(MarketSymbolSyncRecord).where(
                MarketSymbolSyncRecord.instrument_id.in_(mapping.values())
            )
        ).all()
        if len(states) != len(mapping) or any(
            r.status not in {"ready", "no_data"} or r.last_history_end != end.date().isoformat()
            for r in states
        ):
            if finalize:
                finalize(db, None)
                db.commit()
            return None
        by_id = {v: k for k, v in mapping.items()}
        manifest = {
            "format": "full-market-v1",
            "universe_id": universe_id,
            "expected_count": len(mapping),
            "symbols": {
                by_id[r.instrument_id]: {
                    "status": r.status,
                    "rows": r.rows,
                    "revision_id": r.revision_id,
                    "feature_build_id": r.feature_build_id,
                    "asset_type": r.quality.get("asset_type", "UNKNOWN"),
                    "rejected_count": r.quality.get("rejected_count", 0),
                    "quality_status": r.quality.get("status", "accepted"),
                    "quarantine_hash": fingerprint(r.quality.get("quarantined_rows", [])),
                    "start": r.quality.get("retained_start"),
                    "end": r.quality.get("retained_end"),
                }
                for r in states
            },
            "history_end": end.date().isoformat(),
            "availability_policy": "observed_at_retrieval",
        }
        digest = fingerprint(manifest)
        sid = "market-full-v3-" + digest[:24]
        if db.get(DatasetSnapshotRecord, sid):
            if finalize:
                finalize(db, sid)
                db.commit()
            return sid
        version = (
            db.scalar(
                select(func.max(DatasetSnapshotRecord.version)).where(
                    DatasetSnapshotRecord.slug == "market-full-v3"
                )
            )
            or 0
        ) + 1
        now = datetime.now(UTC)
        db.add(
            DatasetSnapshotRecord(
                id=sid,
                slug="market-full-v3",
                version=version,
                as_of=now,
                content_hash=digest,
                status="published",
                created_at=now,
            )
        )
        db.flush()
        for revision in sorted({r.revision_id for r in states if r.revision_id}):
            db.add(SnapshotMarketRevisionRecord(snapshot_id=sid, revision_id=revision))
        for feature in sorted({r.feature_build_id for r in states if r.feature_build_id}):
            db.add(SnapshotFeatureBuildRecord(snapshot_id=sid, feature_build_id=feature))
        db.add(
            MarketFullSnapshotRecord(snapshot_id=sid, universe_id=universe_id, manifest=manifest)
        )
        if finalize:
            finalize(db, sid)
        db.commit()
        return sid


def upsert_latest(db, values):
    if not values:
        return
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    statement = insert(MarketLatestQuoteRecord).values(values)
    excluded = statement.excluded
    current = MarketLatestQuoteRecord
    statement = statement.on_conflict_do_update(
        index_elements=["instrument_id"],
        set_={
            k: getattr(excluded, k)
            for k in ["event_time", "available_at", "price", "volume", "ref_price", "channel"]
        },
        where=or_(
            excluded.event_time > current.event_time,
            and_(
                excluded.event_time == current.event_time,
                or_(
                    # Provider corrections to a daily close may reduce volume.
                    # Compare observation time instead of treating them as ticks.
                    and_(
                        excluded.channel == "historical_close",
                        current.channel == "historical_close",
                        excluded.available_at >= current.available_at,
                    ),
                    and_(
                        excluded.channel != "historical_close",
                        or_(
                            current.channel == "historical_close",
                            excluded.volume >= current.volume,
                        ),
                    ),
                ),
            ),
        ),
    )
    db.execute(statement)


def flush_quotes(engine, events, mapping, references):
    from app.workers.market import _persist_quotes

    with Session(engine, expire_on_commit=False) as db:
        count = _persist_quotes(db, events, provider=PROVIDER, commit=False)
        values = []
        for ticker, quote, _ in events:
            values.append(
                {
                    "instrument_id": mapping[ticker],
                    "event_time": quote.event_time,
                    "available_at": quote.available_at,
                    "price": quote.price,
                    "volume": quote.volume,
                    "ref_price": references.get(ticker),
                    "channel": quote.channel,
                }
            )
        upsert_latest(db, values)
        db.commit()
        return count


def prune_quotes(engine, days):
    cutoff = datetime.now(UTC) - timedelta(days=days)
    total = 0
    with Session(engine) as db:
        for _ in range(50):
            ids = (
                select(QuoteEventRecord.id)
                .where(
                    QuoteEventRecord.revision_id.is_(None), QuoteEventRecord.available_at < cutoff
                )
                .limit(20000)
            )
            result = db.execute(delete(QuoteEventRecord).where(QuoteEventRecord.id.in_(ids)))
            db.commit()
            total += result.rowcount
            if result.rowcount < 20000:
                break
        return total
