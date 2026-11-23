"""Controlled provider over real WebSocket -> PostgreSQL/SQLite -> cached API."""

import asyncio
import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import websockets
from app.api.v1.market_full import router
from app.contexts.market.infrastructure import full_market_store as store
from app.core.config import Settings
from app.db.models import QuoteEventRecord
from app.db.session import get_db
from app.workers.full_market import FullMarketCollector
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_full_market_store import engine as engine
from test_full_market_store import master


async def test_real_socket_reconnect_replay_and_cached_api(engine):
    now = datetime.now(UTC)
    _, mapping = store.save_discovery(engine, master("AAA"), now)
    allow_first = asyncio.Event()
    first_persisted = asyncio.Event()
    replay_persisted = asyncio.Event()
    finished = asyncio.Event()
    subscriptions = []
    authorizations = []
    times = {}
    pongs = []

    async def frame(connection, price, volume, event_time=None, symbol="AAA"):
        await connection.send(
            json.dumps(
                {
                    "channel": "DATA",
                    "topic": "trade.AAA",
                    "data": {
                        "s": symbol,
                        "t": (event_time or now - timedelta(seconds=2)).isoformat(),
                        "p": price,
                        "q": 10,
                        "v": volume,
                    },
                }
            )
        )

    async def provider(connection):
        subscription = json.loads(await connection.recv())
        subscriptions.append(subscription)
        authorizations.append(connection.request.headers.get("Authorization"))
        await connection.send(
            json.dumps({"method": "SUBSCRIBE", "channel": "DATA", "status": "ok"})
        )
        if len(subscriptions) == 1:
            await connection.send(
                json.dumps({"method": "PING", "channel": "HEARTBEAT", "time": "provider-clock"})
            )
            pongs.append(json.loads(await connection.recv()))
            await allow_first.wait()
            times["first_sent"] = time.perf_counter()
            await frame(connection, 100, 100)
            await frame(connection, 100, 100)
            await frame(connection, "NaN", 100)
            await frame(connection, 500, 100, symbol="VN30F2612")
            await first_persisted.wait()
            times["disconnected"] = time.perf_counter()
            await connection.close(code=1012, reason="controlled provider restart")
        else:
            times["reconnected"] = time.perf_counter()
            await frame(connection, 100, 100)
            await replay_persisted.wait()
            times["update_sent"] = time.perf_counter()
            await frame(connection, 110, 200, now - timedelta(seconds=1))
            await frame(connection, 80, 50, now - timedelta(seconds=3))
            await finished.wait()

    class Tokens:
        current_token = None
        count = 0

        async def token(self):
            if self.current_token is None:
                self.count += 1
                self.current_token=f"controlled-data-token-{self.count}"
            return self.current_token

    async def wait_for(predicate, timeout=30):
        deadline = time.monotonic() + timeout
        while not predicate():
            assert time.monotonic() < deadline, "Controlled stream condition timed out"
            await asyncio.sleep(0.01)

    application = FastAPI()
    application.include_router(router, prefix="/api/v1")

    def database():
        with Session(engine) as db:
            yield db

    application.dependency_overrides[get_db] = database
    async with websockets.serve(provider, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        collector = FullMarketCollector(
            engine, Settings(ssi_stream_url=f"ws://127.0.0.1:{port}"), client=Tokens()
        )
        collector.master = master("AAA")
        collector.mapping = mapping
        stream = asyncio.create_task(collector.stream())
        writer = asyncio.create_task(collector.quote_writer())
        try:
            await wait_for(lambda: collector.status["stream_state"] == "connected_idle")
            assert collector.status["received_events"] == 0
            allow_first.set()
            await wait_for(lambda: collector.status.get("quote_flushes", 0) >= 1)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application), base_url="http://test"
            ) as api:
                first = (await api.get("/api/v1/market/full/instruments")).json()["items"][0]
                assert float(first["price"]) == 100 and first["channel"] == "ssi_v3_trade"
                times["first_visible"] = time.perf_counter()
                first_persisted.set()
                await wait_for(lambda: collector.status.get("quote_flushes", 0) >= 2)
                with Session(engine) as db:
                    assert len(db.scalars(select(QuoteEventRecord)).all()) == 1
                assert collector.status["persisted_events"] == 1
                replay_persisted.set()
                await wait_for(lambda: collector.status.get("quote_flushes", 0) >= 3)
                final = (await api.get("/api/v1/market/full/instruments")).json()["items"][0]
                times["update_visible"] = time.perf_counter()
                assert float(final["price"]) == 110 and final["volume"] == 200
            assert subscriptions[0] == subscriptions[1]
            assert authorizations[:2] == [
                "Bearer controlled-data-token-1",
                "Bearer controlled-data-token-2",
            ]
            assert pongs == [{"method": "PONG", "channel": "HEARTBEAT", "time": "provider-clock"}]
            assert collector.status["invalid_events"] == 1
            assert collector.status["out_of_order_events"] == 1
            with Session(engine) as db:
                assert len(db.scalars(select(QuoteEventRecord)).all()) == 2
            if directory := os.getenv("FINAGENT_ETL_MEASURE_DIR"):
                report = {
                    "kind": "controlled_provider_real_websocket_database_and_ASGI",
                    "first_send_to_api_ms": 1000 * (times["first_visible"] - times["first_sent"]),
                    "reconnect_seconds": times["reconnected"] - times["disconnected"],
                    "update_send_to_api_ms": 1000
                    * (times["update_visible"] - times["update_sent"]),
                    "replayed_rows_added": 0,
                    "archive_rows": 2,
                    "out_of_order_ignored": 1,
                    "out_of_scope_ignored": collector.status["unknown_symbols"],
                    "provider_tokens_used": collector.client.count,
                    "provider_subscriptions": len(subscriptions),
                }
                output = Path(directory)
                output.mkdir(parents=True, exist_ok=True)
                (output / f"controlled-socket-{engine.dialect.name}.json").write_text(
                    json.dumps(report, indent=2)
                )
        finally:
            finished.set()
            collector.stop.set()
            for task in (stream, writer):
                task.cancel()
            await asyncio.gather(stream, writer, return_exceptions=True)


