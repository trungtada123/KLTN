"""Operator authorization is server-side and cannot be forged by demo identities."""

from datetime import UTC, datetime, timedelta

import pytest
from app.admin_main import app
from app.core.admin_security import COOKIE, digest, hash_password, verify_password
from app.core.config import get_settings
from app.db.models import AdminAuditRecord, AdminLoginGateRecord, AdminSessionRecord, Base
from app.db.session import get_db
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

PASSWORD = "Only-for-isolated-tests-Strong-2026!"
ORIGIN = {"Origin": "http://localhost:5174"}


@pytest.fixture
def admin_env(monkeypatch):
    monkeypatch.setenv("ADMIN_ENABLED", "true")
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password(PASSWORD))
    monkeypatch.setenv("ADMIN_COOKIE_SECURE", "false")
    monkeypatch.setenv("ADMIN_USERNAME", "operator")
    monkeypatch.setenv("ADMIN_ORIGINS", "http://localhost:5174")
    get_settings.cache_clear()
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(AdminLoginGateRecord(id="global", window_started_at=datetime.now(UTC), attempts=0))
        db.commit()

    def database():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = database
    yield TestClient(app, base_url="http://localhost"), engine
    app.dependency_overrides.pop(get_db, None)
    get_settings.cache_clear()
    engine.dispose()


