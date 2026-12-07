"""Real persistence checks for discovery, resumable checkpoints and snapshots."""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.contexts.market.infrastructure import full_market_store as store
from app.db.models import Base, InstrumentRecord, MarketFullSnapshotRecord, MarketLatestQuoteRecord
from app.workers.full_market import closed_cutoff
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


def master(*tickers):
    return {
        t: {
            "exchange": "HOSE",
            "source_board": "HOSE",
            "name": t,
            "sector": "test",
            "asset_type": "Stock",
        }
        for t in tickers
    }


@pytest.mark.parametrize("durable_link", [False, True])
def test_new_leader_marks_interrupted_receipt_but_keeps_checkpoints(engine, durable_link):
    from app.contexts.market.application.etl_runs import begin_run
    from app.db.models import MarketEtlRunRecord

    now = datetime.now(UTC)
    _, mapping = store.save_discovery(engine, master("AAA"), now)
    run_id = begin_run(
        engine,
        provider=store.PROVIDER,
        tickers=["AAA"],
        history_days=400,
        runtime_id="full-market" if durable_link else None,
    )
    store.runtime(
        engine, {"phase": "backfilling", "run_id": "stale-heartbeat" if durable_link else run_id}
    )
    store.recover_interrupted(engine)
    with Session(engine) as db:
        receipt = db.get(MarketEtlRunRecord, run_id)
        assert receipt.status == "failed" and receipt.error_code == "collector_interrupted"
        assert receipt.finished_at is not None
    assert store.checkpoints(engine, list(mapping.values()))[mapping["AAA"]]["status"] == "pending"


