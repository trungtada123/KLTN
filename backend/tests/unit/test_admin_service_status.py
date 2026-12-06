"""Operational views preserve evidence, tenancy boundaries, and unknown state."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from app.api.v1 import admin_services
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable
from app.core import operations_status
from app.core.config import Settings
from app.db.models import Base, DatasetSnapshotRecord, MarketFullSnapshotRecord
from app.integrations.financial_reports import FinancialReports
from app.integrations.telegram_bot import TelegramBot
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


def test_telegram_observation_returns_only_fresh_public_state(tmp_path):
    now = datetime.now(UTC)
    state = tmp_path / "state-123456789.status.json"
    state.write_text(json.dumps({
        "state": "polling", "updated_at": now.isoformat(),
        "active_updates": 2, "failed_updates": True, "chat_id": 654321, "token": "private-value",
    }))
    (tmp_path / "state-private.status.json").write_text(json.dumps({
        "state": "failed", "updated_at": (now + timedelta(seconds=1)).isoformat(),
    }))

    assert admin_services.telegram_observation(tmp_path, now + timedelta(seconds=2)) == {
        "status": "polling", "observed_at": now, "active_updates": 2, "failed_updates": None,
    }
    assert admin_services.telegram_observation(tmp_path, now + timedelta(minutes=3)) == {
        "status": "stale", "observed_at": now, "active_updates": None, "failed_updates": None,
    }


@pytest.mark.asyncio
async def test_terminal_telegram_failure_is_visible_without_refreshing_polling_heartbeat(tmp_path, monkeypatch):
    bot = TelegramBot(Settings(
        _env_file=None,
        telegram_bot_token="12345678:" + "x" * 35,
        telegram_state_path=str(tmp_path / "state.sqlite3"),
    ), pace_outbound=False)
    bot.state.enqueue_update(99, {"update_id": 99, "message": {"text": "/news FPT"}})
    bot._status("polling", active_updates=0)
    initial = admin_services.telegram_observation(tmp_path, datetime.now(UTC))
    assert initial["failed_updates"] == 0

    async def failed_handler(client, payload):
        raise ValueError("private diagnostic marker")

    monkeypatch.setattr(bot, "handle_update", failed_handler)
    async with httpx.AsyncClient() as client:
        await bot._dispatch(client, bot.state.claim_next())

    record = bot.state.get_update(99)
    assert (record.status, record.failure_code, record.payload) == ("failed", "ValueError", {})
    assert bot.state.claim_next() is None
    assert admin_services.telegram_observation(tmp_path, datetime.now(UTC)) == {
        **initial, "failed_updates": 1,
    }
    assert admin_services.telegram_observation(tmp_path, initial["observed_at"] + timedelta(minutes=3)) == {
        **initial, "status": "stale", "active_updates": None, "failed_updates": None,
    }
    assert "private diagnostic marker" not in bot.state_path.with_suffix(".status.json").read_text()


def test_runtime_receipt_keeps_only_evidence_and_masks_stale_observations(tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None,
        operations_status_dir=tmp_path,
        llm_enabled=True,
        gemini_api_key="unpublished-api-key",
        gemini_model="gemini-3.5-flash-lite",
    )
    monkeypatch.setattr(operations_status, "get_settings", lambda: settings)
    monkeypatch.setattr(operations_status, "_pending", {})
    manifest, index = "a" * 64, "b" * 64

    class Reports:
        enabled = True

        def operations_catalog(self):
            return {
                "worker_startup": "ready",
                "worker_status": "ready",
                "catalog_release": {
                    "source_manifest_sha256": manifest, "exact_index_sha256": index,
                },
                "documents": [{"path": "/private/path.pdf"}],
            }

    error = GeminiUnavailable(
        "private-body", reason="provider_unavailable", status_code=503,
        provider_status_codes=(503, 503),
    )
    operations_status.record_gemini_stage("routing", "failed", error=error)
    operations_status.record_gemini_stage("sql_generation", "ok", model="gemini-3.5-flash-lite")
    operations_status._publish_heartbeat(tmp_path, settings, Reports())
    now = datetime.now(UTC)
    financial = operations_status.financial_observation(tmp_path, now)
    assert financial["status"] == "ready" and financial["source"] == "main_api"
    assert financial["catalog_release"]["source_manifest_sha256"] == manifest
    gemini = operations_status.gemini_observation(tmp_path, now)
    assert gemini["configured"] and gemini["status"] == "observed"
    assert gemini["model"] == "gemini-3.5-flash-lite"
    stages = {stage["stage"]: stage for stage in gemini["stages"]}
    assert stages["routing"]["status"] == "failed" and stages["routing"]["http_status"] == 503
    assert stages["sql_generation"]["status"] == "ok"
    assert stages["synthesis"]["status"] == "unknown"
    forbidden = ("private-body", "unpublished-api-key", "/private/path")
    for path in tmp_path.iterdir():
        serialized = path.read_text()
        assert not any(value in serialized for value in forbidden)

    old = now + timedelta(hours=2)
    stale = operations_status.financial_observation(tmp_path, old)
    assert stale["status"] == "unknown" and stale["last_status"] == "ready"
    assert stale["observed_at"] == financial["observed_at"] and stale["catalog_release"] is None
    stale = operations_status.gemini_observation(tmp_path, old)
    assert stale["status"] == "unknown" and stale["configured"] is None
    assert stale["stages"][0]["status"] == "unknown" and stale["stages"][0]["http_status"] == 503


def test_financial_operations_checks_liveness_without_restarting_reader(monkeypatch):
    reports = FinancialReports(Settings(_env_file=None))
    monkeypatch.setattr(reports, "catalog", lambda: {"worker_startup": "ready"})
    assert reports.operations_catalog()["worker_status"] is None

    reports._client = SimpleNamespace(_process=SimpleNamespace(poll=lambda: None))
    assert reports.operations_catalog()["worker_status"] == "ready"

    reports._client._process.poll = lambda: 1
    assert reports.operations_catalog()["worker_status"] == "unavailable"
    assert reports.operations_catalog()["worker_startup"] == "ready"


def test_unknown_on_missing_or_malformed_evidence_does_not_write(tmp_path):
    main = tmp_path / "main.json"
    assert operations_status.financial_observation(tmp_path)["status"] == "unknown"
    assert not main.exists()
    main.write_text(json.dumps({
        "version": 1, "observed_at": datetime.now(UTC).isoformat(),
        "financial_status": ["ready"], "exact_index_sha256": "/private/file",
        "gemini_configured": "true", "gemini_model": "http://private.internal",
    }))
    snapshot = main.read_bytes()
    assert operations_status.financial_observation(tmp_path)["status"] == "unknown"
    assert operations_status.gemini_observation(tmp_path, datetime.now(UTC))["model"] is None
    assert main.read_bytes() == snapshot


def test_empty_ssi_snapshot_does_not_confirm_history_or_realtime(monkeypatch):
    now = datetime.now(UTC)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(DatasetSnapshotRecord(
            id="test-published", slug="market-full-v3", version=1,
            as_of=now - timedelta(hours=2), created_at=now - timedelta(hours=1),
            content_hash="a" * 64,
        ))
        db.add(MarketFullSnapshotRecord(
            snapshot_id="test-published", universe_id="test-universe", manifest={},
        ))
        db.commit()
        runtime = {
            "heartbeat_at": now - timedelta(minutes=10), "stream_state": "streaming",
            "worker_running": False, "last_trade_at": now - timedelta(minutes=10),
        }
        monkeypatch.setattr(admin_services, "read_market_status", lambda db, operational: runtime)
        observation = admin_services.ssi_observation(db, now)
        assert observation["history"]["status"] == "unknown"
        assert observation["history"]["snapshot_id"] == "test-published"
        assert observation["history"]["closed_session"] is None
        assert observation["realtime"]["status"] == "unknown"
        assert observation["realtime"]["observed_at"] == runtime["heartbeat_at"]
        snapshot = db.get(MarketFullSnapshotRecord, "test-published")
        snapshot.manifest = {"history_end": "2026-11-23"}
        db.commit()
        history = admin_services.ssi_observation(db, now, market=runtime)["history"]
        assert history["closed_session"] == "2026-11-23"
        snapshot.manifest = {"history_end": "2026-11-31"}
        db.commit()
        assert admin_services.ssi_observation(db, now)["history"]["closed_session"] is None
        runtime.update(heartbeat_at=now, worker_running=True, stream_state="connected_idle")
        assert admin_services.ssi_observation(db, now)["realtime"]["status"] == "idle"
        runtime.update(stream_state="streaming", last_trade_at=now)
        assert admin_services.ssi_observation(db, now)["realtime"]["status"] == "receiving"
        assert admin_services.ssi_observation(db, now)["history"]["status"] == "unknown"

        runtime.update(last_trade_at=now + timedelta(seconds=1))
        observation = admin_services.ssi_observation(db, now)["realtime"]
        assert observation["status"] == "unknown" and observation["last_trade_at"] is None
        runtime.update(heartbeat_at=now + timedelta(seconds=1), last_trade_at=now)
        observation = admin_services.ssi_observation(db, now)["realtime"]
        assert observation["status"] == "unknown" and observation["observed_at"] is None
    engine.dispose()
