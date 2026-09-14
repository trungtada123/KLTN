from app.main import app
from fastapi.testclient import TestClient


def test_health() -> None:
    response = TestClient(app).get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_fixture_query_is_provider_independent() -> None:
    response = TestClient(app).post(
        "/api/v1/query",
        json={"question": "Giá FPT hôm nay là bao nhiêu?", "channel": "web"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "success"
    assert body["dataset_snapshot_id"] == "fixture-core-v0"
    assert "no_provider_called" in body["warnings"]


def test_fixture_ready_reports_its_explicit_snapshot() -> None:
    response = TestClient(app).get("/api/v1/ready")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "mode": "fixture",
        "dataset_snapshot_id": "fixture-core-v0",
    }


def test_portfolio_overview_accepts_point_in_time_cutoff() -> None:
    response = TestClient(app).get(
        "/api/v1/portfolio/overview",
        params={"as_of": "2026-09-01T08:00:00Z"},
        headers={"X-User-ID": "user-a"},
    )
    assert response.status_code == 200
    assert response.json()["snapshot"]["as_of"] == "2026-09-01T08:00:00Z"
