from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.api.v1 import credentials, identity
from app.contexts.identity.application.credential_vault import (
    CredentialCipher,
    InMemoryCredentialVault,
    ProviderService,
    SqlAlchemyCredentialVault,
    SsiCredentials,
)
from app.core import session_identity
from app.core.config import Settings
from app.db.models import Base, ProviderAuthSessionRecord
from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


@pytest.fixture
def private_app(monkeypatch, tmp_path):
    settings = Settings(
        _env_file=None,
        app_env="test",
        portfolio_private_auth_enabled=True,
        identity_session_secret="private-session-test-secret-of-at-least-32-characters",
        identity_session_store=tmp_path / "browser-sessions.sqlite3",
        ssi_live_enabled=False,
        credential_encryption_key=Fernet.generate_key().decode("ascii"),
    )
    monkeypatch.setattr(session_identity, "get_settings", lambda: settings)
    monkeypatch.setattr(credentials, "get_settings", lambda: settings)
    monkeypatch.setattr(credentials, "_global_fcdata_credentials", lambda: None)
    vault = InMemoryCredentialVault(CredentialCipher(settings.credential_encryption_key))
    app = FastAPI()
    app.include_router(identity.router, prefix="/api/v1")
    app.include_router(credentials.router, prefix="/api/v1")
    app.dependency_overrides[credentials.request_vault] = lambda: vault

    @app.get("/api/v1/private-owner")
    def private_owner(user_id: str = Depends(session_identity.get_private_user)):
        return {"owner": user_id}

    return SimpleNamespace(app=app, settings=settings, vault=vault)


def test_private_owner_is_server_issued_cookie_and_cannot_be_claimed(private_app):
    client = TestClient(private_app.app)
    assert client.get("/api/v1/private-owner", headers={"X-User-ID": "victim"}).status_code == 401
    created = client.post("/api/v1/identity/session", json={"actor_id": "victim"})
    assert created.status_code == 200
    owner = created.json()["actor_id"]
    assert owner != "victim"
    assert "HttpOnly" in created.headers["set-cookie"]
    assert "SameSite=lax" in created.headers["set-cookie"]
    assert created.headers["cache-control"] == "no-store, private"
    assert client.post("/api/v1/identity/session").json()["actor_id"] == owner
    assert client.get("/api/v1/private-owner", headers={"X-User-ID": "victim"}).json() == {
        "owner": owner
    }


def test_browser_sessions_keep_credentials_and_otp_private(private_app):
    a = TestClient(private_app.app)
    b = TestClient(private_app.app)
    a_id = a.post("/api/v1/identity/session").json()["actor_id"]
    b_id = b.post("/api/v1/identity/session").json()["actor_id"]
    assert a_id != b_id
    path = "/api/v1/connections/ssi"
    stored = a.put(
        path + "/credentials/trading",
        json={"api_key": "private-test-key", "api_secret": "private-test-secret"},
    )
    assert stored.status_code == 200
    assert a.get(path + "/credentials/trading").json()["configured"] is True
    assert (
        b.get(path + "/credentials/trading", headers={"X-User-ID": a_id}).json()["configured"]
        is False
    )
    assert b.post(path + "/trading/sessions", headers={"X-User-ID": a_id}).status_code == 409
    started = a.post(path + "/trading/sessions")
    assert started.status_code == 200
    session_id = started.json()["session_id"]
    attempts = private_app.vault.session(session_id, a_id).otp_attempts
    forbidden = b.post(
        path + f"/trading/sessions/{session_id}/otp",
        json={"otp": "123456"},
        headers={"X-User-ID": a_id},
    )
    assert forbidden.status_code == 404
    assert private_app.vault.session(session_id, a_id).otp_attempts == attempts
    assert (
        a.post(path + f"/trading/sessions/{session_id}/otp", json={"otp": "123456"}).json()[
            "status"
        ]
        == "authenticated_fixture"
    )
    assert b.delete(path + "/credentials/trading", headers={"X-User-ID": a_id}).status_code == 204
    assert private_app.vault.get(a_id, ProviderService.TRADING) is not None
    assert private_app.vault.get(b_id, ProviderService.TRADING) is None


