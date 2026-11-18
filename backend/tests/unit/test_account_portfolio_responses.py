"""Private portfolio responses stay private when input or storage fails."""

import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.api.v1 import portfolio
from app.api.v1.credentials import request_vault
from app.contexts.identity.application.credential_vault import (
    CredentialCipher,
    InMemoryCredentialVault,
)
from app.core import account_identity, session_identity
from app.core.config import Settings
from app.db.models import AccountLoginRecord, AccountSessionRecord, Base, UserRecord
from app.db.session import get_db
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def private_portfolio(monkeypatch, tmp_path):
    settings = Settings(
        _env_file=None,
        app_env="test",
        account_auth_enabled=True,
        database_url=f"sqlite:///{tmp_path / 'accounts.sqlite3'}",
    )
    engine = create_engine(settings.database_url)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    for module in (portfolio, session_identity, account_identity):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(account_identity, "_session_factory", lambda _url: factory)
    token = secrets.token_urlsafe(32)
    with factory() as db:
        now = datetime.now(UTC)
        db.add(
            UserRecord(
                id="private-response-owner",
                email=None,
                display_name="Owner",
                created_at=now,
            )
        )
        db.flush()
        db.add(
            AccountLoginRecord(
                user_id="private-response-owner",
                username="response_owner",
                password_hash="synthetic-hash-unused-by-session-check",
            )
        )
        db.flush()
        db.add(
            AccountSessionRecord(
                user_id="private-response-owner",
                token_hash=account_identity.token_digest(token),
                expires_at=now + timedelta(hours=1),
            )
        )
        db.commit()

    def database():
        with factory() as db:
            yield db

    vault = InMemoryCredentialVault(CredentialCipher(Fernet.generate_key().decode()))
    app = FastAPI()
    app.include_router(portfolio.router, prefix="/api/v1")
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[request_vault] = lambda: vault
    with TestClient(app) as client:
        client.cookies.set(account_identity.ACCOUNT_COOKIE, token, path="/api/v1")
        yield SimpleNamespace(client=client, settings=settings)
    engine.dispose()


@pytest.mark.parametrize(
    "method,path,payload",
    [
        (
            "POST",
            "/api/v1/portfolio/analysis",
            {
                "source": "saved",
                "account_no": "private-account",
                "question": "PRIVATE_PORTFOLIO_TEXT_" * 80,
            },
        ),
        (
            "POST",
            "/api/v1/portfolio/import/ssi",
            {
                "session_id": "PRIVATE_SESSION_" * 10,
                "account_no": "private-account",
            },
        ),
        (
            "POST",
            "/api/v1/portfolio/ssi/overview",
            {
                "session_id": "private-session",
                "account_no": "PRIVATE_ACCOUNT_" * 10,
            },
        ),
        ("GET", "/api/v1/portfolio/ssi/accounts", None),
        ("GET", "/api/v1/portfolio/overview?account_no=" + "PRIVATE_ACCOUNT_" * 10, None),
    ],
)
def test_account_portfolio_validation_is_uncached_and_does_not_echo_private_inputs(
    private_portfolio,
    method,
    path,
    payload,
):
    response = private_portfolio.client.request(method, path, json=payload)
    assert response.status_code == 422, response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert "Cookie" in response.headers["vary"]
    assert "PRIVATE_" not in response.text
    assert isinstance(response.json()["detail"], str)


def test_account_portfolio_storage_failure_keeps_private_response_headers(
    private_portfolio,
    monkeypatch,
):
    class UnavailableReader:
        def overview(self, *_args, **_kwargs):
            raise SQLAlchemyError("PRIVATE_STORAGE_DIAGNOSTIC")

    monkeypatch.setenv("PORTFOLIO_DATA_MODE", "database")
    monkeypatch.setattr(portfolio, "database_reader", UnavailableReader())
    response = private_portfolio.client.get("/api/v1/portfolio/overview")
    assert response.status_code == 503
    assert response.headers["cache-control"] == "private, no-store"
    assert "PRIVATE_STORAGE_DIAGNOSTIC" not in response.text


def test_portfolio_denials_keep_private_headers(private_portfolio):
    blocked = private_portfolio.client.post(
        "/api/v1/portfolio/analysis",
        json={"source": "sample"},
        headers={"Origin": "https://attacker.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert blocked.status_code == 403
    assert blocked.headers["cache-control"] == "private, no-store"
    private_portfolio.client.cookies.clear()
    guest = private_portfolio.client.get("/api/v1/portfolio/sample")
    assert guest.status_code == 401
    assert guest.headers["cache-control"] == "private, no-store"


def test_legacy_guest_validation_error_shape_remains_available(private_portfolio):
    private_portfolio.settings.account_auth_enabled = False
    private_portfolio.settings.portfolio_private_auth_enabled = False
    private_portfolio.client.cookies.clear()
    response = private_portfolio.client.post(
        "/api/v1/portfolio/analysis",
        json={"source": "sample", "question": "x" * 1001},
    )
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)
    assert response.headers["cache-control"] == "private, no-store"
