from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.api.v1 import market
from app.contexts.market.domain.models import QuoteEvent
from app.main import app
from fastapi.testclient import TestClient


def test_backtest_is_unavailable_but_market_snapshot_routes_remain_public():
    client = TestClient(app, base_url="http://127.0.0.1")

    assert client.post("/api/v1/backtests", json={}).status_code == 404
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/v1/backtests" not in paths
    assert "get" in paths["/api/v1/market/snapshots"]
    assert "get" in paths["/api/v1/market/snapshots/{snapshot_id}/history/{ticker}"]


def test_market_quotes_freshness_uses_newest_returned_data_not_provider_clock(monkeypatch):
    newer_event = datetime(2026, 9, 9, 7, tzinfo=UTC)
    last_available = datetime(2026, 9, 9, 8, tzinfo=UTC)
    by_ticker = {
        "FPT": QuoteEvent("FPT", newer_event, Decimal(100), 5, newer_event),
        "SSI": QuoteEvent(
            "SSI", newer_event - timedelta(days=1), Decimal(50), 0,
            last_available, channel="historical-fallback",
        ),
    }
    monkeypatch.setenv("MARKET_DATA_MODE", "database")
    provider = SimpleNamespace(
        provider_name="ssi-database", as_of=last_available + timedelta(days=88),
        latest=by_ticker.__getitem__,
    )
    monkeypatch.setattr(market, "provider", provider)
    monkeypatch.setattr(market.service, "universe", lambda: {
        "items": [{"ticker": ticker} for ticker in by_ticker],
    })

    client = TestClient(app, base_url="http://127.0.0.1")
    response = client.get("/api/v1/market/quotes")
    assert response.status_code == 200
    payload = response.json()
    assert payload["channel"] == "realtime"
    assert datetime.fromisoformat(payload["freshness"]) == last_available
    assert [event["ticker"] for event in payload["events"]] == ["FPT", "SSI"]

    by_ticker.clear()
    empty = client.get("/api/v1/market/quotes")
    assert empty.status_code == 200
    assert empty.json()["events"] == []
    assert empty.json()["freshness"] is None
