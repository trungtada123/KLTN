import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

from app.api.v1 import telegram
from app.db.session import get_db
from app.main import app
from fastapi.testclient import TestClient


def test_price_only_reads_captured_ssi_and_persists_trace(monkeypatch):
    now = datetime(2026, 10, 5, 2, tzinfo=UTC)
    captured = Mock(
        return_value={
            "items": [
                {
                    "ticker": "FPT",
                    "price": 80500,
                    "event_at": now,
                    "available_at": now,
                    "channel": "signalr_x_trade",
                }
            ]
        }
    )
    persist = Mock()
    monkeypatch.setattr(telegram, "_persisted_ssi_quotes", captured)
    monkeypatch.setattr(telegram, "persist_result", persist)
    monkeypatch.setattr(telegram, "get_settings", lambda: SimpleNamespace(ssi_live_enabled=True))
    app.dependency_overrides[get_db] = lambda: Mock()
    try:
        client = TestClient(app, base_url="http://localhost")
        response = client.get(
            "/api/v1/integrations/telegram/price/FPT", headers={"X-User-ID": "telegram:42"}
        )
        assert response.status_code == 200
        body = response.json()
        assert body["claims"][0]["value"] == 80500
        assert body["claims"][0]["source"] == "ssi-fcdata"
        assert body["claims"][0]["event_at"].startswith("2026-10-05")
        assert "quote_may_be_stale" in body["warnings"]
        assert persist.call_args.kwargs["user_id"] == "telegram:42"
        persisted_result = persist.call_args.kwargs["result"]
        assert isinstance(persisted_result["claims"][0]["event_at"], str)
        json.dumps(persisted_result)  # Match the real PostgreSQL JSON serialization boundary.
        assert client.get(f"/api/v1/traces/{body['trace_id']}").status_code == 200
        assert client.get("/api/v1/integrations/telegram/price/NOT-A-TICKER").status_code == 422
        assert captured.call_count == 1
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_missing_ssi_quote_abstains_without_fixture(monkeypatch):
    monkeypatch.setattr(telegram, "_persisted_ssi_quotes", lambda: None)
    monkeypatch.setattr(telegram, "persist_result", Mock())
    monkeypatch.setattr(telegram, "get_settings", lambda: SimpleNamespace(ssi_live_enabled=True))
    app.dependency_overrides[get_db] = lambda: Mock()
    try:
        response = TestClient(app, base_url="http://localhost").get(
            "/api/v1/integrations/telegram/price/FPT"
        )
        assert response.status_code == 200
        assert response.json()["status"] == "insufficient_evidence"
        assert response.json()["claims"] == []
    finally:
        app.dependency_overrides.pop(get_db, None)
