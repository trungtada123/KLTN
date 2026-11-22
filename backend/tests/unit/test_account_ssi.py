"""Account-bound SSI keys and sessions, exercised without contacting SSI."""

import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from app.api.v1 import auth, credentials, identity, portfolio, telegram_account
from app.contexts.identity.application.credential_vault import (
    CredentialCipher,
    InMemoryCredentialVault,
    ProviderService,
    SqlAlchemyCredentialVault,
)
from app.contexts.portfolio.application import telegram_cash
from app.core import account_identity, session_identity
from app.core.config import Settings
from app.db.models import (
    AccountLoginRecord,
    AccountSessionRecord,
    Base,
    ProviderAuthSessionRecord,
    ProviderCredentialRecord,
    UserRecord,
)
from app.db.session import get_db
from app.integrations.telegram.state import SQLiteTelegramState
from app.integrations.telegram_bot import TelegramBot
from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import sessionmaker

_SSI = "/api/v1/connections/ssi"
_PAIR = {"api_key": "synthetic-owner-a-key", "api_secret": "synthetic-owner-a-secret"}


@pytest.fixture
def account_ssi(monkeypatch, tmp_path):
    settings = Settings(
        _env_file=None,
        app_env="test",
        account_auth_enabled=True,
        # Prove account mode never falls back to the historical demo identity.
        portfolio_private_auth_enabled=False,
        database_url=f"sqlite:///{tmp_path / 'accounts.sqlite3'}",
        credential_storage_mode="database",
        credential_encryption_key=Fernet.generate_key().decode("ascii"),
        ssi_live_enabled=False,
    )
    engine = create_engine(settings.database_url)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    cipher = CredentialCipher(settings.credential_encryption_key)
    for module in (auth, credentials, portfolio, session_identity, account_identity, telegram_account):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(account_identity, "_session_factory", lambda _url: factory)
    monkeypatch.setattr(credentials, "_global_fcdata_credentials", lambda: None)

    def no_shared_trading_keys():
        raise AssertionError("Account mode must not read the demo Trading keys")

    monkeypatch.setattr(credentials, "_system_trading_credentials", no_shared_trading_keys)

    def database():
        with factory() as db:
            yield db

    def sql_vault():
        with factory() as db:
            yield SqlAlchemyCredentialVault(db, cipher)

    app = FastAPI()
    for router in (auth.router, identity.router, credentials.router, portfolio.router, telegram_account.router):
        app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[credentials.request_vault] = sql_vault

    @app.get("/api/v1/private-owner")
    def private_owner(user_id: str = Depends(session_identity.get_private_user)):
        return {"owner": user_id}

    def username(user_id):
        return "synthetic_" + user_id.replace("-", "")[:16]

    def browser(user_id=None, *, active=True):
        user_id = user_id or str(uuid4())
        token = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        with factory() as db:
            if db.get(UserRecord, user_id) is None:
                db.add(UserRecord(
                    id=user_id,
                    email=None,
                    display_name="Synthetic account",
                    status="active" if active else "disabled",
                    created_at=now,
                ))
                db.flush()
                db.add(AccountLoginRecord(
                    user_id=user_id,
                    username=username(user_id),
                    password_hash="synthetic-password-hash-not-used-for-login",
                ))
                db.flush()
            db.add(AccountSessionRecord(
                token_hash=account_identity.token_digest(token),
                user_id=user_id,
                expires_at=now + timedelta(hours=1),
            ))
            db.commit()
        client = TestClient(app)
        client.cookies.set(account_identity.ACCOUNT_COOKIE, token, path="/api/v1")
        return client, user_id

    def authenticated(client, user_id):
        assert client.put(_SSI + "/credentials/trading", json=_PAIR).status_code == 200
        started = client.post(_SSI + "/trading/sessions")
        assert started.status_code == 200
        session_id = started.json()["session_id"]
        with factory() as db:
            SqlAlchemyCredentialVault(db, cipher).authenticate_session(
                session_id,
                user_id,
                "synthetic-provider-access-token",
                "synthetic-provider-refresh-token",
                expires_at=datetime.now(UTC) + timedelta(minutes=30),
            )
        return session_id

    yield SimpleNamespace(
        app=app, settings=settings, browser=browser, authenticated=authenticated,
        factory=factory, cipher=cipher, username=username,
    )
    engine.dispose()