def sign_in(client):
    response = client.post(
        "/api/v1/admin/login", headers=ORIGIN, json={"username": "operator", "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response


def test_password_hash_is_salted_and_not_plaintext():
    first, second = hash_password(PASSWORD), hash_password(PASSWORD)
    assert first != second and PASSWORD not in first
    assert verify_password(PASSWORD, first)
    assert not verify_password("wrong", first)
    assert not verify_password(PASSWORD, "invalid")


@pytest.mark.parametrize(
    "path",
    [
        "/admin/session",
        "/admin/market/status",
        "/admin/market/etl-runs",
        "/admin/market/checkpoints",
        "/admin/market/snapshots",
        "/admin/market/snapshots/unknown/history/AAA",
        "/admin/audit",
    ],
)
def test_demo_headers_cannot_grant_operator_access(admin_env, path):
    client, _ = admin_env
    response = client.get(
        "/api/v1" + path,
        headers={"X-User-ID": "admin", "X-Role": "admin", "Authorization": "Bearer admin"},
    )
    assert response.status_code == 401


def test_cookie_is_scoped_and_secret_never_enters_body_or_audit(admin_env):
    client, engine = admin_env
    response = sign_in(client)
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/api/v1/admin" in cookie
    token = client.cookies.get(COOKIE)
    assert token not in response.text and PASSWORD not in response.text
    assert response.headers["cache-control"] == "no-store"
    with Session(engine) as db:
        assert db.get(AdminSessionRecord, digest(token)) is not None
        assert db.get(AdminSessionRecord, token) is None
        audit = db.scalars(select(AdminAuditRecord)).all()
        assert [(a.action, a.outcome) for a in audit] == [("login", "success")]
        assert PASSWORD not in str([a.__dict__ for a in audit])
        assert token not in str([a.__dict__ for a in audit])


@pytest.mark.parametrize("path", ["/admin/logout", "/admin/market/retry"])
def test_anonymous_mutations_are_denied(admin_env, path):
    client, _ = admin_env
    response = client.post(
        "/api/v1" + path,
        headers={**ORIGIN, "X-User-ID": "admin", "X-Admin-CSRF": "forged"},
        json={"tickers": ["AAA"]},
    )
    assert response.status_code == 401


def test_csrf_origin_and_session_bound_tokens(admin_env):
    client, _ = admin_env
    first_csrf = sign_in(client).json()["csrf_token"]
    second_csrf = sign_in(client).json()["csrf_token"]
    assert first_csrf != second_csrf
    for headers in [
        ORIGIN,
        {**ORIGIN, "X-Admin-CSRF": first_csrf},
        {"Origin": "https://evil.example", "X-Admin-CSRF": second_csrf},
    ]:
        assert client.post("/api/v1/admin/logout", headers=headers).status_code == 403
    assert client.get("/api/v1/admin/session").status_code == 200
    assert (
        client.post(
            "/api/v1/admin/logout", headers={**ORIGIN, "X-Admin-CSRF": second_csrf}
        ).status_code
        == 204
    )
    assert client.get("/api/v1/admin/session").status_code == 401


def test_secure_cookie_is_enabled_for_https_configuration(admin_env, monkeypatch):
    client, _ = admin_env
    monkeypatch.setenv("ADMIN_COOKIE_SECURE", "true")
    get_settings.cache_clear()
    response = sign_in(client)
    assert "; Secure" in response.headers["set-cookie"]


@pytest.mark.parametrize("kind", ["absolute", "idle", "password_change"])
def test_expiry_and_rotation_invalidate_sessions(admin_env, monkeypatch, kind):
    client, engine = admin_env
    sign_in(client)
    if kind == "password_change":
        monkeypatch.setenv("ADMIN_PASSWORD_HASH", hash_password("Another-strong-password-2026!"))
        get_settings.cache_clear()
    else:
        with Session(engine) as db:
            row = db.get(AdminSessionRecord, digest(client.cookies.get(COOKIE)))
            if kind == "absolute":
                row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            else:
                row.last_seen_at = datetime.now(UTC) - timedelta(minutes=31)
            db.commit()
    assert client.get("/api/v1/admin/market/status").status_code == 401


def test_disabled_admin_denies_even_valid_existing_session(admin_env, monkeypatch):
    client, _ = admin_env
    sign_in(client)
    monkeypatch.setenv("ADMIN_ENABLED", "false")
    get_settings.cache_clear()
    assert client.get("/api/v1/admin/market/status").status_code == 503


def test_bad_login_and_validation_do_not_echo_secrets(admin_env):
    client, _ = admin_env
    assert (
        client.post(
            "/api/v1/admin/login",
            headers={"Origin": "https://evil.example"},
            json={"username": "operator", "password": PASSWORD},
        ).status_code
        == 403
    )
    response = client.post(
        "/api/v1/admin/login", headers=ORIGIN, json={"username": "người-lạ", "password": PASSWORD}
    )
    assert response.status_code == 401 and PASSWORD not in response.text
    response = client.post(
        "/api/v1/admin/login", headers=ORIGIN, json={"username": {}, "password": PASSWORD}
    )
    assert response.status_code == 422 and PASSWORD not in response.text


def test_login_limit_is_durable_not_header_or_process_state(admin_env):
    client, engine = admin_env
    with Session(engine) as db:
        db.get(AdminLoginGateRecord, "global").attempts = 20
        db.commit()
    response = client.post(
        "/api/v1/admin/login",
        headers={**ORIGIN, "X-Forwarded-For": "1.2.3.4"},
        json={"username": "operator", "password": PASSWORD},
    )
    assert response.status_code == 429 and response.headers["retry-after"] == "900"


def test_large_login_body_is_rejected_without_echo_or_audit(admin_env):
    client, engine = admin_env
    response = client.post(
        "/api/v1/admin/login",
        headers=ORIGIN,
        json={"username": "operator", "password": "private" * 2000},
    )
    assert response.status_code == 413 and "private" not in response.text
    with Session(engine) as db:
        assert not db.scalars(select(AdminAuditRecord)).all()


def seed_stock_checkpoints(engine):
    from app.contexts.market.infrastructure import full_market_store as store
    from app.db.models import MarketRuntimeRecord, MarketSymbolSyncRecord

    master = {
        ticker: {
            "exchange": "HOSE",
            "source_board": "HOSE",
            "name": ticker,
            "sector": "test",
            "asset_type": "Stock",
        }
        for ticker in ["AAA", "BBB"]
    }
    _, mapping = store.save_discovery(engine, master, datetime.now(UTC))
    with Session(engine) as db:
        for ticker, instrument in mapping.items():
            row = db.get(MarketSymbolSyncRecord, instrument)
            row.status = "retry" if ticker == "AAA" else "no_data"
            row.rows = 0
            row.next_retry_at = datetime.now(UTC) + timedelta(hours=1)
            row.quality = {
                "status": "accepted_with_rejections",
                "reason": "invalid_ohlcv",
                "rejected_count": 1,
                "quarantined_rows": [{"password": "PRIVATE-USER-CANARY"}],
                "consumer_secret": "PRIVATE-USER-CANARY",
            }
        db.add(
            MarketRuntimeRecord(
                id="full-market",
                heartbeat_at=datetime.now(UTC),
                data={
                    "phase": "ready",
                    "ready_count": 1,
                    "pid": 123,
                    "source_url": "PRIVATE-USER-CANARY",
                    "consumer_secret": "PRIVATE-USER-CANARY",
                },
            )
        )
        db.commit()
    return mapping


def test_safe_projection_and_retry_are_stock_scoped_and_audited(admin_env):
    from app.db.models import MarketSymbolSyncRecord

    client, engine = admin_env
    mapping = seed_stock_checkpoints(engine)
    csrf = sign_in(client).json()["csrf_token"]
    for path in [
        "/api/v1/admin/market/status",
        "/api/v1/admin/market/checkpoints",
    ]:
        response = client.get(path)
        assert response.status_code == 200 and "PRIVATE-USER-CANARY" not in response.text
    before = client.get("/api/v1/admin/market/checkpoints").json()
    assert before["total"] == 1 and before["items"][0]["ticker"] == "AAA"
    assert (
        client.post(
            "/api/v1/admin/market/retry", headers=ORIGIN, json={"tickers": ["AAA"]}
        ).status_code
        == 403
    )
    response = client.post(
        "/api/v1/admin/market/retry",
        headers={**ORIGIN, "X-Admin-CSRF": csrf},
        json={"tickers": ["AAA", "BBB", "VN30F2612", "AAA"]},
    )
    assert response.status_code == 200
    assert response.json()["queued"] == ["AAA"] and response.json()["skipped"] == [
        "BBB",
        "VN30F2612",
    ]
    with Session(engine) as db:
        aaa, bbb = (db.get(MarketSymbolSyncRecord, mapping[t]) for t in ["AAA", "BBB"])
        assert aaa.status == "retry" and aaa.rows == 0 and aaa.revision_id is None
        assert aaa.next_retry_at.replace(tzinfo=UTC) <= datetime.now(UTC)
        assert bbb.status == "no_data" and bbb.next_retry_at.replace(tzinfo=UTC) > datetime.now(UTC)
        event = db.scalars(
            select(AdminAuditRecord).where(AdminAuditRecord.action == "retry_failed_symbols")
        ).one()
        assert event.targets == ["AAA"] and event.actor == "operator"


def test_retry_and_audit_rollback_together(admin_env, monkeypatch):
    from app.api.v1 import admin
    from app.db.models import MarketSymbolSyncRecord

    client, engine = admin_env
    mapping = seed_stock_checkpoints(engine)
    csrf = sign_in(client).json()["csrf_token"]

    def fail(*args, **kwargs):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(admin, "audit", fail)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        client.post(
            "/api/v1/admin/market/retry",
            headers={**ORIGIN, "X-Admin-CSRF": csrf},
            json={"tickers": ["AAA"]},
        )
    with Session(engine) as db:
        assert db.get(MarketSymbolSyncRecord, mapping["AAA"]).next_retry_at.replace(
            tzinfo=UTC
        ) > datetime.now(UTC)


@pytest.mark.parametrize("table", ["admin_sessions", "admin_audit", "admin_login_gate"])
def test_public_chat_sql_cannot_read_admin_tables(table):
    from app.contexts.query.infrastructure.gemini_text_to_sql import execute_readonly_sql

    with pytest.raises(ValueError):
        execute_readonly_sql(None, f"SELECT * FROM {table}")


def test_bootstrap_preserves_other_environment_inputs(tmp_path):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "admin_manage", Path(__file__).resolve().parents[3] / "scripts/admin/manage.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    file = tmp_path / ".env"
    file.write_text(
        'SSI_FCDATA_API_SECRET="fake-private-value"\nDATABASE_URL="fake-local-db"\nADMIN_ENABLED=false\nADMIN_ENABLED=false\n',
        encoding="utf-8",
    )
    module.update_env(file, {"ADMIN_ENABLED": "true", "ADMIN_USERNAME": "operator"})
    result = file.read_text(encoding="utf-8")
    assert 'SSI_FCDATA_API_SECRET="fake-private-value"' in result
    assert 'DATABASE_URL="fake-local-db"' in result
    assert result.count("ADMIN_ENABLED=") == 1
    assert 'ADMIN_ENABLED="true"' in result
    assert not list(tmp_path.glob(".admin-config-*"))
