"""Durable whole-market discovery, checkpoints, manifests and quote projection."""

import json
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.contexts.shared.fingerprints import canonical_payload_sha256
from app.db.models import (
    DatasetSnapshotRecord,
    InstrumentRecord,
    MarketEtlRunRecord,
    MarketFullSnapshotRecord,
    MarketLatestQuoteRecord,
    MarketRuntimeRecord,
    MarketSessionReferenceRecord,
    MarketSymbolSyncRecord,
    PriceBarRecord,
    QuoteEventRecord,
    SnapshotFeatureBuildRecord,
    SnapshotMarketRevisionRecord,
    UniverseMembershipRecord,
    UniverseVersionRecord,
)
from sqlalchemy import Date, and_, cast, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

FULL_SLUG = "ssi-market-all"
FULL_SNAPSHOT_SLUG = "market-full-v3"
RECONCILED_SLUG = "ssi-market-reconciled"
RECONCILED_SNAPSHOT_SLUG = "market-reconciled-v1"
PROVIDER = "ssi-fcdata-v3"
LOCK_ID = 73732711
VN = ZoneInfo("Asia/Ho_Chi_Minh")


def utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def fingerprint(value):
    return canonical_payload_sha256(value)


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
                DatasetSnapshotRecord.slug == FULL_SNAPSHOT_SLUG,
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


def _publish_universe(db, slug, content, members, criteria, now):
    digest = fingerprint(content)
    universe = db.scalar(
        select(UniverseVersionRecord).where(
            UniverseVersionRecord.slug == slug,
            UniverseVersionRecord.content_hash == digest,
        )
    )
    if universe is not None:
        return universe.id
    version = (
        db.scalar(select(func.max(UniverseVersionRecord.version)).where(UniverseVersionRecord.slug == slug))
        or 0
    ) + 1
    universe = UniverseVersionRecord(
        id=str(uuid4()), slug=slug, version=version, effective_at=now,
        criteria_json=criteria, content_hash=digest, status="published",
    )
    db.add(universe)
    db.flush()
    for rank, ticker in enumerate(sorted(members), 1):
        instrument_id, reason = members[ticker]
        db.add(UniverseMembershipRecord(
            universe_version_id=universe.id, instrument_id=instrument_id,
            rank=rank, inclusion_reason=reason,
        ))
    return universe.id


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
        db.flush()
        universe_id = _publish_universe(
            db, FULL_SLUG, master,
            {ticker: (records[ticker].id, meta.get("inclusion_reason") or "SSI full board discovery")
             for ticker, meta in master.items()},
            {"source": PROVIDER, "selection": "all_provider_stocks_only",
             "asset_type": "Stock", "boards": ["HOSE", "HNX", "UPCOM"]},
            now,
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
        return universe_id, {t: records[t].id for t in master}


def store_session_references(engine, day, rows, mapping, master, observed_at):
    values = []
    for ticker, instrument_id in mapping.items():
        market = master[ticker]
        board = market.get("source_board") or market["exchange"]
        raw = rows.get((board.upper(), ticker))
        if raw is None:
            continue
        try:
            reference = Decimal(str(raw.get("refPrice")))
        except InvalidOperation:
            continue
        if reference.is_finite() and reference > 0:
            values.append({
                "instrument_id": instrument_id, "trading_date": day,
                "reference_price": reference, "available_at": observed_at,
            })
    if not values:
        return 0
    factory = pg_insert if engine.dialect.name == "postgresql" else sqlite_insert
    stmt = factory(MarketSessionReferenceRecord.__table__)
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "trading_date"],
        set_={"reference_price": stmt.excluded.reference_price, "available_at": stmt.excluded.available_at},
        where=stmt.excluded.available_at >= MarketSessionReferenceRecord.available_at,
    )
    with engine.begin() as connection:
        connection.execute(stmt, values)
    return len(values)


def checkpoints(engine, ids):
    with Session(engine) as db:
        return {
            r.instrument_id: {c.name: getattr(r, c.name) for c in r.__table__.columns}
            for r in db.scalars(
                select(MarketSymbolSyncRecord).where(MarketSymbolSyncRecord.instrument_id.in_(ids))
            ).all()
        }


def minute_probe_tickers(engine, instrument_ids):
    """Select up to two stocks per exchange, favoring recently traded stocks."""
    with Session(engine) as db:
        rows = db.execute(
            select(InstrumentRecord.ticker, InstrumentRecord.exchange)
            .outerjoin(MarketLatestQuoteRecord)
            .where(InstrumentRecord.id.in_(instrument_ids))
            .order_by(
                MarketLatestQuoteRecord.volume.desc().nulls_last(), InstrumentRecord.ticker
            )
        ).all()
    by_exchange = {}
    for ticker, exchange in rows:
        candidates = by_exchange.setdefault(exchange, [])
        if len(candidates) < 2:
            candidates.append(ticker)
    return [ticker for candidates in by_exchange.values() for ticker in candidates]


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
                "event_time": datetime.combine(last.timestamp.astimezone(VN).date(), time(15), VN),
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


