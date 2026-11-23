from fastapi.testclient import TestClient

from app.main import app


def test_backtest_is_unavailable_but_market_snapshot_routes_remain_public():
    client = TestClient(app, base_url="http://127.0.0.1")

    assert client.post("/api/v1/backtests", json={}).status_code == 404
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/v1/backtests" not in paths
    assert "get" in paths["/api/v1/market/snapshots"]
    assert "get" in paths["/api/v1/market/snapshots/{snapshot_id}/history/{ticker}"]
