from app.main import app
from fastapi.testclient import TestClient


def test_backtest_api_returns_reproducible_market_only_result() -> None:
    client = TestClient(app)
    payload = {
        "strategy_id": "BKT-0",
        "tickers": ["FPT", "VCB"],
        "start": "2026-08-03T08:00:00Z",
        "end": "2026-09-09T08:00:00Z",
        "initial_cash": 100000000,
        "fee_bps": 0,
        "sell_tax_bps": 0,
        "slippage_bps": 0,
    }
    first = client.post("/api/v1/backtests", json=payload)
    second = client.post("/api/v1/backtests", json=payload)
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["strategy_id"] == "BKT-0"
    assert first.json()["equity_curve"]


def test_backtest_api_rejects_unknown_ticker() -> None:
    response = TestClient(app).post(
        "/api/v1/backtests", json={"tickers": ["NOPE"], "initial_cash": 100000}
    )
    assert response.status_code == 422
