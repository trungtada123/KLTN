from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.api.v1 import auth, portfolio
from app.core import account_identity, session_identity
from app.core.config import Settings
from app.db.models import AccountLoginRecord, AccountSessionRecord, Base, UserRecord
from app.db.session import get_db
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

PASSWORD = "correct horse battery 2026"


@pytest.fixture
def accounts(monkeypatch, tmp_path):
    url = "sqlite:///" + (tmp_path / "accounts.sqlite3").as_posix()
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=url,
        account_auth_enabled=True,
        frontend_origin="http://localhost:5173",
    )
    engine = create_engine(url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    for module in (auth, account_identity, session_identity):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(account_identity, "_session_factory", lambda _: factory)

    def database():
        with factory() as db:
            yield db

    app = FastAPI()
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(portfolio.router, prefix="/api/v1")
    app.dependency_overrides[get_db] = database
    yield SimpleNamespace(app=app, settings=settings, db=factory, client=TestClient(app))
    engine.dispose()


def register(accounts, username="lan_nguyen", password=PASSWORD):
    return accounts.client.post(
        "/api/v1/auth/register",
        json={
            "username": username,
            "password": password,
            "password_confirmation": password,
        },
    )


def login(client, username="lan_nguyen", password=PASSWORD):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


def test_portfolio_ai_consent_persists_per_account_and_can_be_revoked(accounts):
    client = accounts.client
    path = "/api/v1/portfolio/chat/consent"
    assert client.get(path).status_code == 401
    created = register(accounts)
    owner = created.json()["user"]["id"]
    assert client.get(path).json() == {"allowed": False}
    assert client.put(path, json={"allowed": True}).status_code == 409
    headers = {"X-AstroFi-Expected-Account": owner}
    assert client.put(path, json={"allowed": True}, headers=headers).json() == {"allowed": True}
    second = TestClient(accounts.app)
    assert login(second).status_code == 200
    assert second.get(path).json() == {"allowed": True}
    assert second.put(path, json={"allowed": False}, headers=headers).json() == {"allowed": False}
    assert client.get(path).json() == {"allowed": False}


def test_register_auto_login_logout_and_second_browser_without_email_service(accounts):
    client = accounts.client
    assert client.get("/api/v1/auth/session").json() == {"enabled": True, "user": None}
    created = register(accounts, " LAN_NGUYEN ")
    assert created.status_code == 201 and created.json()["username"] == "lan_nguyen"
    cookie = created.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Path=/api/v1" in cookie
    owner = created.json()["user"]
    assert owner["username"] == "lan_nguyen" and "email" not in owner
    assert client.get("/api/v1/auth/session").json()["user"] == owner
    second = TestClient(accounts.app)
    assert login(second, "Lan_Nguyen").json()["user"] == owner
    old = client.cookies.get(account_identity.ACCOUNT_COOKIE)
    assert client.post("/api/v1/auth/logout").status_code == 204
    assert client.get("/api/v1/auth/session").json()["user"] is None
    assert second.get("/api/v1/auth/session").json()["user"] == owner
    client.cookies.set(account_identity.ACCOUNT_COOKIE, old, path="/api/v1")
    assert client.get("/api/v1/auth/session").json()["user"] is None
    with accounts.db() as db:
        credential = db.scalar(select(AccountLoginRecord))
        assert credential.password_hash.startswith("$argon2id$")
        assert PASSWORD not in credential.password_hash
        assert db.scalar(select(UserRecord.email)) is None
        assert db.scalar(select(AccountSessionRecord.token_hash)) != old


def test_password_change_requires_current_password_revokes_all_sessions(accounts):
    assert register(accounts).status_code == 201
    a, b = accounts.client, TestClient(accounts.app)
    assert login(a).status_code == login(b).status_code == 200
    new = "new strong password 2026"
    payload = {"current_password": "incorrect", "password": new, "password_confirmation": new}
    assert a.post("/api/v1/auth/change-password", json=payload).status_code == 400
    assert b.get("/api/v1/auth/session").json()["user"] is not None
    payload["current_password"] = PASSWORD
    assert a.post("/api/v1/auth/change-password", json=payload).status_code == 200
    assert a.get("/api/v1/auth/session").json()["user"] is None
    assert b.get("/api/v1/auth/session").json()["user"] is None
    assert login(a).status_code == 401
    assert login(a, password=new).status_code == 200
    with accounts.db() as db:
        assert len(list(db.scalars(select(UserRecord)))) == 1


def test_password_change_cannot_be_claimed_by_guest_or_spoofed_header(accounts):
    assert register(accounts).status_code == 201
    assert accounts.client.post("/api/v1/auth/logout").status_code == 204
    payload = {
        "current_password": PASSWORD,
        "password": PASSWORD,
        "password_confirmation": PASSWORD,
    }
    assert (
        accounts.client.post(
            "/api/v1/auth/change-password", json=payload, headers={"X-User-ID": "lan_nguyen"}
        ).status_code
        == 401
    )


def test_expired_session_and_disabled_user(accounts):
    assert register(accounts).status_code == 201
    assert login(accounts.client).status_code == 200
    with accounts.db() as db:
        db.scalar(select(AccountSessionRecord)).expires_at = datetime.now(UTC) - timedelta(
            seconds=1
        )
        db.commit()
    assert accounts.client.get("/api/v1/auth/session").json()["user"] is None
    assert login(accounts.client).status_code == 200
    with accounts.db() as db:
        db.scalar(select(UserRecord)).status = "disabled"
        db.commit()
    assert accounts.client.get("/api/v1/auth/session").json()["user"] is None
    assert login(accounts.client).status_code == 401


def test_duplicate_username_is_canonical_unique_without_orphan_users(accounts):
    assert register(accounts).status_code == 201
    assert register(accounts, "LAN_NGUYEN").status_code == 409
    with accounts.db() as db:
        assert len(list(db.scalars(select(UserRecord)))) == 1
        assert len(list(db.scalars(select(AccountLoginRecord)))) == 1
    assert (
        login(accounts.client, password="wrong").json() == login(accounts.client, "unknown").json()
    )


@pytest.mark.parametrize("username", ["ab", "x" * 41, "my name", "tên", "a@example.com", "a/b"])
def test_invalid_usernames_rejected_without_creating_user(accounts, username):
    assert register(accounts, username).status_code == 422
    with accounts.db() as db:
        assert db.scalar(select(UserRecord)) is None


def test_username_boundaries_and_password_spaces_are_preserved(accounts):
    assert register(accounts, "a.-", "   twelve spaces matter   ").status_code == 201
    assert login(accounts.client, "a.-", "twelve spaces matter").status_code == 401
    assert login(accounts.client, "a.-", "   twelve spaces matter   ").status_code == 200
    assert register(accounts, "z" * 40).status_code == 201
    assert login(accounts.client, "z" * 40).status_code == 200


@pytest.mark.parametrize(
    "path,payload",
    [
        (
            "register",
            {
                "username": "lan_nguyen",
                "password": "SECRET-SHOULD-NOT-LEAK",
                "password_confirmation": "different-password",
            },
        ),
        (
            "register",
            {"username": "lan_nguyen", "password": "x" * 129, "password_confirmation": "x" * 129},
        ),
        (
            "register",
            {
                "username": "lan_nguyen",
                "password": "too-short",
                "password_confirmation": "too-short",
            },
        ),
        (
            "change-password",
            {
                "current_password": "SECRET-SHOULD-NOT-LEAK",
                "password": PASSWORD,
                "password_confirmation": "wrong",
            },
        ),
        ("login", {"username": "bad name", "password": "SECRET-SHOULD-NOT-LEAK"}),
    ],
)
def test_validation_never_echoes_secret_inputs(accounts, path, payload):
    reply = accounts.client.post("/api/v1/auth/" + path, json=payload)
    assert reply.status_code == 422
    assert "SECRET" not in reply.text and "xxxxx" not in reply.text
    assert reply.headers["cache-control"] == "private, no-store"


def test_origin_and_fetch_metadata_guard_auth_changes(accounts):
    payload = {"username": "lan_nguyen", "password": PASSWORD, "password_confirmation": PASSWORD}
    for headers in (
        {"Origin": "https://attacker.example"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        assert (
            accounts.client.post("/api/v1/auth/register", json=payload, headers=headers).status_code
            == 403
        )
    assert (
        accounts.client.post(
            "/api/v1/auth/register", json=payload, headers={"Origin": "http://localhost:5173"}
        ).status_code
        == 201
    )


def test_limits_persist_across_clients_and_username_spellings(accounts):
    for index in range(10):
        reply = login(TestClient(accounts.app), " UNKNOWN " if index % 2 else "unknown")
        assert reply.status_code == 401, index
    reply = login(TestClient(accounts.app), "unknown")
    assert reply.status_code == 429 and int(reply.headers["retry-after"]) > 0


def test_invalid_cookie_and_feature_off(accounts):
    accounts.client.cookies.set(account_identity.ACCOUNT_COOKIE, "forged", path="/api/v1")
    assert accounts.client.get("/api/v1/auth/session").json()["user"] is None
    accounts.settings.account_auth_enabled = False
    assert accounts.client.get("/api/v1/auth/session").json() == {"enabled": False, "user": None}
    assert login(accounts.client).status_code == 404


def test_https_cookie_secure_and_login_rotates_existing_session(accounts):
    secure = TestClient(accounts.app, base_url="https://testserver")
    created = secure.post(
        "/api/v1/auth/register",
        json={
            "username": "lan_nguyen",
            "password": PASSWORD,
            "password_confirmation": PASSWORD,
        },
    )
    assert created.status_code == 201 and "Secure" in created.headers["set-cookie"]
    registration_cookie = secure.cookies.get(account_identity.ACCOUNT_COOKIE)
    reply = login(secure)
    assert reply.status_code == 200 and "Secure" in reply.headers["set-cookie"]
    old = secure.cookies.get(account_identity.ACCOUNT_COOKIE)
    assert old != registration_cookie
    assert login(secure).status_code == 200
    assert secure.cookies.get(account_identity.ACCOUNT_COOKIE) != old
    with accounts.db() as db:
        assert len(list(db.scalars(select(AccountSessionRecord)))) == 1


def test_failed_session_creation_rolls_back_signup_and_never_sets_cookie(accounts, monkeypatch):
    def unavailable(*args, **kwargs):
        raise SQLAlchemyError("synthetic storage unavailable")

    monkeypatch.setattr(auth, "_create_session", unavailable)
    reply = register(accounts)
    assert reply.status_code == 503
    assert "set-cookie" not in reply.headers
    with accounts.db() as db:
        assert db.scalar(select(UserRecord)) is None
        assert db.scalar(select(AccountLoginRecord)) is None
        assert db.scalar(select(AccountSessionRecord)) is None


def test_duplicate_signup_does_not_replace_the_existing_login(accounts):
    assert register(accounts).status_code == 201
    original = accounts.client.cookies.get(account_identity.ACCOUNT_COOKIE)
    owner = accounts.client.get("/api/v1/auth/session").json()["user"]
    duplicate = register(accounts, "LAN_NGUYEN")
    assert duplicate.status_code == 409
    assert "set-cookie" not in duplicate.headers
    assert accounts.client.cookies.get(account_identity.ACCOUNT_COOKIE) == original
    assert accounts.client.get("/api/v1/auth/session").json()["user"] == owner


def test_new_registration_rotates_an_existing_browser_session(accounts):
    assert register(accounts).status_code == 201
    old_cookie = accounts.client.cookies.get(account_identity.ACCOUNT_COOKIE)
    old_owner = accounts.client.get("/api/v1/auth/session").json()["user"]["id"]
    created = register(accounts, "second_account")
    assert created.status_code == 201
    assert created.json()["user"]["id"] != old_owner
    assert accounts.client.cookies.get(account_identity.ACCOUNT_COOKIE) != old_cookie
    with accounts.db() as db:
        assert len(list(db.scalars(select(UserRecord)))) == 2
        assert len(list(db.scalars(select(AccountSessionRecord)))) == 1
    replay = TestClient(accounts.app)
    replay.cookies.set(account_identity.ACCOUNT_COOKIE, old_cookie, path="/api/v1")
    assert replay.get("/api/v1/auth/session").json()["user"] is None


def test_refresh_rechecks_revocation_within_long_running_request(accounts):
    assert register(accounts).status_code == 201
    assert login(accounts.client).status_code == 200
    cookie = accounts.client.cookies.get(account_identity.ACCOUNT_COOKIE)
    request = Request(
        {
            "type": "http",
            "headers": [
                (b"cookie", f"{account_identity.ACCOUNT_COOKIE}={cookie}".encode()),
            ],
        }
    )
    assert account_identity.read_account_session(request) is not None
    assert accounts.client.post("/api/v1/auth/logout").status_code == 204
    assert account_identity.read_account_session(request, refresh=True) is None


def test_removed_email_recovery_endpoints_absent(accounts):
    for route in ("verify-email", "resend-verification", "forgot-password", "reset-password"):
        assert accounts.client.post("/api/v1/auth/" + route, json={}).status_code == 404
