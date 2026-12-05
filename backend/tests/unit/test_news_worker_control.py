"""Admin and the existing RSS scheduler share one transactional manual slot."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from app.api.v1 import admin_news
from app.contexts.news.infrastructure import worker_control
from app.contexts.news.infrastructure.worker_control import (
    NewsWorkerControl,
    WorkerUnavailable,
    queue_worker_refresh,
    read_worker_control,
)
from app.core import admin_security
from app.core.admin_security import COOKIE, auth_version, digest
from app.core.config import Settings
from app.db.models import AdminAuditRecord, AdminSessionRecord, Base, NewsWorkerRuntimeRecord
from app.db.session import get_db
from app.workers import news
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

START = datetime(2026, 11, 25, 3, tzinfo=UTC)
REFRESH = "/api/v1/admin/news/refresh"


@pytest.fixture
def database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'control.sqlite3'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as db:
        db.add(NewsWorkerRuntimeRecord(id="rss"))
    yield factory
    engine.dispose()


def test_admin_queue_requires_auth_csrf_and_fresh_worker(database, monkeypatch):
    settings = Settings(
        _env_file=None,
        admin_enabled=True,
        admin_password_hash="scrypt-v1$test-settings",
        admin_cookie_secure=False,
        admin_username="operator",
        admin_origins="http://localhost:5174",
    )
    monkeypatch.setattr(admin_news, "get_settings", lambda: settings)
    monkeypatch.setattr(admin_security, "get_settings", lambda: settings)
    monkeypatch.setattr(worker_control, "_now", lambda _: START)
    app = FastAPI()
    app.include_router(admin_news.router, prefix="/api/v1")

    def sessions():
        with database() as db:
            yield db

    app.dependency_overrides[get_db] = sessions
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get(REFRESH).status_code == 401
    assert client.post(REFRESH).status_code == 401
    csrf = "operator-csrf"
    token = "t" * 43
    with database.begin() as db:
        now = datetime.now(UTC)
        db.add(AdminSessionRecord(
            token_hash=digest(token),
            csrf_token=csrf,
            auth_version=auth_version(),
            created_at=now,
            last_seen_at=now,
            expires_at=now + timedelta(hours=1),
        ))
    client.cookies.set(COOKIE, token)
    origin = {"Origin": "http://localhost:5174"}
    assert client.post(REFRESH, headers=origin).status_code == 403
    headers = {**origin, "X-Admin-CSRF": csrf}
    assert client.get(REFRESH).json()["status"] == "unavailable"
    assert client.post(REFRESH, headers=headers).status_code == 503

    control = NewsWorkerControl(database, interval_seconds=1800, cycle_timeout_seconds=60)
    assert control.tick(600) is None
    recorded_audit = admin_news.audit

    def reject_audit(*args, **kwargs):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(admin_news, "audit", reject_audit)
    assert client.post(REFRESH, headers=headers).status_code == 500
    assert client.get(REFRESH).json()["request"] is None
    monkeypatch.setattr(admin_news, "audit", recorded_audit)
    first = client.post(REFRESH, headers=headers, json={})
    assert first.status_code == 202
    assert first.json()["status"] == "queued" and not first.json()["duplicate"]
    request_id = first.json()["request_id"]
    assert client.post(REFRESH, headers=headers).json() == {
        "status": "queued", "request_id": request_id, "duplicate": True,
    }
    assert control.tick(600).request_id == request_id
    assert client.post(REFRESH, headers=headers).json() == {
        "status": "running", "request_id": request_id, "duplicate": True,
    }
    control.finish("partial")
    observed = client.get(REFRESH).json()
    assert observed["status"] == "idle"
    assert observed["request"]["status"] == "completed"
    assert observed["request"]["outcome"] == "partial"
    assert observed["interval_seconds"] == 1800
    assert token not in str(observed) and "worker_id" not in observed
    with database() as db:
        audit = list(db.scalars(select(AdminAuditRecord).order_by(AdminAuditRecord.created_at)))
        assert [row.outcome for row in audit] == ["queued", "already_active", "already_active"]
        assert all(
            row.actor == "operator" and row.action == "refresh_rss" and row.targets == [request_id]
            for row in audit
        )


def test_concurrent_requests_reuse_single_slot_and_scheduled_cycle(database):
    control = NewsWorkerControl(database, interval_seconds=1800, cycle_timeout_seconds=60)
    assert control.tick(10) is None

    def queue():
        with database.begin() as db:
            return queue_worker_refresh(db)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(lambda _: queue(), range(2))
    assert first["request_id"] == second["request_id"]
    assert sorted([first["duplicate"], second["duplicate"]]) == [False, True]
    assert control.tick(10) is None
    periodic = control.tick(0)
    assert periodic.scheduled and periodic.request_id == first["request_id"]
    control.finish("ok")
    assert control.tick(0).request_id is None
    assert queue() == {"status": "running", "request_id": None, "duplicate": True}


def test_stale_worker_never_looks_live_and_abandoned_request_is_interrupted(
    database, monkeypatch,
):
    now = START
    monkeypatch.setattr(worker_control, "_now", lambda _: now)
    old = NewsWorkerControl(database, interval_seconds=1800, cycle_timeout_seconds=60)
    new = NewsWorkerControl(database, interval_seconds=1800, cycle_timeout_seconds=60)
    assert old.tick(300) is None
    with database.begin() as db:
        result = queue_worker_refresh(db)
    assert old.tick(300).request_id == result["request_id"]
    with pytest.raises(WorkerUnavailable):
        new.tick(0)

    now += timedelta(seconds=81)
    with database() as db:
        state = read_worker_control(db)
        assert state["status"] == "unavailable" and state["next_due_at"] is None
    with pytest.raises(WorkerUnavailable), database.begin() as db:
        queue_worker_refresh(db)
    assert new.tick(0).request_id is None
    old.stop()  # An expired owner cannot clear the new worker's lease.
    with database() as db:
        state = read_worker_control(db)
        assert state["status"] == "running"
        assert state["request"]["status"] == "interrupted"


def test_archive_lease_keeps_manual_rss_request_queued(database):
    control = NewsWorkerControl(database, interval_seconds=1800, cycle_timeout_seconds=60)
    assert control.tick(20, archive_due=True) is None
    archive = control.tick(300, archive_due=True)
    assert archive.archive and archive.request_id is None
    with database.begin() as db:
        request = queue_worker_refresh(db)
    control.finish("ok")
    manual = control.tick(300, archive_due=True)
    assert not manual.archive and manual.request_id == request["request_id"]
    control.finish("ok")
    assert control.tick(0, archive_due=True).scheduled


@pytest.mark.asyncio
@pytest.mark.parametrize("old_keeps_lease", [False, True])
async def test_replacement_waits_only_until_original_lease_deadline(
    database, monkeypatch, tmp_path, old_keeps_lease,
):
    elapsed = 0.0
    ready_times = []
    calls = []
    monkeypatch.setattr(worker_control, "_now", lambda _: START + timedelta(seconds=elapsed))
    monkeypatch.setattr(news, "monotonic", lambda: elapsed)
    old = NewsWorkerControl(database, 1800, 60)
    new = NewsWorkerControl(database, 1800, 60)
    assert old.tick(300) is None

    async def wait(delay):
        nonlocal elapsed
        elapsed += delay
        if old_keeps_lease:
            old.tick(300)

    class StopTest(Exception):
        pass

    async def stop(_):
        raise StopTest

    async def refresh(*, settings):
        calls.append(elapsed)
        return {"status": "ok", "warnings": []}

    monkeypatch.setattr(news.asyncio, "sleep", wait)
    with pytest.raises(WorkerUnavailable if old_keeps_lease else StopTest):
        await news._run_news_worker(
            1800, settings=Settings(_env_file=None, news_worker_state_dir=tmp_path),
            refresh=refresh, sleeper=stop, control=new,
            on_ready=lambda: ready_times.append(elapsed),
        )
    if old_keeps_lease:
        assert elapsed == 25 and not ready_times and not calls
    else:
        assert elapsed == 20 and calls == ready_times == [20]


@pytest.mark.asyncio
async def test_manual_cycle_uses_existing_refresh_and_preserves_cadence(
    database, monkeypatch, tmp_path,
):
    elapsed = 0.0
    calls = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return START + timedelta(seconds=elapsed)

    class StopTest(Exception):
        pass

    monkeypatch.setattr(news, "monotonic", lambda: elapsed)
    monkeypatch.setattr(news, "datetime", Clock)
    monkeypatch.setattr(worker_control, "_now", lambda _: Clock.now(UTC))
    request = None

    async def pause(delay):
        nonlocal elapsed, request
        elapsed += delay
        if request is None:
            with database.begin() as db:
                request = queue_worker_refresh(db)
        if len(calls) == 2:
            raise StopTest

    async def refresh(*, settings):
        calls.append(elapsed)
        return {"status": "ok", "ingested_count": 1, "warnings": []}

    control = NewsWorkerControl(database, interval_seconds=1800, cycle_timeout_seconds=60)
    with pytest.raises(StopTest):
        await news._run_news_worker(
            1800, settings=Settings(_env_file=None, news_worker_state_dir=tmp_path),
            refresh=refresh, sleeper=pause, control=control,
        )
    assert calls == [0, 60]
    receipts = [json.loads(line) for line in (tmp_path / "cycles.jsonl").read_text().splitlines()]
    assert [record["scheduled"] for record in receipts] == [True, False]
    assert receipts[1]["request_id"] == request["request_id"]
    assert receipts[0]["next_due_at"] == receipts[1]["next_due_at"]
    with database() as db:
        assert read_worker_control(db)["request"]["status"] == "completed"
