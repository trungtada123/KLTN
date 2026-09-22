from pathlib import Path
import re

from fastapi.testclient import TestClient

from app.main import app


def test_cors_allows_configured_public_origin_without_wildcard() -> None:
    response = TestClient(app).options(
        "/api/v1/health",
        headers={
            "Origin": "https://app.trungai.io.vn",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://app.trungai.io.vn"
    assert response.headers["access-control-allow-origin"] != "*"


def test_unknown_host_is_rejected() -> None:
    response = TestClient(app).get("/api/v1/health", headers={"Host": "evil.example"})

    assert response.status_code == 400


def test_frontend_contains_no_provider_secret_environment_variables() -> None:
    frontend_root = Path(__file__).parents[2] / "frontend" / "src"
    source = "\n".join(path.read_text(encoding="utf-8") for path in frontend_root.rglob("*.ts*"))
    secret_env = re.compile(
        r"import\.meta\.env\.VITE_(?:GEMINI|SSI|FCData|API_SECRET|API_KEY|PRIVATE_KEY|CONSUMER_SECRET)",
        re.IGNORECASE,
    )

    assert secret_env.search(source) is None
