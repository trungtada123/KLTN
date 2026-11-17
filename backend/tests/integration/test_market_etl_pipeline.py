"""ETL acceptance on SQLite, or an isolated PostgreSQL schema when configured."""

import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.api.v1 import backtest, market_snapshots
from app.contexts.market.infrastructure.sqlalchemy_provider import SqlAlchemyMarketDataProvider
from app.core.config import Settings
from app.db.models import (
    Base,
    DatasetSnapshotRecord,
    InstrumentRecord,
    MarketEtlRunRecord,
    PriceBarRecord,
    UniverseMembershipRecord,
    UniverseVersionRecord,
)
from app.workers import market as worker
from fastapi import HTTPException
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

TICKERS = ("HPG", "FPT", "TCB", "ACB", "VCB")


@pytest.fixture
def engine():
    url = os.getenv("FINAGENT_ETL_TEST_DATABASE_URL")
    schema = "qa_etl_" + uuid4().hex
    admin = None
    if url:
        admin = create_engine(url)
        with admin.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
        engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    else:
        engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
    Base.metadata.create_all(engine)
    now = datetime.now(UTC)
    with Session(engine) as db:
        db.add(
            UniverseVersionRecord(
                id="u",
                slug="ssi-supported-50",
                version=1,
                effective_at=now,
                criteria_json={},
                content_hash="a" * 64,
                status="published",
            )
        )
        for ticker in (*TICKERS, "VIC"):
            db.add(
                InstrumentRecord(
                    id=ticker,
                    ticker=ticker,
                    exchange="HOSE",
                    company_name=ticker,
                    sector="test",
                    currency="VND",
                    active=True,
                )
            )
        db.flush()
        for index, ticker in enumerate((*TICKERS, "VIC")):
            db.add(
                UniverseMembershipRecord(
                    universe_version_id="u",
                    instrument_id=ticker,
                    rank=index,
                    inclusion_reason="test",
                )
            )
        db.commit()
    yield engine
    engine.dispose()
    if admin:
        # Only the generated, isolated test schema is dropped, never public data.
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


class Client:
    def __init__(self, missing=(), invalid=(), duplicates=False, changed=False):
        self.missing, self.invalid = missing, invalid
        self.duplicates, self.changed = duplicates, changed

    async def ohlc(self, ticker, start, end, timeframe):
        if ticker in self.missing:
            return {"data": []}
        rows = []
        for i in range(3):
            day = (end - timedelta(days=3 - i)).replace(hour=0, minute=0, second=0, microsecond=0)
            price = 100 + i + (10 if self.changed else 0)
            rows.append(
                {
                    "timestamp": day.isoformat(),
                    "open": price,
                    "high": price + 2,
                    "low": price - 2,
                    "close": price,
                    "volume": 1000,
                    "value": price * 1000,
                }
            )
        if ticker in self.invalid:
            rows[0]["open"] = "Infinity"
        if self.duplicates:
            rows.append(dict(rows[-1]))
        return {"data": rows}


async def sync(engine, client):
    return await worker._sync_history(
        engine, client, TICKERS, history_days=400, protocol="v3", provider="ssi-fcdata-v3"
    )


@pytest.mark.asyncio
async def test_repeat_creates_new_receipt_but_no_duplicate_facts_or_snapshot(engine):
    first = await sync(engine, Client(duplicates=True))
    second = await sync(engine, Client(duplicates=True))
    assert first["dataset_snapshot_id"] == second["dataset_snapshot_id"]
    assert first["etl_run_id"] != second["etl_run_id"]
    assert first["bars_inserted"] == 15 and second["bars_inserted"] == 0
    with Session(engine) as db:
        runs = db.scalars(select(MarketEtlRunRecord)).all()
        assert len(runs) == 2
        assert all(r.status == "complete" for r in runs)
        assert all(
            (r.received_count, r.accepted_count, r.duplicate_count) == (20, 15, 5) for r in runs
        )
        assert db.scalar(select(func.count()).select_from(PriceBarRecord)) == 15
        assert db.scalar(select(func.count()).select_from(DatasetSnapshotRecord)) == 1


@pytest.mark.asyncio
async def test_missing_symbol_is_partial_and_never_publishes_a_complete_snapshot(engine):
    result = await sync(engine, Client(missing=("FPT",)))
    assert result["dataset_snapshot_id"] is None
    assert not result["coverage_complete"]
    with Session(engine) as db:
        run = db.get(MarketEtlRunRecord, result["etl_run_id"])
        assert run.status == "partial"
        assert run.quality["FPT"]["status"] == "failed"
        assert run.accepted_count == 12
        assert db.scalar(select(func.count()).select_from(DatasetSnapshotRecord)) == 0


@pytest.mark.asyncio
async def test_invalid_price_quarantines_whole_symbol_and_records_rejections(engine):
    result = await sync(engine, Client(invalid=("FPT",)))
    with Session(engine) as db:
        run = db.get(MarketEtlRunRecord, result["etl_run_id"])
        assert run.status == "partial" and run.snapshot_id is None
        assert (run.received_count, run.accepted_count, run.rejected_count) == (15, 12, 3)
        assert run.quality["FPT"]["reason"] == "non_finite_number"


@pytest.mark.asyncio
async def test_all_symbols_missing_records_failed_run_without_snapshot(engine):
    with pytest.raises(worker.MarketWorkerDataError):
        await sync(engine, Client(missing=TICKERS))
    with Session(engine) as db:
        run = db.scalar(select(MarketEtlRunRecord))
        assert run.status == "failed" and run.finished_at is not None
        assert run.error_code == "MarketWorkerDataError"
        assert run.snapshot_id is None