async def test_actual_process_crash_mid_etl_resumes_committed_symbols(engine, tmp_path):
    import asyncio
    import importlib.util
    import subprocess
    import sys
    import time
    from pathlib import Path

    from app.core.config import Settings
    from app.db.models import MarketEtlRunRecord
    from app.workers.full_market import FullMarketCollector

    if engine.dialect.name != "postgresql" or sys.platform != "linux":
        pytest.skip("Subprocess crash acceptance uses isolated PostgreSQL and Linux")
    repo = Path(__file__).resolve().parents[3]
    script = repo / "scripts/qa/market_crash_child.py"
    spec = importlib.util.spec_from_file_location("controlled_crash_source", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with engine.connect() as connection:
        schema = connection.scalar(text("SELECT current_schema()"))
    marker = tmp_path / "blocked-request.txt"
    child = subprocess.Popen(
        [sys.executable, str(script), "--schema", schema, "--marker", str(marker)],
        cwd=repo / "backend",
        env={
            **os.environ,
            "FINAGENT_CRASH_DB_URL": engine.url.render_as_string(hide_password=False),
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 20
        while not marker.is_file():
            assert child.poll() is None, "Owned acceptance child exited before its checkpoint"
            assert time.monotonic() < deadline, "Owned child did not reach its checkpoint"
            await asyncio.sleep(0.01)
        child.kill()
        child.wait(timeout=5)
        store.recover_interrupted(engine)
        with Session(engine) as db:
            interrupted = db.scalar(select(MarketEtlRunRecord))
            assert (
                interrupted.status == "failed" and interrupted.error_code == "collector_interrupted"
            )
        source = module.ControlledSource()
        collector = FullMarketCollector(engine, Settings(market_concurrency=1), client=source)
        await collector.discovery()
        await collector.cycle()
        assert source.calls == ["BBB", "CCC"]
        assert collector.status["phase"] == "ready" and collector.status["history_rows"] == 6
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)


@pytest.fixture
def engine():
    url = os.getenv("FINAGENT_ETL_TEST_DATABASE_URL")
    schema = "qa_full_" + uuid4().hex
    admin = create_engine(url) if url else None
    if admin:
        with admin.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = (
        create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
        if url
        else create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()
    if admin:
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


@pytest.mark.parametrize("has_trade", [False, True])
async def test_minute_backfill_uses_observed_stock_trades_when_index_is_empty(engine, has_trade):
    import asyncio

    from app.workers.full_market import FullMarketCollector

    now = datetime(2026, 12, 7, 10, 10, tzinfo=store.VN)
    _, mapping = store.save_discovery(engine, master("AAA", "BBB", "CCC"), now)

    class Source:
        def __init__(self):
            self.calls = []

        async def has_trading_session(self, day):
            assert day == now.date()
            return False

        async def ohlc(self, ticker, start, end, timeframe):
            assert start.date() == end.date() == now.date() and timeframe == "1m"
            self.calls.append(ticker)
            stamp = now - timedelta(minutes=1, days=int(ticker == "AAA"))
            return {"data": [{
                "timestamp": stamp.isoformat(), "open": "100", "high": "100",
                "low": "100", "close": "100", "volume": 20 if has_trade else 0,
            }]}

    source = Source()
    collector = FullMarketCollector(engine, None, client=source)
    collector.mapping = mapping
    collector.recovery_requested_at = now
    collector.recover_minutes.set()
    task = asyncio.create_task(collector.recover_stream_gap())
    expected = "complete" if has_trade else "waiting_for_session"
    try:
        async with asyncio.timeout(5):
            while collector.status.get("minute_recovery_state") != expected and not task.done():
                await asyncio.sleep(0.01)
        if task.done():
            task.result()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert source.calls == (["AAA", "BBB", "CCC"] if has_trade else ["AAA", "BBB"])
    assert collector.status.get("minute_recovery_basis") == ("ssi_minute_bars" if has_trade else None)
    with Session(engine) as db:
        projected = dict(db.execute(select(
            MarketLatestQuoteRecord.instrument_id, MarketLatestQuoteRecord.channel
        )).all())
    assert projected == (
        {mapping[t]: "ssi_v3_minute_close" for t in ("BBB", "CCC")} if has_trade else {}
    )


def test_discovery_is_idempotent_and_delisting_preserves_checkpoint(engine):
    now = datetime.now(UTC)
    uid, mapping = store.save_discovery(engine, master("AAA", "BBB"), now)
    assert store.save_discovery(engine, master("AAA", "BBB"), now) == (uid, mapping)
    uid2, mapping2 = store.save_discovery(engine, master("BBB", "CCC"), now + timedelta(seconds=1))
    assert uid2 != uid
    assert mapping2["BBB"] == mapping["BBB"]
    assert mapping["AAA"] in store.checkpoints(engine, list(mapping.values()))
    with Session(engine) as db:
        assert db.get(InstrumentRecord, mapping["AAA"]).active is False
    engine.dispose()


def test_persistence_rejects_non_stock_universe_even_if_caller_bypasses_discovery(engine):
    candidate = master("AAA")
    candidate["AAA"]["asset_type"] = "Future"
    with pytest.raises(ValueError, match="stock_only_universe_required"):
        store.save_discovery(engine, candidate, datetime.now(UTC))


def quote_event(now, price=100, volume=100):
    from types import SimpleNamespace

    return SimpleNamespace(
        topic="trade.AAA",
        received_at=now,
        content={
            "s": "AAA",
            "t": (now - timedelta(seconds=2)).isoformat(),
            "p": price,
            "q": 10,
            "v": volume,
        },
    )


async def test_graceful_shutdown_drains_received_quote_before_one_second_flush(engine):
    import asyncio

    from app.core.config import Settings
    from app.workers.full_market import FullMarketCollector

    now = datetime.now(UTC)
    _, mapping = store.save_discovery(engine, master("AAA"), now)
    collector = FullMarketCollector(engine, Settings(), client=object())
    collector.mapping = mapping
    collector.master = master("AAA")
    await collector.on_event(quote_event(now))
    writer = asyncio.create_task(collector.quote_writer())
    await asyncio.sleep(0)
    writer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await writer
    with Session(engine) as db:
        latest = db.get(MarketLatestQuoteRecord, mapping["AAA"])
        assert latest is not None and latest.price == 100


def test_quote_archive_and_latest_projection_commit_atomically(engine, monkeypatch):
    from app.db.models import QuoteEventRecord
    from app.workers.market import _stream_v3_trade

    now = datetime.now(UTC)
    _, mapping = store.save_discovery(engine, master("AAA"), now)
    event = _stream_v3_trade(quote_event(now), {"AAA"})

    def fail(*args):
        raise OSError("simulated projection write failure")

    monkeypatch.setattr(store, "upsert_latest", fail)
    with pytest.raises(OSError):
        store.flush_quotes(engine, [event], mapping, {})
    with Session(engine) as db:
        assert not db.scalars(select(QuoteEventRecord)).all()


async def test_database_failure_requeues_latest_value_and_recovers_without_duplicates(
    engine, monkeypatch
):
    import asyncio
    from threading import Event

    from app.core.config import Settings
    from app.workers.full_market import FullMarketCollector

    now = datetime.now(UTC)
    _, mapping = store.save_discovery(engine, master("AAA"), now)
    collector = FullMarketCollector(engine, Settings(), client=object())
    collector.mapping = mapping
    collector.master = master("AAA")
    await collector.on_event(quote_event(now, 100))
    entered = Event()
    release = Event()
    original = store.flush_quotes

    def unavailable(*args):
        entered.set()
        assert release.wait(3)
        raise OSError("controlled database outage")

    monkeypatch.setattr(store, "flush_quotes", unavailable)
    flush = asyncio.create_task(collector.flush_pending())
    assert await asyncio.to_thread(entered.wait, 2)
    await collector.on_event(quote_event(now - timedelta(seconds=1), 80))
    release.set()
    await flush
    assert collector.pending["AAA"][1].price == 100
    assert collector.status["quote_error"] == "OSError"
    monkeypatch.setattr(store, "flush_quotes", original)
    await collector.on_event(quote_event(now + timedelta(seconds=1), 110, 200))
    await collector.flush_pending()
    assert not collector.pending and "quote_error" not in collector.status
    with Session(engine) as db:
        assert db.get(MarketLatestQuoteRecord, mapping["AAA"]).price == 110


def test_retention_drains_multiple_batches_but_keeps_pinned_and_recent_quotes(engine):
    from app.db.models import MarketDataRevisionRecord, QuoteEventRecord
    from sqlalchemy import insert

    now = datetime.now(UTC)
    _, mapping = store.save_discovery(engine, master("AAA"), now)
    with Session(engine) as db:
        db.add(
            MarketDataRevisionRecord(
                id="pinned",
                provider="qa",
                channel="historical",
                source_hash="q" * 64,
                content_hash="r" * 64,
                retrieved_at=now,
                availability_policy="observed_at",
                status="published",
            )
        )
        db.commit()
        base = {
            "provider": "qa",
            "revision_id": None,
            "instrument_id": mapping["AAA"],
            "event_time": now - timedelta(days=9),
            "price": 100,
            "volume": 100,
            "channel": "ssi_v3_trade",
            "available_at": now - timedelta(days=9),
        }
        values = [{**base, "id": i, "event_id": str(i)} for i in range(1, 20006)]
        values.extend(
            [
                {**base, "id": 20006, "event_id": "pinned", "revision_id": "pinned"},
                {**base, "id": 20007, "event_id": "recent", "available_at": now},
            ]
        )
        db.execute(insert(QuoteEventRecord), values)
        db.commit()
    assert store.prune_quotes(engine, 7) == 20005
    with Session(engine) as db:
        assert set(db.scalars(select(QuoteEventRecord.event_id))) == {"pinned", "recent"}


def test_snapshot_waits_for_every_symbol_and_keeps_old_manifest(engine):
    now = datetime.now(UTC)
    end = closed_cutoff(now)
    uid, mapping = store.save_discovery(engine, master("AAA", "BBB"), now)
    assert store.publish_full(engine, uid, mapping, end) is None
    for ticker, iid in mapping.items():
        store.store_symbol(
            engine,
            ticker,
            iid,
            [],
            end,
            now,
            full=True,
            quality={"asset_type": "Stock"},
            history_days=400,
        )
    sid = store.publish_full(engine, uid, mapping, end)
    assert sid and store.publish_full(engine, uid, mapping, end) == sid
    with Session(engine) as db:
        before = db.get(MarketFullSnapshotRecord, sid).manifest
        assert before["expected_count"] == 2
        assert all(s["status"] == "no_data" for s in before["symbols"].values())
    store.save_discovery(engine, master("AAA", "BBB", "CCC"), now + timedelta(seconds=1))
    with Session(engine) as db:
        assert db.get(MarketFullSnapshotRecord, sid).manifest == before
    engine.dispose()


def test_latest_quote_rejects_out_of_order_and_replayed_lower_volume(engine):
    now = datetime.now(UTC)
    _, mapping = store.save_discovery(engine, master("AAA"), now)
    iid = mapping["AAA"]
    quote = dict(
        instrument_id=iid,
        event_time=now,
        available_at=now,
        price=100,
        volume=20,
        ref_price=None,
        channel="ssi_v3_trade",
    )
    with Session(engine) as db:
        store.upsert_latest(db, [quote])
        db.commit()
        store.upsert_latest(db, [{**quote, "event_time": now - timedelta(seconds=1), "price": 90}])
        store.upsert_latest(db, [{**quote, "volume": 10, "price": 80}])
        db.commit()
        latest = db.scalar(select(MarketLatestQuoteRecord))
        assert latest.price == 100 and latest.volume == 20
        store.upsert_latest(
            db, [{**quote, "event_time": now + timedelta(seconds=1), "volume": 30, "price": 110}]
        )
        db.commit()
        db.expire_all()
        assert db.get(MarketLatestQuoteRecord, iid).price == 110
    engine.dispose()


async def test_collector_resumes_without_refetch_and_keeps_snapshot_on_failure(engine):
    from app.contexts.market.infrastructure.full_market_client import FullMarketSourceError
    from app.core.config import Settings
    from app.db.models import MarketSymbolSyncRecord
    from app.workers.full_market import VN, FullMarketCollector

    class Source:
        calls = 0
        fail = False

        async def securities_by_board(self, board):
            return {
                "data": [
                    {
                        "symbol": {"HOSE": "AAA", "HNX": "BBB", "UPCOM": "CCC"}[board],
                        "board": board,
                        "stockType": "Stock",
                    }
                ]
            }

        async def ohlc(self, ticker, start, end, timeframe):
            self.calls += 1
            if self.fail and ticker == "CCC":
                raise FullMarketSourceError("network_error")
            if ticker == "BBB":
                return {"data": []}
            return {
                "data": [
                    {
                        "symbol": ticker,
                        "timestamp": (end - timedelta(days=i))
                        .replace(hour=0, minute=0, second=0, microsecond=0)
                        .astimezone(VN)
                        .isoformat(),
                        "open": "100",
                        "high": "101",
                        "low": "99",
                        "close": "100",
                        "volume": 200,
                    }
                    for i in (1, 0)
                ]
            }

    source = Source()
    settings = Settings(market_concurrency=1 if engine.dialect.name == "sqlite" else 4)
    collector = FullMarketCollector(engine, settings, client=source)
    await collector.discovery()
    await collector.cycle()
    assert collector.status["phase"] == "ready"
    assert collector.status["ready_count"] == 2 and collector.status["no_data_count"] == 1
    snapshot = collector.status["snapshot_id"]
    assert source.calls == 3
    await collector.cycle()
    assert source.calls == 3 and collector.status["snapshot_id"] == snapshot
    with Session(engine) as db:
        state = db.get(MarketSymbolSyncRecord, collector.mapping["CCC"])
        revision = state.revision_id
        state.last_history_end = "2000-01-01"
        db.commit()
    source.fail = True
    await collector.cycle()
    assert collector.status["phase"] == "partial"
    assert collector.status["snapshot_id"] == snapshot
    with Session(engine) as db:
        state = db.get(MarketSymbolSyncRecord, collector.mapping["CCC"])
        assert state.status == "retry" and state.revision_id == revision


@pytest.mark.parametrize("late_publication", [False, True])
async def test_end_of_session_updates_history_and_keeps_pinned_chart_consistent(
    engine, monkeypatch, late_publication
):
    from app.api.v1 import market_snapshots
    from app.core.config import Settings
    from app.db.models import DatasetSnapshotRecord
    from app.workers import full_market as worker

    class Clock(datetime):
        current = datetime(2026, 11, 13, 14, 59, tzinfo=worker.VN)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)

    monkeypatch.setattr(worker, "datetime", Clock)

    class Source:
        calls = []
        published = True

        async def securities_by_board(self, board):
            return {
                "data": [
                    {
                        "symbol": {"HOSE": "AAA", "HNX": "BBB", "UPCOM": "CCC"}[board],
                        "board": board,
                        "stockType": "Stock",
                    }
                ]
            }

        async def ohlc(self, ticker, start, end, timeframe):
            self.calls.append((ticker, end.date().isoformat()))
            return {
                "data": [
                    {
                        "symbol": ticker,
                        "timestamp": datetime(2026, 11, day, tzinfo=worker.VN).isoformat(),
                        "open": 100,
                        "high": 110,
                        "low": 90,
                        "close": 100 + day - 10,
                        "volume": 1000,
                    }
                    for day in (11, 12, 13)
                    if day <= end.day and (day < 13 or self.published)
                ]
            }

    settings = Settings(
        market_concurrency=1 if engine.dialect.name == "sqlite" else 4, market_data_mode="database"
    )
    source = Source()
    source.published = not late_publication
    collector = worker.FullMarketCollector(engine, settings, client=source)
    await collector.discovery()
    await collector.cycle()
    old_id = collector.status["snapshot_id"]
    assert {end for _, end in source.calls} == {"2026-11-12"}
    Clock.current = Clock.current.replace(hour=15, minute=14)
    await collector.cycle()
    assert len(source.calls) == 3 and collector.status["snapshot_id"] == old_id
    Clock.current = Clock.current.replace(hour=15, minute=16)
    await collector.cycle()
    new_id = collector.status["snapshot_id"]
    assert new_id != old_id and len(source.calls) == 6
    if late_publication:
        with Session(engine) as db:
            assert len(market_snapshots.snapshot_history(new_id, "AAA", db)["bars"]) == 2
        source.published = True
        Clock.current = Clock.current.replace(hour=15, minute=30)
        await collector.cycle()
        assert len(source.calls) == 6
        Clock.current = Clock.current.replace(hour=16, minute=17)
        await collector.cycle()
        assert collector.status["snapshot_id"] != new_id and len(source.calls) == 9
        new_id = collector.status["snapshot_id"]
    monkeypatch.setattr(market_snapshots, "get_settings", lambda: settings)
    with Session(engine) as db:
        for sid, count, last_day in ((old_id, 2, 12), (new_id, 3, 13)):
            chart = market_snapshots.snapshot_history(sid, "AAA", db)
            assert chart["dataset_snapshot_id"] == sid
            assert len(chart["bars"]) == count
            assert chart["bars"][-1]["timestamp"].day == last_day
            assert (
                chart["snapshot"]["content_hash"] == db.get(DatasetSnapshotRecord, sid).content_hash
            )


async def test_listing_changes_are_automatic_and_partial_discovery_cannot_remove_stocks(engine):
    from app.contexts.market.infrastructure.full_market_client import FullMarketSourceError
    from app.core.config import Settings
    from app.db.models import MarketFullSnapshotRecord
    from app.workers.full_market import FullMarketCollector

    class Source:
        listed = False
        removed = False
        incomplete = False
        calls = []

        async def securities_by_board(self, board):
            if self.incomplete and board == "HNX":
                return {"data": []}
            symbols = {"HOSE": ["AAA"], "HNX": ["BBB"], "UPCOM": ["CCC"]}[board]
            if board == "HOSE" and self.listed:
                symbols = [*symbols, "DDD"]
            if self.removed:
                symbols = [t for t in symbols if t != "AAA"]
            return {"data": [{"symbol": t, "board": board, "stockType": "Stock"} for t in symbols]}

        async def daily_master(self, day):
            pairs = {("HNX", "BBB"), ("UPCOM", "CCC")}
            if not self.removed:
                pairs.add(("HOSE", "AAA"))
            if self.listed:
                pairs.add(("HOSE", "DDD"))
            return pairs

        async def ohlc(self, ticker, start, end, timeframe):
            self.calls.append(ticker)
            return {
                "data": [
                    {
                        "symbol": ticker,
                        "timestamp": (end - timedelta(days=1))
                        .replace(hour=0, minute=0, second=0, microsecond=0)
                        .isoformat(),
                        "open": 100,
                        "high": 101,
                        "low": 99,
                        "close": 100,
                        "volume": 1000,
                    }
                ]
            }

    source = Source()
    collector = FullMarketCollector(
        engine,
        Settings(market_concurrency=1 if engine.dialect.name == "sqlite" else 4),
        client=source,
    )
    await collector.discovery()
    await collector.cycle()
    original_snapshot = collector.status["snapshot_id"]
    original_mapping = dict(collector.mapping)
    source.incomplete = True
    with pytest.raises(FullMarketSourceError):
        await collector.discovery()
    assert collector.mapping == original_mapping
    source.incomplete = False
    source.listed = True
    assert await collector.discovery() is True
    await collector.cycle()
    assert len(collector.mapping) == 4 and source.calls.count("DDD") == 1 and len(source.calls) == 4
    source.removed = True
    assert await collector.discovery() is True
    await collector.cycle()
    assert set(collector.mapping) == {"BBB", "CCC", "DDD"}
    with Session(engine) as db:
        assert not db.get(InstrumentRecord, original_mapping["AAA"]).active
        assert set(db.get(MarketFullSnapshotRecord, original_snapshot).manifest["symbols"]) == {
            "AAA",
            "BBB",
            "CCC",
        }


@pytest.mark.parametrize(
    "daily_available,mixed_types", [(True, False), (False, False), (True, True)]
)
@pytest.mark.parametrize(
    "market_time,history_day,quote_price,quote_channel",
    [
        pytest.param("15:14", "2026-12-04", 106, "ssi_v3_trade", id="before-cutoff"),
        pytest.param("15:15", "2026-12-07", 104, "historical_close", id="at-cutoff"),
        pytest.param("15:16", "2026-12-07", 104, "historical_close", id="after-cutoff"),
    ],
)
async def test_untyped_boards_publish_only_daily_master_reconciled_history(
    engine, monkeypatch, daily_available, mixed_types, market_time, history_day, quote_price, quote_channel,
):
    from app.api.v1.market_full import full_history, read_market_status
    from app.contexts.market.infrastructure.full_market_client import FullMarketSourceError
    from app.core.config import Settings
    from app.db.models import MarketEtlRunRecord, MarketFullSnapshotRecord, MarketSymbolSyncRecord
    from app.workers import full_market as worker

    now = datetime.fromisoformat(f"2026-12-07T{market_time}:00").replace(tzinfo=worker.VN)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(worker, "datetime", Clock)
    monkeypatch.setattr(store, "datetime", Clock)

    class Source:
        typed = True
        close = 100

        async def securities_by_board(self, board):
            initial = {"HOSE": ["AAA", "GONE", "MOVED", "OTHER"], "HNX": ["BBB"], "UPCOM": ["CCC"]}
            current = {"HOSE": ["AAA", "NEW", "OTHER"], "HNX": ["BBB", "MOVED"], "UPCOM": ["CCC"]}
            rows = []
            for ticker in (initial if self.close == 100 else current)[board]:
                row = {"symbol": ticker, "board": board}
                if ticker == "OTHER" and self.close == 104:
                    row["stockType"] = "CW Product"
                elif self.typed or (mixed_types and ticker in {"AAA", "BBB", "CCC"}):
                    row["stockType"] = "Stock"
                rows.append(row)
            return rows

        async def daily_master(self, day):
            if not daily_available and not self.typed:
                raise FullMarketSourceError("daily_master_unavailable")
            return {
                ("HOSE", "AAA"), ("HOSE", "NEW"), ("HOSE", "OTHER"),
                ("HNX", "BBB"), ("HNX", "MOVED"), ("UPCOM", "CCC"),
            }

        async def ohlc(self, ticker, start, end, timeframe):
            return [{
                "symbol": ticker,
                "timestamp": end.replace(hour=0, minute=0, second=0).isoformat(),
                "open": 100, "high": 110, "low": 90, "close": self.close, "volume": 1000,
            }]

    source = Source()
    settings = Settings(market_concurrency=1)
    original = worker.FullMarketCollector(engine, settings, client=source)
    await original.discovery()
    await original.cycle()
    original_snapshot = original.status["snapshot_id"]
    original_universe = original.universe_id
    with Session(engine) as db:
        for state in db.scalars(select(MarketSymbolSyncRecord)):
            state.last_history_end = "2000-01-01"
        db.commit()

    source.typed = False
    source.close = 104
    collector = worker.FullMarketCollector(engine, settings, client=source)
    await collector.discovery()
    assert collector.status["discovery_state"] == "limited"
    expected_basis = "daily_master" if daily_available else "board_list"
    assert collector.status["discovery_basis"] == expected_basis
    assert set(collector.mapping) == {"AAA", "BBB", "CCC"}
    assert collector.universe_id == original_universe
    await collector.cycle()
    await collector.on_event(quote_event(now.astimezone(UTC), 106))
    await collector.flush_pending()
    assert collector.status["persisted_events"] == 1
    store.runtime(engine, collector.status)
    with Session(engine) as db:
        status = read_market_status(db)
        assert status["discovery_state"] == "limited"
        assert status["universe_published_at"]
        assert status["snapshot_id"] == original_snapshot
        reconciled = status.get("reconciled_snapshot_id")
        assert bool(reconciled) == daily_available
        assert len(db.scalars(select(MarketFullSnapshotRecord)).all()) == 1 + int(daily_available)
        if reconciled:
            pin = db.get(MarketFullSnapshotRecord, reconciled)
            assert pin.universe_id != original_universe
            assert pin.manifest["coverage"] == "verified_stocks_reconciled_with_daily_master"
            assert set(pin.manifest["symbols"]) == {"AAA", "BBB", "CCC"}
            new_revision = pin.manifest["symbols"]["AAA"]["revision_id"]
            assert store.old_history(engine, "AAA", new_revision)[-1].close == 104
        active_tickers = db.scalars(select(InstrumentRecord.ticker).where(InstrumentRecord.active))
        assert set(active_tickers) == set(original.mapping)
        history = full_history("AAA", db)
        archived = db.get(MarketFullSnapshotRecord, original_snapshot).manifest
        assert history["bars"][-1]["close"] == 104
        assert history["bars"][-1]["trading_date"] == history_day
        assert history["quote"]["price"] == quote_price
        assert history["quote"]["channel"] == quote_channel
        previous_revision = archived["symbols"]["AAA"]["revision_id"]
        previous_history = store.old_history(engine, "AAA", previous_revision)
        assert previous_history[-1].close == 100
        receipt = db.get(MarketEtlRunRecord, collector.status["run_id"])
        assert receipt.status == "partial" and receipt.snapshot_id == reconciled

    source.typed = True
    await collector.discovery()
    await collector.cycle()
    assert collector.status["discovery_state"] == "verified"
    assert collector.status["snapshot_id"] != original_snapshot
    assert set(collector.mapping) == {"AAA", "NEW", "MOVED", "BBB", "CCC"}
    assert collector.master["MOVED"]["exchange"] == "HNX"


async def test_untyped_board_with_no_published_universe_waits_for_classification(engine):
    from app.contexts.market.infrastructure.full_market_client import FullMarketSourceError
    from app.core.config import Settings
    from app.workers.full_market import FullMarketCollector

    class Source:
        async def securities_by_board(self, board):
            return [{"symbol": board, "board": board}]

    collector = FullMarketCollector(engine, Settings(), client=Source())
    with pytest.raises(FullMarketSourceError, match="incomplete_stock_master_HOSE"):
        await collector.discovery()
    assert not collector.mapping
    with Session(engine) as db:
        assert db.scalar(select(InstrumentRecord)) is None


@pytest.mark.parametrize(
    "active,history_age,matching_board,listed_type,prior_type,recovered",
    [
        (False, 0, "HOSE", None, "Stock", True),
        (False, 7, "HOSE", None, "Stock", True),
        (True, 30, "HOSE", None, "Stock", True),
        (False, 8, "HOSE", None, "Stock", False),
        (False, 0, "HNX", None, "Stock", False),
        (False, 0, "HOSE", "ETF", "Stock", False),
        (False, 0, "HOSE", None, "UNKNOWN", False),
    ],
)
async def test_daily_master_recovers_only_recent_known_stocks_without_changing_old_snapshots(
    engine, active, history_age, matching_board, listed_type, prior_type, recovered,
):
    from copy import deepcopy
    from decimal import Decimal

    from app.contexts.market.domain.models import PriceBar
    from app.core.config import Settings
    from app.db.models import MarketSymbolSyncRecord
    from app.workers.full_market import FullMarketCollector

    now = datetime.now(UTC)
    cutoff = closed_cutoff(now)
    baseline = master("AAA", "BBB", "CCC")
    baseline["BBB"].update(exchange="HNX", source_board="HNX")
    baseline["CCC"].update(exchange="UPCOM", source_board="UPCOM")
    prior_master = {**baseline, **master("HPG")}
    universe, prior_mapping = store.save_discovery(engine, prior_master, now)
    observed = now - timedelta(hours=1)
    for ticker, instrument_id in prior_mapping.items():
        bars = [PriceBar(
            ticker, cutoff - timedelta(days=1),
            Decimal(100), Decimal(101), Decimal(99), Decimal(100), 1000, observed,
        )] if ticker == "HPG" else []
        store.store_symbol(
            engine, ticker, instrument_id, bars, cutoff, observed,
            full=True, quality={"asset_type": "Stock"}, history_days=400,
        )
    old_snapshot = store.publish_full(engine, universe, prior_mapping, cutoff)
    assert old_snapshot
    with Session(engine) as db:
        old_manifest = deepcopy(db.get(MarketFullSnapshotRecord, old_snapshot).manifest)
        state = db.get(MarketSymbolSyncRecord, prior_mapping["HPG"])
        revision = state.revision_id
        assert revision and state.rows > 0

    # Reproduce an earlier nonempty but incomplete discovery deactivating HPG.
    bad_universe, bad_mapping = store.save_discovery(engine, baseline, now + timedelta(seconds=1))
    bad_snapshot = store.publish_full(engine, bad_universe, bad_mapping, cutoff)
    with Session(engine) as db:
        db.get(InstrumentRecord, prior_mapping["HPG"]).active = active
        state = db.get(MarketSymbolSyncRecord, prior_mapping["HPG"])
        state.last_history_end = (cutoff.date() - timedelta(days=history_age)).isoformat()
        state.quality = {**state.quality, "asset_type": prior_type}
        db.commit()
        bad_manifest = deepcopy(db.get(MarketFullSnapshotRecord, bad_snapshot).manifest)

    class Source:
        def __init__(self):
            self.master_days = []

        async def securities_by_board(self, board):
            ticker = {"HOSE": "AAA", "HNX": "BBB", "UPCOM": "CCC"}[board]
            rows = [{"symbol": ticker, "board": board, "stockType": "Stock"}]
            if board == "HOSE" and listed_type:
                rows.append({"symbol": "HPG", "board": board, "stockType": listed_type})
            return {"data": rows}

        async def daily_master(self, day):
            self.master_days.append(day)
            return {
                ("HOSE", "AAA"), ("HNX", "BBB"), ("UPCOM", "CCC"),
                (matching_board, "HPG"), ("HOSE", "DAILYONLY"), ("HOSE", "UNKNOWNTYPE"),
            }

        async def ohlc(self, ticker, start, end, timeframe):
            return {"data": [{
                "symbol": ticker, "timestamp": (end - timedelta(days=1)).isoformat(),
                "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1000,
            }]}

    source = Source()
    # The in-memory SQLite fixture shares one connection across threads.
    # Run this discovery regression with one writer on that fixture.
    settings = Settings(market_concurrency=1) if engine.dialect.name == "sqlite" else Settings()
    collector = FullMarketCollector(engine, settings, client=source)
    await collector.discovery()

    assert set(collector.mapping) == set(baseline) | ({"HPG"} if recovered else set())
    assert all(day == cutoff.date() for day in source.master_days)
    with Session(engine) as db:
        instrument = db.get(InstrumentRecord, prior_mapping["HPG"])
        assert instrument.active is recovered
        state = db.get(MarketSymbolSyncRecord, prior_mapping["HPG"])
        assert state.revision_id == revision and state.rows > 0
        assert db.get(MarketFullSnapshotRecord, old_snapshot).manifest == old_manifest
        assert db.get(MarketFullSnapshotRecord, bad_snapshot).manifest == bad_manifest
        assert len(db.scalars(select(InstrumentRecord).where(
            InstrumentRecord.ticker == "HPG",
        )).all()) == 1
        assert not db.scalars(select(InstrumentRecord).where(
            InstrumentRecord.ticker.in_(("DAILYONLY", "UNKNOWNTYPE")),
        )).all()
    if recovered:
        assert collector.mapping["HPG"] == prior_mapping["HPG"]
        await collector.cycle()
        recovered_snapshot = collector.status["snapshot_id"]
        assert recovered_snapshot
        with Session(engine) as db:
            assert "HPG" in db.get(MarketFullSnapshotRecord, recovered_snapshot).manifest["symbols"]


async def test_daily_master_failure_keeps_the_existing_mapping_and_published_universe(engine):
    from copy import deepcopy

    from app.contexts.market.infrastructure.full_market_client import FullMarketSourceError
    from app.core.config import Settings
    from app.workers.full_market import FullMarketCollector

    class Source:
        omit = False

        async def securities_by_board(self, board):
            symbols = {"HOSE": ["AAA", "HPG"], "HNX": ["BBB"], "UPCOM": ["CCC"]}[board]
            if self.omit:
                symbols = [ticker for ticker in symbols if ticker != "HPG"]
            return {"data": [
                {"symbol": ticker, "board": board, "stockType": "Stock"} for ticker in symbols
            ]}

        async def daily_master(self, day):
            raise FullMarketSourceError("daily_master_incomplete")

    source = Source()
    collector = FullMarketCollector(engine, Settings(), client=source)
    await collector.discovery()
    now = datetime.now(UTC)
    cutoff = closed_cutoff(now)
    for ticker, instrument_id in collector.mapping.items():
        store.store_symbol(
            engine, ticker, instrument_id, [], cutoff, now,
            full=True, quality={"asset_type": "Stock"}, history_days=400,
        )
    snapshot = store.publish_full(engine, collector.universe_id, collector.mapping, cutoff)
    old_mapping, old_universe = dict(collector.mapping), collector.universe_id
    with Session(engine) as db:
        old_manifest = deepcopy(db.get(MarketFullSnapshotRecord, snapshot).manifest)
    source.omit = True

    with pytest.raises(FullMarketSourceError, match="daily_master_incomplete"):
        await collector.discovery()

    assert collector.mapping == old_mapping and collector.universe_id == old_universe
    with Session(engine) as db:
        assert db.get(InstrumentRecord, old_mapping["HPG"]).active is True
        assert db.get(MarketFullSnapshotRecord, snapshot).manifest == old_manifest


async def test_empty_full_recheck_cannot_erase_recent_previously_verified_history(engine):
    from app.core.config import Settings
    from app.db.models import MarketSymbolSyncRecord
    from app.workers.full_market import FullMarketCollector

    class Source:
        empty = False

        async def securities_by_board(self, board):
            return {
                "data": [
                    {
                        "symbol": {"HOSE": "AAA", "HNX": "BBB", "UPCOM": "CCC"}[board],
                        "board": board,
                        "stockType": "Stock",
                    }
                ]
            }

        async def ohlc(self, ticker, start, end, timeframe):
            if self.empty and ticker == "AAA":
                return {"data": []}
            return {
                "data": [
                    {
                        "symbol": ticker,
                        "timestamp": end.replace(
                            hour=0, minute=0, second=0, microsecond=0
                        ).isoformat(),
                        "open": 100,
                        "high": 101,
                        "low": 99,
                        "close": 100,
                        "volume": 1000,
                    }
                ]
            }

    source = Source()
    collector = FullMarketCollector(
        engine,
        Settings(market_concurrency=1 if engine.dialect.name == "sqlite" else 4),
        client=source,
    )
    await collector.discovery()
    await collector.cycle()
    snapshot = collector.status["snapshot_id"]
    with Session(engine) as db:
        state = db.get(MarketSymbolSyncRecord, collector.mapping["AAA"])
        revision = state.revision_id
        state.last_full_at = datetime.now(UTC) - timedelta(days=8)
        db.commit()
    source.empty = True
    await collector.cycle()
    with Session(engine) as db:
        state = db.get(MarketSymbolSyncRecord, collector.mapping["AAA"])
        assert state.status == "retry" and state.error_code == "history_disappeared"
        assert state.revision_id == revision and state.rows == 1
        state.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    assert collector.status["snapshot_id"] == snapshot
    source.empty = False
    await collector.cycle()
    assert collector.status["phase"] == "ready" and collector.status["snapshot_id"] == snapshot


async def test_fatal_checkpoint_write_settles_all_owned_symbol_jobs(engine, monkeypatch):
    import asyncio

    from app.contexts.market.infrastructure.full_market_client import FullMarketSourceError
    from app.core.config import Settings
    from app.workers.full_market import FullMarketCollector

    class Source:
        entered = set()
        cancelled = set()
        tasks = []
        all_entered = asyncio.Event()
        release = asyncio.Event()

        async def securities_by_board(self, board):
            return {
                "data": [
                    {
                        "symbol": {"HOSE": "AAA", "HNX": "BBB", "UPCOM": "CCC"}[board],
                        "board": board,
                        "stockType": "Stock",
                    }
                ]
            }

        async def ohlc(self, ticker, start, end, timeframe):
            self.tasks.append(asyncio.current_task())
            self.entered.add(ticker)
            if len(self.entered) == 3:
                self.all_entered.set()
            await self.all_entered.wait()
            if ticker == "AAA":
                raise FullMarketSourceError("network_error")
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled.add(ticker)
                raise
            return {"data": []}

    def database_down(*args, **kwargs):
        raise OSError("controlled checkpoint persistence outage")

    source = Source()
    collector = FullMarketCollector(engine, Settings(market_concurrency=4), client=source)
    await collector.discovery()
    monkeypatch.setattr(store, "store_failure", database_down)
    try:
        with pytest.raises(OSError):
            await asyncio.wait_for(collector.cycle(), 5)
        assert source.cancelled == {"BBB", "CCC"}
        assert all(task.done() for task in source.tasks)
    finally:
        for task in source.tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*source.tasks, return_exceptions=True)


async def test_incremental_repair_clears_only_observed_repaired_quarantine(engine):
    from app.core.config import Settings
    from app.db.models import MarketSymbolSyncRecord
    from app.workers.full_market import FullMarketCollector

    class Source:
        repaired = False

        async def securities_by_board(self, board):
            return {
                "data": [
                    {
                        "symbol": {"HOSE": "AAA", "HNX": "BBB", "UPCOM": "CCC"}[board],
                        "board": board,
                        "stockType": "Stock",
                    }
                ]
            }

        async def ohlc(self, ticker, start, end, timeframe):
            rows = []
            for age in (20, 1, 0):
                stamp = (end - timedelta(days=age)).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                if stamp < start:
                    continue
                bad = ticker == "AAA" and (age == 20 or age == 0 and not self.repaired)
                rows.append(
                    {
                        "symbol": ticker,
                        "timestamp": stamp.isoformat(),
                        "open": 100,
                        "high": 90 if bad else 110,
                        "low": 95,
                        "close": 100,
                        "volume": 1000,
                    }
                )
            return {"data": rows}

    source = Source()
    collector = FullMarketCollector(engine, Settings(market_concurrency=1), client=source)
    await collector.discovery()
    await collector.cycle()
    with Session(engine) as db:
        state = db.get(MarketSymbolSyncRecord, collector.mapping["AAA"])
        assert state.quality["rejected_count"] == 2
        state.last_history_end = "2000-01-01"
        db.commit()
    source.repaired = True
    await collector.cycle()
    with Session(engine) as db:
        state = db.get(MarketSymbolSyncRecord, collector.mapping["AAA"])
        assert state.rows == 2
        assert state.quality["rejected_count"] == 1
        assert len(state.quality["quarantined_rows"]) == 1


async def test_publication_failure_never_leaves_a_successful_unlinked_receipt(engine, monkeypatch):
    from app.core.config import Settings
    from app.db.models import MarketEtlRunRecord
    from app.workers.full_market import FullMarketCollector

    class Source:
        async def securities_by_board(self, board):
            return {"data": [{
                "symbol": {"HOSE": "AAA", "HNX": "BBB", "UPCOM": "CCC"}[board],
                "board": board, "stockType": "Stock",
            }]}

        async def ohlc(self, ticker, start, end, timeframe):
            return {"data": []}

    collector = FullMarketCollector(engine, Settings(market_concurrency=1), client=Source())
    await collector.discovery()
    publish = store.publish_full

    def outage(*args, **kwargs):
        raise OSError("controlled publication outage")

    monkeypatch.setattr(store, "publish_full", outage)
    with pytest.raises(OSError):
        await collector.cycle()
    with Session(engine) as db:
        receipt = db.get(MarketEtlRunRecord, collector.status["run_id"])
        assert receipt.status == "failed"
        assert receipt.error_code == "OSError"
        assert receipt.snapshot_id is None
    assert collector.status["phase"] != "ready"
    monkeypatch.setattr(store, "publish_full", publish)
    await collector.cycle()
    assert collector.status["phase"] == "ready"
    assert collector.status["snapshot_id"]


def test_snapshot_and_receipt_callback_roll_back_together(engine):
    now = datetime.now(UTC)
    uid, mapping = store.save_discovery(engine, master("AAA"), now)
    end = closed_cutoff(now)
    store.store_symbol(engine, "AAA", mapping["AAA"], [], end, now,
                       full=True, quality={"status": "accepted", "asset_type": "Stock"},
                       history_days=400)

    def fail_receipt(db, sid):
        assert sid
        raise OSError("controlled receipt commit failure")

    with pytest.raises(OSError):
        store.publish_full(engine, uid, mapping, end, finalize=fail_receipt)
    with Session(engine) as db:
        assert db.scalar(select(MarketFullSnapshotRecord)) is None
    sid = store.publish_full(engine, uid, mapping, end)
    seen = []
    assert store.publish_full(engine, uid, mapping, end,
                              finalize=lambda db, value: seen.append(value)) == sid
    assert seen == [sid]


def test_corrected_historical_close_can_reduce_volume_without_leaving_stale_quote(engine):
    now = datetime.now(UTC)
    _, mapping = store.save_discovery(engine, master("AAA"), now)
    original = dict(instrument_id=mapping["AAA"], event_time=now-timedelta(days=1),
                    available_at=now, price=100, volume=1000, ref_price=99,
                    channel="historical_close")
    correction = {**original, "available_at": now+timedelta(seconds=1),
                  "price": 98, "volume": 900}
    with Session(engine) as db:
        store.upsert_latest(db, [original])
        db.commit()
        store.upsert_latest(db, [correction])
        db.commit()
        latest = db.get(MarketLatestQuoteRecord, mapping["AAA"])
        assert latest.price == 98 and latest.volume == 900
        store.upsert_latest(db, [original])
        db.commit()
        db.refresh(latest)
        assert latest.price == 98 and latest.volume == 900
        trade = {**correction, "channel": "ssi_v3_trade", "price": 101, "volume": 800}
        store.upsert_latest(db, [trade])
        db.commit()
        store.upsert_latest(db, [{**correction, "volume": 2000}])
        store.upsert_latest(db, [{**trade, "event_time": trade["event_time"] + timedelta(minutes=1)}])
        db.commit()
        db.refresh(latest)
        assert latest.channel == "historical_close" and latest.price == 98
        next_trade = {**trade, "event_time": trade["event_time"] + timedelta(days=1)}
        store.upsert_latest(db, [next_trade])
        db.commit()
        db.refresh(latest)
        assert latest.channel == "ssi_v3_trade" and latest.price == 101


def test_index_session_is_not_enough_to_publish_when_daily_prices_are_delayed(engine):
    from decimal import Decimal

    from app.contexts.market.domain.models import PriceBar
    from app.workers.full_market import VN

    instant = datetime(2026, 11, 13, 17, tzinfo=VN)
    end = closed_cutoff(instant)
    universe_id, mapping = store.save_discovery(engine, master("AAA"), instant)
    price = Decimal("100")
    prev_day = (end - timedelta(days=1)).replace(hour=0, minute=0, second=0)
    old = PriceBar("AAA", prev_day, price, price, price, price, 100, instant)
    current_day = end.replace(hour=0, minute=0, second=0)
    fresh = PriceBar("AAA", current_day, price, price, price, price, 100, instant)

    store.store_symbol(
        engine, "AAA", mapping["AAA"], [old], end, instant,
        full=True, quality={"asset_type": "Stock"}, history_days=1780,
    )
    assert store.publish_full(engine, universe_id, mapping, end, require_session=True) is None
    store.store_symbol(
        engine, "AAA", mapping["AAA"], [old, fresh], end, instant,
        full=False, quality={"asset_type": "Stock"}, history_days=1780,
    )
    assert store.publish_full(engine, universe_id, mapping, end, require_session=True)


@pytest.mark.parametrize("operation", ["discovery", "failure_checkpoint"])
async def test_cancel_waits_for_metadata_write_before_ownership_handoff(
    engine, monkeypatch, operation
):
    import asyncio
    from threading import Event

    from app.contexts.market.infrastructure.full_market_client import FullMarketSourceError
    from app.core.config import Settings
    from app.workers.full_market import FullMarketCollector

    class Source:
        async def securities_by_board(self, board):
            return {"data": [{"symbol": {"HOSE": "AAA", "HNX": "BBB", "UPCOM": "CCC"}[board],
                             "board": board, "stockType": "Stock"}]}

        async def ohlc(self, *args):
            raise FullMarketSourceError("network_error")

    collector = FullMarketCollector(engine, Settings(market_concurrency=1), client=Source())
    if operation == "failure_checkpoint":
        await collector.discovery()
    name = "save_discovery" if operation == "discovery" else "store_failure"
    original = getattr(store, name)
    entered, release, finished = Event(), Event(), Event()

    def blocked(*args, **kwargs):
        entered.set()
        try:
            assert release.wait(5), "test did not release owned metadata write"
            return original(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(store, name, blocked)
    task = asyncio.create_task(
        collector.discovery() if operation == "discovery" else collector.cycle()
    )
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(.05)
        assert not task.done(), "collector returned while its metadata thread could still commit"
        task.cancel()
        await asyncio.sleep(.05)
        assert not task.done(), "repeated cancellation detached the owned metadata write"
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        assert await asyncio.to_thread(finished.wait, 2)
    assert task.cancelled()