@pytest.mark.asyncio
async def test_telegram_cash_link_uses_the_web_account_and_can_be_revoked(account_ssi, monkeypatch, tmp_path):
    owner, owner_id = account_ssi.browser()
    other, other_id = account_ssi.browser()
    account_ssi.authenticated(owner, owner_id)
    settings = account_ssi.settings.model_copy(update={
        "ssi_live_enabled": True,
        "telegram_bot_token": "12345678:" + "x" * 35,
        "telegram_web_url": "https://astro-fi.example",
    })
    bot = TelegramBot(settings, state=SQLiteTelegramState(tmp_path / "telegram.sqlite"), pace_outbound=False)
    path = "/api/v1/account/telegram"
    owner_header = {"X-AstroFi-Expected-Account": owner_id}
    other_header = {"X-AstroFi-Expected-Account": other_id}
    provider_calls = []
    fail_balance = False
    unlink_on_balance = False

    class Trading:
        def __init__(self, token, *, endpoints):
            assert token == "synthetic-provider-access-token"

        async def account_info(self):
            provider_calls.append("accounts")
            return {"data": [
                {"accountNo": "synthetic-margin", "accountType": "Margin"},
                {"accountNo": "synthetic-cash", "accountType": "Cash"},
            ]}

        async def balance(self, account, *, client_id):
            assert account == "synthetic-cash"
            if fail_balance:
                response = httpx.Response(401, request=httpx.Request("GET", "https://ssi.example"))
                response.raise_for_status()
            if unlink_on_balance:
                assert owner.delete(path, headers=owner_header).status_code == 204
            return {"equity": {"accountNo": account, "accountBalance": "-168"}}

        async def positions(self, account, *, client_id):
            assert account == "synthetic-cash"
            return {"equity": [
                {"accountNo": account, "symbol": "FPT", "quantity": "2"},
                {"accountNo": account, "symbol": "HPG", "quantity": "0"},
            ]}

        async def ppmmr_account(self, account):
            assert account == "synthetic-cash"
            return {"equity": {"accountNo": account, "totalEquity": "1200000"}}

    monkeypatch.setattr(telegram_cash, "SsiTradingClient", Trading)
    messages = []

    def handle(request):
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "answerCallbackQuery":
            return httpx.Response(200, json={"ok": True, "result": True})
        assert method == "sendMessage", "Private data must stay out of the research API"
        messages.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(messages)}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as channel:
        async def show(chat_id, *, sender=None, chat_type="private"):
            await bot.handle_update(channel, {"message": {
                "text": "/portfolio", "from": {"id": chat_id if sender is None else sender},
                "chat": {"id": chat_id, "type": chat_type},
            }})

        async def make_proof(chat_id):
            await bot.handle_update(channel, {"callback_query": {
                "id": "synthetic-callback", "from": {"id": chat_id}, "data": "astro:portfolio_link",
                "message": {"chat": {"id": chat_id, "type": "private"}},
            }})
            message = messages[-1]
            assert message["protect_content"] is True
            code = re.search(r"Mã xác nhận: (\w+)", message["text"])[1]
            url = message["reply_markup"]["inline_keyboard"][0][0]["url"]
            assert code not in url
            assert urlsplit(url).path == "/account"
            return {"challenge": parse_qs(urlsplit(url).query)["telegram_link"][0], "code": code}

        await show(-42, chat_type="group")
        await show(42, sender=99)
        assert not provider_calls and not messages
        await show(42)
        assert messages[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "astro:portfolio_link"
        assert not provider_calls
        proof = await make_proof(42)
        assert TestClient(account_ssi.app).post(path, json=proof).status_code == 401
        assert other.post(path, json=proof, headers=owner_header).status_code == 409
        assert owner.post(path, json=proof, headers={**owner_header, "Origin": "https://elsewhere.example"}).status_code == 403
        wrong_code = ("A" if proof["code"].startswith("B") else "B") + proof["code"][1:]
        assert other.post(path, json={**proof, "code": wrong_code}, headers=other_header).status_code == 410
        assert owner.get(path).json() == {"linked": False}
        linked = owner.post(path, json=proof, headers=owner_header)
        assert linked.json() == {"linked": True} and "no-store" in linked.headers["cache-control"]
        assert other.post(path, json=proof, headers=other_header).status_code == 410
        assert other.get(path).json() == {"linked": False}
        second_proof = await make_proof(99)
        assert owner.post(path, json=second_proof, headers=owner_header).status_code == 409

        await show(99)
        assert not provider_calls
        await show(42)
        assert provider_calls == ["accounts"]
        message = messages[-1]
        assert message["protect_content"] is True
        assert "Tiền mặt: -168" in message["text"]
        assert "Tài sản ròng SSI báo: 1.200.000" in message["text"]
        assert "Số mã đang nắm giữ: 1" in message["text"]
        assert "synthetic-" not in message["text"]

        fail_balance = True
        await show(42)
        assert "xác thực lại" in messages[-1]["text"]
        assert "1.200.000" not in messages[-1]["text"]
        fail_balance = False
        unlink_on_balance = True
        await show(42)
        assert owner.get(path).json() == {"linked": False}
        assert "1.200.000" not in messages[-1]["text"]
        assert messages[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "astro:portfolio_link"


def test_account_ssi_requires_active_login_and_ignores_spoofed_identity(account_ssi):
    guest = TestClient(account_ssi.app)
    for method, path, payload in (
        ("get", "/api/v1/private-owner", None),
        ("post", "/api/v1/identity/session", None),
        ("get", _SSI + "/credentials/trading", None),
        ("put", _SSI + "/credentials/trading", _PAIR),
        ("get", _SSI + "/trading/session", None),
        ("post", _SSI + "/trading/sessions", None),
        ("get", "/api/v1/portfolio/sample", None),
        ("get", "/api/v1/portfolio/overview", None),
    ):
        result = guest.request(method, path, json=payload, headers={"X-User-ID": "demo-user"})
        assert result.status_code == 401, (path, result.text)
    disabled, _ = account_ssi.browser(active=False)
    assert disabled.get(_SSI + "/credentials/trading").status_code == 401
    a, owner = account_ssi.browser()
    result = a.post("/api/v1/identity/session", json={"actor_id": "victim"})
    assert result.status_code == 200
    assert result.json()["actor_id"] == owner
    assert "set-cookie" not in result.headers
    assert a.get("/api/v1/private-owner", headers={"X-User-ID": "victim"}).json() == {
        "owner": owner
    }
    assert guest.get(_SSI + "/credentials/fcdata").status_code == 200
    ready = guest.get(_SSI + "/live-status")
    assert ready.status_code == 200
    assert ready.json()["trading_configured"] is False
    assert ready.json()["trading_configured_from_env"] is False


def test_account_ssi_keys_and_live_session_restore_across_browsers(account_ssi):
    a, owner = account_ssi.browser()
    session_id = account_ssi.authenticated(a, owner)
    restored = a.get(_SSI + "/trading/session")
    assert restored.status_code == 200
    assert restored.json()["session_id"] == session_id
    assert restored.json()["status"] == "authenticated"
    assert restored.headers["cache-control"] == "no-store, private"
    assert restored.headers["vary"] == "Cookie"
    assert set(restored.json()) == {"session_id", "status", "expires_at", "attempts_remaining"}
    second_browser, _ = account_ssi.browser(owner)
    assert second_browser.get(_SSI + "/trading/session").json()["session_id"] == session_id
    assert second_browser.get(_SSI + "/credentials/trading").json()["configured"] is True
    b, other_owner = account_ssi.browser()
    assert owner != other_owner
    assert b.get(_SSI + "/trading/session", headers={"X-User-ID": owner}).status_code == 404
    assert b.get(_SSI + "/trading/session").headers["cache-control"] == "no-store, private"
    assert b.get(_SSI + "/credentials/trading").json()["configured"] is False
    assert b.post(_SSI + "/trading/sessions").status_code == 409
    blocked = b.post(_SSI + f"/trading/sessions/{session_id}/otp", json={"otp": "123456"})
    assert blocked.status_code == 404
    with account_ssi.factory() as db:
        rows = db.scalars(select(ProviderCredentialRecord)).all()
        assert len(rows) == 1
        assert rows[0].user_id == owner
        assert _PAIR["api_key"] not in rows[0].ciphertext
        assert _PAIR["api_secret"] not in rows[0].ciphertext
        record = db.get(ProviderAuthSessionRecord, session_id)
        assert record.otp_attempts == 0
        assert "synthetic-provider-access-token" not in record.access_token_ciphertext


def test_application_logout_preserves_saved_ssi_and_relogin_restores(account_ssi):
    a, owner = account_ssi.browser()
    session_id = account_ssi.authenticated(a, owner)
    # Old close-session UI must no longer erase the account's saved connection.
    assert a.delete("/api/v1/identity/session").status_code == 204
    assert a.get(_SSI + "/trading/session").json()["session_id"] == session_id
    assert a.post("/api/v1/auth/logout").status_code == 204
    assert a.get(_SSI + "/credentials/trading").status_code == 401
    relogged, _ = account_ssi.browser(owner)
    assert relogged.get(_SSI + "/credentials/trading").json()["configured"] is True
    assert relogged.get(_SSI + "/trading/session").json()["session_id"] == session_id
    with account_ssi.factory() as db:
        assert SqlAlchemyCredentialVault(db, account_ssi.cipher).get(
            owner, ProviderService.TRADING
        ) is not None


def test_password_change_revokes_app_sessions_but_preserves_saved_ssi(account_ssi):
    a, owner = account_ssi.browser()
    session_id = account_ssi.authenticated(a, owner)
    other_browser, _ = account_ssi.browser(owner)
    with account_ssi.factory() as db:
        login = db.get(AccountLoginRecord, owner)
        login.password_hash = auth._hasher.hash("Synthetic-current-password-491!")
        db.commit()
    changed = a.post("/api/v1/auth/change-password", json={
        "current_password": "Synthetic-current-password-491!",
        "password": "Synthetic-new-password-492!",
        "password_confirmation": "Synthetic-new-password-492!",
    })
    assert changed.status_code == 200
    assert a.get(_SSI + "/credentials/trading").status_code == 401
    assert other_browser.get(_SSI + "/trading/session").status_code == 401
    relogged = TestClient(account_ssi.app)
    logged_in = relogged.post("/api/v1/auth/login", json={
        "username": account_ssi.username(owner), "password": "Synthetic-new-password-492!"
    })
    assert logged_in.status_code == 200
    assert relogged.get(_SSI + "/credentials/trading").json()["configured"] is True
    assert relogged.get(_SSI + "/trading/session").json()["session_id"] == session_id
    assert a.post("/api/v1/auth/change-password", json={
        "current_password": "Synthetic-new-password-492!",
        "password": "Synthetic-other-password-493!",
        "password_confirmation": "Synthetic-other-password-493!",
    }).status_code == 401


@pytest.mark.parametrize("session_status", [
    "otp_required", "token_required", "authenticated_fixture", "locked", "revoked"
])
def test_restore_does_not_treat_non_live_states_as_authenticated(account_ssi, session_status):
    a, owner = account_ssi.browser()
    session_id = account_ssi.authenticated(a, owner)
    with account_ssi.factory() as db:
        db.execute(update(ProviderAuthSessionRecord).where(
            ProviderAuthSessionRecord.id == session_id
        ).values(status=session_status))
        db.commit()
    assert a.get(_SSI + "/trading/session").status_code == 404
    assert a.get(_SSI + "/credentials/trading").json()["configured"] is True


def test_expired_and_fixture_ssi_sessions_are_not_restored(account_ssi):
    a, owner = account_ssi.browser()
    session_id = account_ssi.authenticated(a, owner)
    with account_ssi.factory() as db:
        db.execute(update(ProviderAuthSessionRecord).where(
            ProviderAuthSessionRecord.id == session_id
        ).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        db.commit()
    assert a.get(_SSI + "/trading/session").status_code == 404
    assert a.get(_SSI + "/credentials/trading").json()["configured"] is True
    pending = a.post(_SSI + "/trading/sessions").json()["session_id"]
    invalid = a.post(_SSI + f"/trading/sessions/{pending}/otp", json={"otp": "12bad-secret"})
    assert invalid.status_code == 422
    assert "12bad-secret" not in invalid.text
    valid = a.post(_SSI + f"/trading/sessions/{pending}/otp", json={"otp": "123456"})
    assert valid.status_code == 200
    assert valid.json()["status"] == "authenticated_fixture"
    assert a.get(_SSI + "/trading/session").status_code == 404


def test_failed_live_otp_never_exposes_tokens_or_discards_saved_keys(account_ssi, monkeypatch):
    account_ssi.settings.ssi_live_enabled = True
    a, owner = account_ssi.browser()
    assert a.put(_SSI + "/credentials/trading", json=_PAIR).status_code == 200
    calls = []

    async def request_otp(*_args, **_kwargs):
        return {"transactionId": "synthetic-challenge"}

    async def reject_otp(*_args, **_kwargs):
        calls.append("otp")
        response = httpx.Response(401, json={
            "code": "401100", "message": "synthetic-provider-sensitive-value"
        }, request=httpx.Request("POST", "https://ssi.invalid/token"))
        raise httpx.HTTPStatusError("Rejected OTP", request=response.request, response=response)

    monkeypatch.setattr(credentials.SsiAuthClient, "request_otp", request_otp)
    monkeypatch.setattr(credentials.SsiAuthClient, "issue_token", reject_otp)
    pending = a.post(_SSI + "/trading/sessions")
    assert pending.status_code == 200
    session_id = pending.json()["session_id"]
    b, _ = account_ssi.browser()
    assert b.post(_SSI + f"/trading/sessions/{session_id}/otp", json={
        "otp": "123456"
    }).status_code == 404
    assert calls == []
    for _attempt in range(5):
        denied = a.post(_SSI + f"/trading/sessions/{session_id}/otp", json={"otp": "123456"})
        assert denied.status_code == 502
        assert "401100" in denied.text
        assert "synthetic-provider-sensitive-value" not in denied.text
        assert a.get(_SSI + "/trading/session").status_code == 404
    locked = a.post(_SSI + f"/trading/sessions/{session_id}/otp", json={"otp": "123456"})
    assert locked.status_code == 422
    assert len(calls) == 5
    assert a.get(_SSI + "/credentials/trading").json()["configured"] is True
    with account_ssi.factory() as db:
        row = db.get(ProviderAuthSessionRecord, session_id)
        assert row.user_id == owner
        assert row.status == "locked"
        assert row.access_token_ciphertext is None
    # Asking for a fresh challenge remains available without re-entering keys.
    assert a.post(_SSI + "/trading/sessions").status_code == 200


def test_cross_account_ssi_reads_and_refresh_never_call_the_provider(account_ssi, monkeypatch):
    a, owner = account_ssi.browser()
    session_id = account_ssi.authenticated(a, owner)
    account_ssi.settings.ssi_live_enabled = True
    b, _ = account_ssi.browser()

    def unexpected_provider(*_args, **_kwargs):
        raise AssertionError("Unauthorized request must not reach SSI")

    monkeypatch.setattr(portfolio, "SsiTradingClient", unexpected_provider)
    monkeypatch.setattr(credentials.SsiAuthClient, "refresh_token", unexpected_provider)
    spoof = {"X-User-ID": owner}
    assert b.get("/api/v1/portfolio/ssi/accounts", params={
        "session_id": session_id
    }, headers=spoof).status_code == 401
    for path in ("/api/v1/portfolio/ssi/overview", "/api/v1/portfolio/import/ssi"):
        assert b.post(path, json={
            "session_id": session_id, "account_no": "synthetic-account"
        }, headers=spoof).status_code == 401
    refresh = b.post(_SSI + f"/trading/sessions/{session_id}/refresh", headers=spoof)
    assert refresh.status_code == 401
    assert a.get(_SSI + "/trading/session").json()["session_id"] == session_id


def test_rotating_ssi_keys_invalidates_the_previous_live_session(account_ssi):
    a, owner = account_ssi.browser()
    old_session = account_ssi.authenticated(a, owner)
    assert a.put(_SSI + "/credentials/trading", json={
        "api_key": "synthetic-new-owner-key", "api_secret": "synthetic-new-owner-secret"
    }).status_code == 200
    assert a.get(_SSI + "/credentials/trading").json()["configured"] is True
    assert a.get(_SSI + "/trading/session").status_code == 404
    with account_ssi.factory() as db:
        vault = SqlAlchemyCredentialVault(db, account_ssi.cipher)
        assert vault.access_token(old_session, owner) is None
        assert vault.refresh_token(old_session, owner) is None


def test_explicit_disconnect_revokes_only_owned_ssi_tokens_and_keys(account_ssi):
    a, owner = account_ssi.browser()
    session_id = account_ssi.authenticated(a, owner)
    b, _ = account_ssi.browser()
    assert b.delete(_SSI + "/credentials/trading", headers={"X-User-ID": owner}).status_code == 204
    assert a.get(_SSI + "/trading/session").status_code == 200
    assert a.delete(_SSI + "/credentials/trading").status_code == 204
    assert a.get(_SSI + "/credentials/trading").json()["configured"] is False
    assert a.get(_SSI + "/trading/session").status_code == 404
    assert a.post(_SSI + "/trading/sessions").status_code == 409
    assert a.get("/api/v1/identity/session").status_code == 200
    with account_ssi.factory() as db:
        record = db.get(ProviderAuthSessionRecord, session_id)
        assert record.access_token_ciphertext is None
        assert record.refresh_token_ciphertext is None


def test_account_ssi_rejects_in_memory_key_storage_without_blocking_public_status(account_ssi):
    memory = InMemoryCredentialVault(account_ssi.cipher)
    account_ssi.app.dependency_overrides[credentials.request_vault] = lambda: memory
    a, owner = account_ssi.browser()
    assert a.put(_SSI + "/credentials/trading", json=_PAIR).status_code == 503
    assert a.post(_SSI + "/trading/sessions").status_code == 503
    assert a.get(_SSI + "/trading/session").status_code == 503
    assert memory.get(owner, ProviderService.TRADING) is None
    guest = TestClient(account_ssi.app)
    assert guest.get(_SSI + "/credentials/fcdata").status_code == 200
    assert guest.get(_SSI + "/live-status").status_code == 200


def test_account_ssi_rejects_cross_site_writes_and_legacy_capture_access(account_ssi, monkeypatch):
    a, _ = account_ssi.browser()
    for headers in ({"Origin": "https://attacker.example"}, {"Sec-Fetch-Site": "cross-site"}):
        result = a.put(_SSI + "/credentials/trading", json=_PAIR, headers=headers)
        assert result.status_code == 403
    monkeypatch.setenv("SSI_CAPTURE_DEBUG_API_KEY", "synthetic-internal-key")
    assert a.get("/api/v1/portfolio/ssi/captures", headers={
        "X-Internal-Key": "synthetic-internal-key"
    }).status_code == 404


def test_ssi_error_responses_do_not_echo_provider_secrets():
    response = httpx.Response(401, json={
        "code": "synthetic-secret-in-code",
        "message": "synthetic-secret-in-message",
    }, request=httpx.Request("POST", "https://ssi.invalid/token"))
    error = httpx.HTTPStatusError("provider error", request=response.request, response=response)
    safe = credentials._ssi_auth_error(error, "SSI authentication failed")
    assert safe.status_code == 502
    assert "HTTP 401" in safe.detail
    assert "synthetic-secret" not in safe.detail


def test_invalid_ssi_form_never_echoes_key_or_otp_inputs(account_ssi):
    a, _ = account_ssi.browser()
    malformed = a.put(_SSI + "/credentials/trading", json={
        "api_key": ["synthetic-sensitive-key"], "api_secret": "synthetic-sensitive-secret"
    })
    assert malformed.status_code == 422
    assert "synthetic-sensitive" not in malformed.text
    assert malformed.headers["cache-control"] == "no-store, private"
    assert a.put(_SSI + "/credentials/trading", json=_PAIR).status_code == 200
    pending = a.post(_SSI + "/trading/sessions").json()["session_id"]
    invalid = a.post(_SSI + f"/trading/sessions/{pending}/otp", json={
        "otp": ["synthetic-sensitive-otp"]
    })
    assert invalid.status_code == 422
    assert "synthetic-sensitive" not in invalid.text