@pytest.mark.asyncio
async def test_provider_auth_failure_is_durable_and_does_not_leak_message(
    engine, monkeypatch, tmp_path
):
    async def fail(_):
        raise RuntimeError("secret-must-not-be-logged")

    monkeypatch.setattr(worker, "_issue_token", fail)
    settings = SimpleNamespace(
        ssi_live_enabled=True,
        ssi_fcdata_protocol="v3",
        ssi_fcdata_api_key="test",
        ssi_fcdata_api_secret="test",
    )
    with pytest.raises(RuntimeError):
        await worker._run_one_attempt(
            engine=engine,
            history_days=400,
            tickers=TICKERS,
            status_path=tmp_path / "status.json",
            settings=settings,
            protocol="v3",
            provider="ssi-fcdata-v3",
        )
    with Session(engine) as db:
        run = db.scalar(select(MarketEtlRunRecord))
        assert run.status == "failed" and run.error_code == "RuntimeError"
        assert "secret" not in str(run.quality)


@pytest.mark.asyncio
async def test_api_chart_and_backtest_share_frozen_snapshot_after_new_revision(engine, monkeypatch):
    first = await sync(engine, Client())
    sid = first["dataset_snapshot_id"]
    factory = sessionmaker(engine)
    settings = Settings(_env_file=None, market_data_mode="live")
    monkeypatch.setattr(backtest, "get_settings", lambda: settings)
    monkeypatch.setattr(market_snapshots, "get_settings", lambda: settings)
    monkeypatch.setattr(backtest, "_session_factory", lambda _: factory)
    provider = SqlAlchemyMarketDataProvider(factory, snapshot_id=sid)
    assert {r.ticker for r in provider.list_instruments()} == set(TICKERS)
    with Session(engine) as db:
        chart = market_snapshots.snapshot_history(sid, "HPG", db)
        old_hash = chart["snapshot"]["content_hash"]
    replay = backtest.run_backtest(backtest.BacktestRequest(dataset_snapshot_id=sid))
    assert replay["dataset_snapshot_id"] == sid == chart["dataset_snapshot_id"]
    assert replay["calendar_alignment"]["common_sessions"] == len(chart["bars"]) == 3
    assert set(replay["calendar_alignment"]["input_sessions"]) == set(TICKERS)
    assert replay["dataset_snapshot"]["replay_policy"] == "retrospective_observed_history"
    newer = await sync(engine, Client(changed=True))
    assert newer["dataset_snapshot_id"] != sid
    with Session(engine) as db:
        frozen = market_snapshots.snapshot_history(sid, "HPG", db)
        assert frozen["bars"] == chart["bars"]
        assert frozen["snapshot"]["content_hash"] == old_hash
        assert db.scalar(select(func.count()).select_from(DatasetSnapshotRecord)) == 2
        with pytest.raises(HTTPException):
            market_snapshots.snapshot_history(sid, "VIC", db)
    assert backtest.run_backtest(backtest.BacktestRequest(dataset_snapshot_id=sid)) == replay
    for request in [
        backtest.BacktestRequest(),
        backtest.BacktestRequest(dataset_snapshot_id="fixture-core-v0"),
    ]:
        with pytest.raises(HTTPException) as error:
            backtest.run_backtest(request)
        assert error.value.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind", ["missing_volume", "malformed_row", "conflicting_duplicate", "future_row"]
)
async def test_bad_history_cannot_be_silently_treated_as_complete(engine, kind):
    class BadClient(Client):
        async def ohlc(self, ticker, start, end, timeframe):
            payload = await super().ohlc(ticker, start, end, timeframe)
            if ticker == "FPT":
                if kind == "missing_volume":
                    payload["data"][0].pop("volume")
                elif kind == "malformed_row":
                    payload["data"].append(None)
                elif kind == "conflicting_duplicate":
                    payload["data"].append({**payload["data"][0], "volume": 2000})
                else:
                    payload["data"][0]["timestamp"] = (end + timedelta(days=1)).isoformat()
            return payload

    result = await sync(engine, BadClient())
    with Session(engine) as db:
        run = db.get(MarketEtlRunRecord, result["etl_run_id"])
        assert run.status == "partial" and run.snapshot_id is None
        assert run.quality["FPT"]["status"] == "failed"
        assert run.quality["FPT"]["rejected_count"] >= 3


@pytest.mark.asyncio
async def test_periodic_auth_failure_also_has_a_durable_run(engine, monkeypatch, tmp_path):
    import asyncio

    calls = 0

    async def advance(_):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise asyncio.CancelledError

    async def reject():
        raise RuntimeError("private-message-not-persisted")

    monkeypatch.setattr(worker.asyncio, "sleep", advance)
    monkeypatch.setattr(worker, "_issue_token", reject)
    with pytest.raises(asyncio.CancelledError):
        await worker._periodic_history_sync(
            engine=engine,
            history_days=400,
            tickers=TICKERS,
            status_path=tmp_path / "periodic.json",
            status={},
            protocol="v3",
            provider="ssi-fcdata-v3",
        )
    with Session(engine) as db:
        run = db.scalar(select(MarketEtlRunRecord))
        assert run.status == "failed" and run.error_code == "RuntimeError"
        assert "private-message" not in str(run.quality)