def test_private_requests_reject_cross_site_origins_and_fetch_metadata(private_app):
    client = TestClient(private_app.app)
    assert (
        client.post(
            "/api/v1/identity/session", headers={"Origin": "https://attacker.example"}
        ).status_code
        == 403
    )
    client.post("/api/v1/identity/session")
    path = "/api/v1/connections/ssi/credentials/trading"
    payload = {"api_key": "key", "api_secret": "secret"}
    assert client.put(path, json=payload, headers={"Origin": "null"}).status_code == 403
    assert (
        client.put(path, json=payload, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    )
    assert (
        client.put(path, json=payload, headers={"Origin": "http://localhost:5173"}).status_code
        == 200
    )


def test_expired_or_tampered_cookie_cannot_access_private_data(private_app, monkeypatch):
    client = TestClient(private_app.app)
    client.post("/api/v1/identity/session")
    valid_token = client.cookies.get(session_identity.SESSION_COOKIE)
    client.cookies.set(session_identity.SESSION_COOKIE, valid_token[:-1] + "x", path="/api/v1")
    assert client.get("/api/v1/connections/ssi/credentials/trading").status_code == 401
    client.cookies.clear()
    client.post("/api/v1/identity/session")
    now = session_identity.time.time()
    monkeypatch.setattr(session_identity.time, "time", lambda: now + 43201)
    assert client.get("/api/v1/identity/session").status_code == 401
    assert client.get("/api/v1/connections/ssi/credentials/trading").status_code == 401


def test_logout_forgets_browser_identity_and_next_session_has_new_owner(private_app):
    client = TestClient(private_app.app)
    first = client.post("/api/v1/identity/session").json()["actor_id"]
    token = client.cookies.get(session_identity.SESSION_COOKIE)
    response = client.delete("/api/v1/identity/session")
    assert response.status_code == 204
    assert client.get("/api/v1/identity/session").status_code == 401
    assert client.post("/api/v1/identity/session").json()["actor_id"] != first
    attacker = TestClient(private_app.app)
    attacker.cookies.set(session_identity.SESSION_COOKIE, token, path="/api/v1")
    assert attacker.get("/api/v1/identity/session").status_code == 401
    assert attacker.get("/api/v1/connections/ssi/credentials/trading").status_code == 401


def test_logout_revokes_trading_session_tokens(private_app):
    client = TestClient(private_app.app)
    actor = client.post("/api/v1/identity/session").json()["actor_id"]
    vault = private_app.vault
    vault.save(actor, ProviderService.TRADING, SsiCredentials("", "", "", "", "k", "s"))
    session = vault.start_trading_session(actor)
    vault.authenticate_session(session.id, actor, "access", "refresh")
    assert vault.access_token(session.id, actor) == "access"
    client.delete("/api/v1/identity/session")
    assert vault.access_token(session.id, actor) is None
    assert vault.refresh_token(session.id, actor) is None
    assert vault.session(session.id, actor).status == "revoked"
    with pytest.raises(LookupError):
        vault.authenticate_session(session.id, actor, "late-access", "late-refresh")


def test_multiuser_mode_never_seeds_system_trading_credentials(private_app, monkeypatch):
    def unexpected_profile_read():
        raise AssertionError("Shared Trading credentials must not be read")

    monkeypatch.setattr(credentials, "_system_trading_credentials", unexpected_profile_read)
    client = TestClient(private_app.app)
    client.post("/api/v1/identity/session")
    response = client.get("/api/v1/connections/ssi/credentials/trading")
    assert response.status_code == 200
    assert response.json()["configured"] is False
    assert client.post("/api/v1/connections/ssi/trading/sessions").status_code == 409


def test_public_readiness_does_not_disclose_private_connection(private_app):
    owner = TestClient(private_app.app)
    owner.post("/api/v1/identity/session")
    owner.put(
        "/api/v1/connections/ssi/credentials/trading",
        json={"api_key": "key", "api_secret": "secret"},
    )
    response = TestClient(private_app.app).get("/api/v1/connections/ssi/live-status")
    assert response.status_code == 200
    assert response.json()["trading_configured"] is False
    assert response.json()["private_session_required"] is True


def test_refresh_rejects_other_owners_session_without_calling_ssi(private_app, monkeypatch):
    private_app.settings.ssi_live_enabled = True
    a = TestClient(private_app.app)
    b = TestClient(private_app.app)
    a_id = a.post("/api/v1/identity/session").json()["actor_id"]
    b.post("/api/v1/identity/session")
    private_app.vault.save(a_id, ProviderService.TRADING, SsiCredentials("", "", "", "", "k", "s"))
    session = private_app.vault.start_trading_session(a_id)
    private_app.vault.authenticate_session(
        session.id,
        a_id,
        "private-access",
        "private-refresh",
        expires_at=datetime.now(UTC) + timedelta(minutes=1),
    )

    async def unexpected_refresh(*args, **kwargs):
        raise AssertionError("An unauthorized request must not call SSI")

    monkeypatch.setattr(credentials.SsiAuthClient, "refresh_token", unexpected_refresh)
    response = b.post(
        f"/api/v1/connections/ssi/trading/sessions/{session.id}/refresh",
        headers={"X-User-ID": a_id},
    )
    assert response.status_code == 401


def test_production_requires_persistent_signing_secret_and_secure_cookie(private_app):
    private_app.settings.app_env = "production"
    private_app.settings.identity_session_secret = SecretStr("")
    client = TestClient(private_app.app, base_url="https://localhost")
    assert client.post("/api/v1/identity/session").status_code == 503
    private_app.settings.identity_session_secret = SecretStr("s" * 32)
    created = client.post("/api/v1/identity/session")
    assert created.status_code == 200
    assert "Secure" in created.headers["set-cookie"]
    assert client.get("/api/v1/identity/session").status_code == 200


def test_sql_vault_revocation_clears_tokens_and_prevents_late_authentication():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    cipher = CredentialCipher(Fernet.generate_key().decode("ascii"))
    try:
        with Session(engine) as db:
            vault = SqlAlchemyCredentialVault(db, cipher)
            vault.save("owner", ProviderService.TRADING, SsiCredentials("", "", "", "", "k", "s"))
            pending = vault.start_trading_session("owner")
            active = vault.start_trading_session("owner")
            vault.authenticate_session(active.id, "owner", "access", "refresh")
            assert vault.revoke("owner", ProviderService.TRADING)
            assert vault.access_token(active.id, "owner") is None
            assert vault.refresh_token(active.id, "owner") is None
            with pytest.raises(LookupError):
                vault.verify_otp(pending.id, "owner", "123456")
            with pytest.raises(LookupError):
                vault.authenticate_session(active.id, "owner", "late-access", "late-refresh")
    finally:
        engine.dispose()


@pytest.mark.parametrize("operation", ["authenticate", "otp", "challenge", "refresh", "read"])
def test_sql_revocation_wins_over_a_retained_stale_session(tmp_path, operation):
    engine = create_engine(f"sqlite:///{tmp_path / 'concurrent-vault.sqlite3'}")
    Base.metadata.create_all(engine)
    cipher = CredentialCipher(Fernet.generate_key().decode("ascii"))
    try:
        with Session(engine, expire_on_commit=False) as a, Session(engine) as b:
            vault_a = SqlAlchemyCredentialVault(a, cipher)
            vault_b = SqlAlchemyCredentialVault(b, cipher)
            vault_a.save("owner", ProviderService.TRADING, SsiCredentials("", "", "", "", "k", "s"))
            session = vault_a.start_trading_session("owner")
            if operation in {"refresh", "read"}:
                vault_a.authenticate_session(session.id, "owner", "before-access", "before-refresh")
            retained = a.get(ProviderAuthSessionRecord, session.id)
            initial_status = retained.status
            assert vault_b.revoke("owner", ProviderService.TRADING)
            assert retained.status == initial_status
            if operation == "read":
                assert vault_a.access_token(session.id, "owner") is None
                assert vault_a.refresh_token(session.id, "owner") is None
            else:
                with pytest.raises(LookupError):
                    if operation == "otp":
                        vault_a.verify_otp(session.id, "owner", "123456")
                    elif operation == "challenge":
                        vault_a.set_otp_transaction(session.id, "owner", "late-challenge")
                    else:
                        vault_a.authenticate_session(
                            session.id,
                            "owner",
                            "late-access",
                            "late-refresh",
                            allow_expired=operation == "refresh",
                        )
            with Session(engine) as fresh:
                stored = fresh.get(ProviderAuthSessionRecord, session.id)
                assert stored.status == "revoked"
                assert stored.access_token_ciphertext is None
                assert stored.refresh_token_ciphertext is None
    finally:
        engine.dispose()


@pytest.mark.parametrize("new_key", ["old-key", "new-key"])
def test_sql_credential_rotation_invalidates_old_tokens_with_stale_orm(tmp_path, new_key):
    engine = create_engine(f"sqlite:///{tmp_path / 'credential-rotation.sqlite3'}")
    Base.metadata.create_all(engine)
    cipher = CredentialCipher(Fernet.generate_key().decode("ascii"))
    try:
        with Session(engine, expire_on_commit=False) as a, Session(engine) as b:
            vault_a = SqlAlchemyCredentialVault(a, cipher)
            vault_b = SqlAlchemyCredentialVault(b, cipher)
            old = SsiCredentials("", "", "", "", "old-key", "old-secret")
            new = SsiCredentials("", "", "", "", new_key, "new-secret")
            vault_a.save("owner", ProviderService.TRADING, old)
            active = vault_a.start_trading_session("owner")
            pending = vault_a.start_trading_session("owner")
            vault_a.authenticate_session(active.id, "owner", "old-access", "old-refresh")
            retained = a.get(ProviderAuthSessionRecord, active.id)
            vault_b.save("owner", ProviderService.TRADING, new)
            assert retained.status == "authenticated"
            assert vault_a.access_token(active.id, "owner") is None
            assert vault_a.refresh_token(active.id, "owner") is None
            assert vault_a.get("owner", ProviderService.TRADING)[1] == new
            with pytest.raises(LookupError):
                vault_a.authenticate_session(pending.id, "owner", "late-access")
            with pytest.raises(LookupError):
                vault_a.verify_otp(pending.id, "owner", "123456")
    finally:
        engine.dispose()


def test_memory_credential_rotation_invalidates_old_sessions():
    vault = InMemoryCredentialVault(CredentialCipher(Fernet.generate_key().decode("ascii")))
    vault.save("owner", ProviderService.TRADING, SsiCredentials("", "", "", "", "k", "old"))
    session = vault.start_trading_session("owner")
    vault.authenticate_session(session.id, "owner", "access", "refresh")
    vault.save("owner", ProviderService.TRADING, SsiCredentials("", "", "", "", "k", "new"))
    assert vault.access_token(session.id, "owner") is None
    assert vault.refresh_token(session.id, "owner") is None
    with pytest.raises(LookupError):
        vault.authenticate_session(session.id, "owner", "late-access")


def test_sql_otp_attempts_use_database_state_with_a_stale_loaded_record(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'otp-counter.sqlite3'}")
    Base.metadata.create_all(engine)
    cipher = CredentialCipher(Fernet.generate_key().decode("ascii"))
    try:
        with Session(engine, expire_on_commit=False) as a, Session(engine) as b:
            vault_a = SqlAlchemyCredentialVault(a, cipher)
            vault_b = SqlAlchemyCredentialVault(b, cipher)
            vault_a.save("owner", ProviderService.TRADING, SsiCredentials("", "", "", "", "k", "s"))
            session = vault_a.start_trading_session("owner")
            retained = a.get(ProviderAuthSessionRecord, session.id)
            with pytest.raises(ValueError, match="invalid OTP"):
                vault_b.verify_otp(session.id, "owner", "bad")
            assert retained.otp_attempts == 0
            with pytest.raises(ValueError, match="invalid OTP"):
                vault_a.verify_otp(session.id, "owner", "bad")
            assert vault_a.session(session.id, "owner").otp_attempts == 2
            for _ in range(3):
                with pytest.raises(ValueError, match="invalid OTP"):
                    vault_a.verify_otp(session.id, "owner", "bad")
            with pytest.raises(ValueError, match="too many OTP"):
                vault_b.verify_otp(session.id, "owner", "123456")
            assert vault_b.session(session.id, "owner").otp_attempts == 5
            assert vault_b.session(session.id, "owner").status == "locked"
    finally:
        engine.dispose()
