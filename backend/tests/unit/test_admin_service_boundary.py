"""Public and operator entrypoints cannot substitute for each other."""

import pytest
from app.admin_main import app as admin_app
from app.main import app as public_app
from fastapi.testclient import TestClient


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/admin/access",
        "/api/v1/admin/session",
        "/api/v1/admin/market/status",
        "/api/v1/admin/audit",
        "/api/v1/admin/financial/catalog",
        "/api/v1/admin/financial/documents/example/pdf",
        "/api/v1/admin/news/sources",
        "/api/v1/admin/services/status",
        "/api/v1/market/etl-runs",
    ],
)
def test_public_service_has_no_admin_routes(path):
    assert TestClient(public_app, base_url="http://localhost").get(path).status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/conversations",
        "/api/v1/portfolio",
        "/api/v1/connections/ssi/live-status",
        "/api/v1/market/full/status",
        "/api/v1/query",
    ],
)
def test_admin_service_has_no_user_routes(path):
    assert TestClient(admin_app, base_url="http://localhost").get(path).status_code == 404


def test_admin_service_rejects_public_browser_origin_even_on_reads(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("ADMIN_ORIGINS", "http://localhost:5174")
    get_settings.cache_clear()
    try:
        response = TestClient(admin_app, base_url="http://localhost").get(
            "/api/v1/admin/access", headers={"Origin": "http://localhost:5173"}
        )
        assert response.status_code == 403 and response.headers["Cache-Control"] == "no-store"
    finally:
        get_settings.cache_clear()


def test_openapi_surfaces_are_disjoint():
    public_paths = set(public_app.openapi()["paths"])
    admin_paths = set(admin_app.openapi()["paths"])
    assert not any(path.startswith("/api/v1/admin") for path in public_paths)
    assert all(path.startswith("/api/v1/admin") for path in admin_paths)
