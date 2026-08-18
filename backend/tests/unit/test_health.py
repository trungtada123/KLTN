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