def _publish_reconciled_universe(db, source_universe_id, mapping, now):
    universe = db.get(UniverseVersionRecord, source_universe_id)
    if not universe or universe.slug != FULL_SLUG or universe.status != "published":
        raise ValueError("reconciled_history_requires_verified_universe")
    ids = set(db.scalars(select(UniverseMembershipRecord.instrument_id).where(
        UniverseMembershipRecord.universe_version_id == source_universe_id,
        UniverseMembershipRecord.instrument_id.in_(mapping.values()),
    )))
    if ids != set(mapping.values()):
        raise ValueError("unverified_members_in_reconciled_history")
    return _publish_universe(
        db, RECONCILED_SLUG,
        {"source_universe_id": source_universe_id, "members": mapping},
        {ticker: (iid, "Previously classified SSI stock matched to daily master")
         for ticker, iid in mapping.items()},
        {"source": PROVIDER, "selection": "verified_stocks_reconciled_with_daily_master",
         "asset_type": "Stock", "source_universe_id": source_universe_id},
        now,
    )


def publish_full(
    engine, universe_id, mapping, end, *, finalize=None, reconciled=False, require_session=False
):
    with Session(engine, expire_on_commit=False) as db:
        states = db.scalars(
            select(MarketSymbolSyncRecord).where(
                MarketSymbolSyncRecord.instrument_id.in_(mapping.values())
            )
        ).all()
        if not mapping or len(states) != len(mapping) or any(
            r.status not in {"ready", "no_data"} or r.last_history_end != end.date().isoformat()
            or (reconciled and r.quality.get("asset_type") != "Stock")
            for r in states
        ) or (require_session and not any(
            (stamp := r.quality.get("retained_end"))
            and datetime.fromisoformat(stamp).astimezone(VN).date() == end.date()
            for r in states
        )
        ):
            if finalize:
                finalize(db, None)
                db.commit()
            return None
        now = datetime.now(UTC)
        slug = RECONCILED_SNAPSHOT_SLUG if reconciled else FULL_SNAPSHOT_SLUG
        if reconciled:
            universe_id = _publish_reconciled_universe(db, universe_id, mapping, now)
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
                    "classification_basis": r.quality.get("classification_basis"),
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
        if reconciled:
            manifest["coverage"] = "verified_stocks_reconciled_with_daily_master"
        digest = fingerprint(manifest)
        sid = slug + "-" + digest[:24]
        if db.get(DatasetSnapshotRecord, sid):
            if finalize:
                finalize(db, sid)
                db.commit()
            return sid
        version = (
            db.scalar(
                select(func.max(DatasetSnapshotRecord.version)).where(
                    DatasetSnapshotRecord.slug == slug
                )
            )
            or 0
        ) + 1
        db.add(
            DatasetSnapshotRecord(
                id=sid,
                slug=slug,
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

        def session_date(column):
            return cast(func.timezone("Asia/Ho_Chi_Minh", column), Date)
    else:
        from sqlalchemy.dialects.sqlite import insert

        def session_date(column):
            return func.date(column, "+7 hours")
    statement = insert(MarketLatestQuoteRecord).values([
        {**row, "event_time": utc(row["event_time"]), "available_at": utc(row["available_at"])}
        for row in values
    ])
    excluded = statement.excluded
    current = MarketLatestQuoteRecord
    incoming_day = session_date(excluded.event_time)
    current_day = session_date(current.event_time)
    incoming_close = excluded.channel == "historical_close"
    current_close = current.channel == "historical_close"
    incoming_minute = excluded.channel == "ssi_v3_minute_close"
    current_minute = current.channel == "ssi_v3_minute_close"
    statement = statement.on_conflict_do_update(
        index_elements=["instrument_id"],
        set_={
            k: getattr(excluded, k)
            for k in ["event_time", "available_at", "price", "volume", "ref_price", "channel"]
        },
        where=or_(
            incoming_day > current_day,
            and_(
                incoming_day == current_day,
                or_(
                    and_(
                        incoming_close,
                        or_(~current_close, excluded.available_at >= current.available_at),
                    ),
                    and_(
                        ~incoming_close,
                        ~current_close,
                        or_(
                            excluded.event_time > current.event_time,
                            and_(
                                excluded.event_time == current.event_time,
                                or_(
                                    and_(~incoming_minute, current_minute),
                                    and_(
                                        incoming_minute, current_minute,
                                        excluded.available_at >= current.available_at,
                                    ),
                                    and_(
                                        ~incoming_minute, ~current_minute,
                                        excluded.volume >= current.volume,
                                    ),
                                ),
                            ),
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


def store_recovered_quotes(engine, instrument_id, quotes):
    """Persist minute aggregates separately from matched-trade events."""
    from app.workers.market import _persist_quotes

    if not quotes:
        return 0
    events = [
        (q.ticker, q, fingerprint([
            q.channel, q.ticker, q.event_time.isoformat(), str(q.price), q.volume,
        ]))
        for q in quotes
    ]
    last = quotes[-1]
    with Session(engine, expire_on_commit=False) as db:
        count = _persist_quotes(db, events, provider=PROVIDER, commit=False)
        upsert_latest(db, [{
            "instrument_id": instrument_id,
            "event_time": last.event_time,
            "available_at": last.available_at,
            "price": last.price,
            "volume": last.volume,
            "ref_price": None,
            "channel": last.channel,
        }])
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
