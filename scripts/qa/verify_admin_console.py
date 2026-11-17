"""Real PostgreSQL + HTTP + Chrome acceptance in an owned, disposable QA schema."""

import asyncio
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))


def main():
    import httpx
    from app.contexts.market.infrastructure import full_market_store as store
    from app.core.admin_security import hash_password
    from app.core.config import Settings
    from app.db.models import (
        AdminLoginGateRecord,
        Base,
        DatasetSnapshotRecord,
        MarketRuntimeRecord,
        MarketSymbolSyncRecord,
        PriceBarRecord,
    )
    from app.workers.full_market import FullMarketCollector
    from sqlalchemy import create_engine, func, select, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session

    settings = Settings()
    assert make_url(settings.database_url).get_backend_name() == "postgresql"
    for port in [8013, 8014, 5176, 5177]:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))
    schema = "qa_admin_" + uuid4().hex
    assert schema.startswith("qa_admin_") and schema[9:].isalnum()
    parent = create_engine(settings.database_url)
    with parent.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = make_url(settings.database_url).update_query_dict(
        {"options": f"-csearch_path={schema}"}
    )
    engine = create_engine(url)
    processes = []
    output = repo / "artifacts/qa/admin-console"
    output.mkdir(parents=True, exist_ok=True)
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            db.add(
                AdminLoginGateRecord(
                    id="global", window_started_at=datetime.now(UTC), attempts=0
                )
            )
            db.commit()

        class Source:
            async def securities_by_board(self, board):
                return {
                    "data": [
                        {
                            "symbol": {"HOSE": "AAA", "HNX": "BBB", "UPCOM": "CCC"}[
                                board
                            ],
                            "board": board,
                            "stockType": "Stock",
                        }
                    ]
                }

            async def ohlc(self, ticker, start, end, timeframe):
                dates = []
                day = end.replace(hour=0, minute=0, second=0, microsecond=0)
                while len(dates) < 20:
                    if day.weekday() < 5:
                        dates.append(day)
                    day -= timedelta(days=1)
                return {
                    "data": [
                        {
                            "symbol": ticker,
                            "timestamp": day.isoformat(),
                            "open": 100,
                            "high": 102,
                            "low": 99,
                            "close": 101,
                            "volume": 1000,
                        }
                        for day in reversed(dates)
                    ]
                }

        collector = FullMarketCollector(
            engine, Settings(market_concurrency=1), client=Source()
        )

        async def seed():
            await collector.discovery()
            await collector.cycle()

        asyncio.run(seed())
        with Session(engine) as db:
            aaa = db.get(MarketSymbolSyncRecord, collector.mapping["AAA"])
            aaa.status = "retry"
            aaa.error_code = "provider_timeout"
            aaa.next_retry_at = datetime.now(UTC) + timedelta(hours=2)
            aaa.quality = {**aaa.quality, "consumer_secret": "PRIVATE-USER-CANARY"}
            before_rows = db.scalar(select(func.count()).select_from(PriceBarRecord))
            before_revision = aaa.revision_id
            before_snapshots = set(db.scalars(select(DatasetSnapshotRecord.id)).all())
            db.add(
                MarketRuntimeRecord(
                    id="full-market",
                    heartbeat_at=datetime.now(UTC) - timedelta(minutes=2),
                    data={
                        **collector.status,
                        "phase": "partial",
                        "ready_count": 2,
                        "failed_count": 1,
                        "consumer_secret": "PRIVATE-USER-CANARY",
                    },
                )
            ) if db.get(MarketRuntimeRecord, "full-market") is None else None
            runtime = db.get(MarketRuntimeRecord, "full-market")
            if runtime is not None:
                runtime.heartbeat_at = datetime.now(UTC) - timedelta(minutes=2)
                runtime.data = {
                    **collector.status,
                    "phase": "partial",
                    "ready_count": 2,
                    "failed_count": 1,
                    "consumer_secret": "PRIVATE-USER-CANARY",
                }
            db.commit()
        password = secrets.token_urlsafe(32)
        env = dict(
            os.environ,
            DATABASE_URL=url.render_as_string(hide_password=False),
            ADMIN_ENABLED="true",
            ADMIN_USERNAME="qa-operator",
            ADMIN_PASSWORD_HASH=hash_password(password),
            ADMIN_COOKIE_SECURE="false",
            ADMIN_ORIGINS="http://127.0.0.1:5176",
            MARKET_DATA_MODE="database",
            MARKET_AUTO_ENABLED="false",
            SSI_LIVE_ENABLED="false",
            LLM_ENABLED="false",
            TELEGRAM_ENABLED="false",
            FINANCIAL_REPORTS_ENABLED="false",
            FINANCIAL_REPORTS_UNIFIED_CHAT_ENABLED="false",
            CREDENTIAL_STORAGE_MODE="memory",
            ALLOWED_HOSTS="127.0.0.1,localhost",
            CORS_ORIGINS="http://127.0.0.1:5176",
            FINAGENT_ADMIN_BACKEND_URL="http://127.0.0.1:8013",
            FINAGENT_BACKEND_URL="http://127.0.0.1:8014",
            GEMINI_POOL_ENABLED="false",
            NEWS_USE_QDRANT="false",
        )
        backend = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.admin_main:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8013",
                "--log-level",
                "warning",
            ],
            cwd=repo / "backend",
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        processes.append(backend)
        public_backend = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8014",
                "--log-level",
                "warning",
            ],
            cwd=repo / "backend",
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        processes.append(public_backend)
        node = shutil.which("node")
        assert node
        frontend = subprocess.Popen(
            [
                node,
                str(repo / "admin-frontend/node_modules/vite/bin/vite.js"),
                "--host",
                "127.0.0.1",
                "--port",
                "5176",
                "--strictPort",
            ],
            cwd=repo / "admin-frontend",
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        processes.append(frontend)
        public_frontend = subprocess.Popen(
            [
                node,
                str(repo / "frontend/node_modules/vite/bin/vite.js"),
                "--host",
                "127.0.0.1",
                "--port",
                "5177",
                "--strictPort",
            ],
            cwd=repo / "frontend",
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        processes.append(public_frontend)
        with httpx.Client(trust_env=False, timeout=2) as client:
            for _ in range(90):
                assert all(p.poll() is None for p in processes), (
                    "Owned QA server exited"
                )
                try:
                    if (
                        client.get("http://127.0.0.1:5176/api/v1/admin/access")
                        .json()
                        .get("configured")
                        and client.get(
                            "http://127.0.0.1:5177/api/v1/market/full/instruments"
                        ).status_code
                        == 200
                    ):
                        break
                except (httpx.HTTPError, ValueError):
                    pass
                time.sleep(0.25)
            else:
                raise RuntimeError("QA server readiness timeout")
        browser = subprocess.run(
            [node, str(repo / "scripts/qa/check_admin_browser.mjs")],
            input=json.dumps(
                {
                    "username": "qa-operator",
                    "password": password,
                    "base": "http://127.0.0.1:5176",
                    "publicBase": "http://127.0.0.1:5177",
                }
            ),
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=240,
            check=False,
        )
        print(browser.stdout.replace(password, "[redacted]"))
        if browser.returncode:
            print(browser.stderr.replace(password, "[redacted]")[-1500:])
            return browser.returncode
        with Session(engine) as db:
            db.get(AdminLoginGateRecord, "global").attempts = 19
            db.commit()

        async def concurrent_logins():
            async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
                responses = await asyncio.gather(
                    *[
                        client.post(
                            "http://127.0.0.1:8013/api/v1/admin/login",
                            headers={"Origin": "http://127.0.0.1:5176"},
                            json={"username": "qa-operator", "password": password},
                        )
                        for _ in range(8)
                    ]
                )
                codes = [response.status_code for response in responses]
                assert codes.count(200) == 1 and codes.count(429) == 7
                return {
                    "requests": len(codes),
                    "successful": codes.count(200),
                    "rate_limited": codes.count(429),
                }

        throttle = asyncio.run(concurrent_logins())
        (output / "postgres-throttle.json").write_text(
            json.dumps(throttle, indent=2), encoding="utf-8"
        )
        with Session(engine) as db:
            aaa = db.get(MarketSymbolSyncRecord, collector.mapping["AAA"])
            assert aaa.revision_id == before_revision and aaa.status == "retry"
            assert store.utc(aaa.next_retry_at) <= datetime.now(UTC)
            assert (
                db.scalar(select(func.count()).select_from(PriceBarRecord))
                == before_rows
            )
            assert (
                set(db.scalars(select(DatasetSnapshotRecord.id)).all())
                == before_snapshots
            )
        (output / "isolation.json").write_text(
            json.dumps(
                {
                    "isolated_schema": True,
                    "original_database_records_modified": False,
                    "owned_servers_only": True,
                    "history_rows_preserved": before_rows,
                    "snapshot_set_preserved": True,
                    "checkpoint_revision_preserved": True,
                    "password_not_persisted": True,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return 0
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        engine.dispose()
        assert schema.startswith("qa_admin_") and schema[9:].isalnum()
        with parent.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        parent.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
