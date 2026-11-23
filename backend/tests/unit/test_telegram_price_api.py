import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

from app.api.v1 import telegram
from app.db.models import InstrumentRecord, MarketLatestQuoteRecord
from app.db.session import get_db
from app.main import app
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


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
    app.dependency_overrides[get_db] = lambda: Mock(scalars=Mock(return_value=Mock(all=list)))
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
    app.dependency_overrides[get_db] = lambda: Mock(scalars=Mock(return_value=Mock(all=list)))
    try:
        response = TestClient(app, base_url="http://localhost").get(
            "/api/v1/integrations/telegram/price/FPT"
        )
        assert response.status_code == 200
        assert response.json()["status"] == "insufficient_evidence"
        assert response.json()["claims"] == []
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_full_market_close_is_labeled_and_future_prices_are_excluded(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'market.db'}")
    InstrumentRecord.__table__.create(engine)
    MarketLatestQuoteRecord.__table__.create(engine)
    event = datetime(2025, 11, 19, 17, tzinfo=UTC)
    with Session(engine) as db:
        for ticker, available_at in (("FPT", event), ("HPG", datetime.now(UTC) + timedelta(days=1))):
            instrument = InstrumentRecord(ticker=ticker, company_name=ticker, sector="Test", exchange="HOSE")
            db.add(instrument)
            db.flush()
            db.add(MarketLatestQuoteRecord(
                instrument_id=instrument.id, event_time=event, available_at=available_at,
                price=45000, volume=15670800, channel="historical_close",
            ))
        db.commit()

    def database():
        with Session(engine) as db:
            yield db

    capture = Mock(return_value=None)
    monkeypatch.setattr(telegram, "_persisted_ssi_quotes", capture)
    monkeypatch.setattr(telegram, "persist_result", Mock())
    monkeypatch.setattr(telegram, "get_settings", lambda: SimpleNamespace(ssi_live_enabled=True))
    app.dependency_overrides[get_db] = database
    try:
        with TestClient(app, base_url="http://localhost") as client:
            # Using a fixed published event date above makes the VN-date conversion observable.
            body = client.get("/api/v1/integrations/telegram/price/fpt").json()
            assert body["status"] == "success"
            assert body["answer"] == "FPT đóng cửa phiên 20/11/2025 ở 45.000 đồng/cổ phiếu."
            assert body["claims"][0]["metric"] == "close"
            assert body["claims"][0]["source"] == "ssi-fcdata"
            assert body["claims"][0]["trading_date"] == "2025-11-20"
            assert body["claims"][0]["channel"] == "historical_close"
            capture.assert_not_called()
            unavailable = client.get("/api/v1/integrations/telegram/price/hpg").json()
            assert unavailable["status"] == "insufficient_evidence"
            assert unavailable["claims"] == []
            capture.assert_called_once()
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()