async def test_whole_stock_burst_is_bounded_and_visible_through_paginated_api(engine):
    from types import SimpleNamespace

    from app.workers.full_market import stock_topics
    from sqlalchemy import func

    count = 1517
    metadata = master(*(f"X{i:04}" for i in range(count)))
    now = datetime.now(UTC)
    _, mapping = store.save_discovery(engine, metadata, now)
    begin = asyncio.Event()
    finish = asyncio.Event()
    sent = {}
    errors = []

    async def provider(connection):
        try:
            request = json.loads(await connection.recv())
            assert set(request["topics"]) == set(stock_topics(metadata))
            await connection.send(
                json.dumps({"method": "SUBSCRIBE", "channel": "DATA", "status": "ok"})
            )
            await begin.wait()
            for price, volume in ((100, 100), (101, 200)):
                for ticker in metadata:
                    if price == 101:
                        sent[ticker] = time.perf_counter()
                    await connection.send(
                        json.dumps(
                            {
                                "channel": "DATA",
                                "topic": "trade." + ticker,
                                "data": {
                                    "s": ticker,
                                    "t": (now - timedelta(seconds=2)).isoformat(),
                                    "p": price,
                                    "q": 10,
                                    "v": volume,
                                },
                            }
                        )
                    )
            await finish.wait()
        except Exception as exc:
            errors.append(type(exc).__name__)
            raise

    async def token():
        return "controlled-burst-token"

    async def wait_for(predicate):
        deadline = time.monotonic() + 30
        while not predicate():
            assert time.monotonic() < deadline, (errors, "burst timed out")
            await asyncio.sleep(0.01)

    application = FastAPI()
    application.include_router(router, prefix="/api/v1")

    def database():
        with Session(engine) as db:
            yield db

    application.dependency_overrides[get_db] = database
    async with websockets.serve(provider, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        collector = FullMarketCollector(
            engine,
            Settings(ssi_stream_url=f"ws://127.0.0.1:{port}"),
            client=SimpleNamespace(token=token, current_token=None),
        )
        collector.master = metadata
        collector.mapping = mapping
        stream = asyncio.create_task(collector.stream())
        writer = asyncio.create_task(collector.quote_writer())
        peak_pending = 0
        try:
            await wait_for(lambda: collector.status["stream_state"] == "connected_idle")
            begin.set()
            deadline = time.monotonic() + 30
            while collector.status["received_events"] < count * 2:
                peak_pending = max(peak_pending, len(collector.pending))
                assert peak_pending <= count
                assert time.monotonic() < deadline, (errors, collector.status)
                await asyncio.sleep(0.005)
            await wait_for(
                lambda: (
                    collector.status.get("quote_flush_last_received_at")
                    == collector.status.get("last_trade_at")
                )
            )
            latencies = []
            seen = set()
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application), base_url="http://test"
            ) as api:
                for offset in range(0, count, 200):
                    response = await api.get(
                        "/api/v1/market/full/instruments", params={"offset": offset, "limit": 200}
                    )
                    response.raise_for_status()
                    page = response.json()
                    assert page["total"] == count
                    for item in page["items"]:
                        assert (
                            item["asset_type"] == "Stock"
                            and float(item["price"]) == 101
                            and item["volume"] == 200
                        )
                        seen.add(item["ticker"])
                        latencies.append((time.perf_counter() - sent[item["ticker"]]) * 1000)
            assert len(seen) == count and not errors
            with Session(engine) as db:
                archived = db.scalar(select(func.count()).select_from(QuoteEventRecord))
            assert count <= archived <= count * 2
            if directory := os.getenv("FINAGENT_ETL_MEASURE_DIR"):
                latencies.sort()
                report = {
                    "kind": "controlled_whole_stock_burst_real_socket_database_ASGI",
                    "symbols": count,
                    "frames": count * 2,
                    "api_symbols_verified": len(seen),
                    "peak_pending_symbols": peak_pending,
                    "archived_sampled_events": archived,
                    "source_send_to_api_observation_ms": {
                        "p50": latencies[len(latencies) // 2],
                        "p95": latencies[int(len(latencies) * 0.95)],
                        "max": max(latencies),
                    },
                    "last_batch_receive_to_db_max_ms": collector.status["quote_queue_to_db_max_ms"],
                }
                (Path(directory) / f"controlled-burst-{engine.dialect.name}.json").write_text(
                    json.dumps(report, indent=2)
                )
        finally:
            finish.set()
            collector.stop.set()
            for task in (stream, writer):
                task.cancel()
            await asyncio.gather(stream, writer, return_exceptions=True)
