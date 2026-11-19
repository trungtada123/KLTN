from datetime import UTC, datetime, timedelta

import httpx
import pytest
from app.api.v1 import credentials as credentials_api
from app.contexts.identity.application.credential_vault import (
    CredentialCipher,
    InMemoryCredentialVault,
    ProviderService,
    SqlAlchemyCredentialVault,
    SsiCredentials,
)
from app.contexts.market.infrastructure.ssi_client import SsiContractError
from app.db.models import Base, ProviderAuthSessionRecord, ProviderCredentialRecord, UserRecord
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker


def _vault() -> InMemoryCredentialVault:
    return InMemoryCredentialVault(CredentialCipher(Fernet.generate_key().decode()))


def test_ssi_auth_error_preserves_provider_code_without_credentials() -> None:
    request = httpx.Request("POST", "https://api.ssi.com.vn/api/v3/auth/token")
    response = httpx.Response(
        401,
        request=request,
        json={"code": 401105, "msg": "ApiKey hoặc ApiSecret không đúng"},
    )
    error = credentials_api._ssi_auth_error(
        httpx.HTTPStatusError("unauthorized", request=request, response=response),
        "SSI auth failed",
    )
    assert error.status_code == 502
    assert "401105" in str(error.detail)
    assert "ApiKey" in str(error.detail)
    assert "secret-value" not in str(error.detail)


def test_ssi_auth_error_explains_known_otp_failure_without_exposing_tokens() -> None:
    request = httpx.Request("POST", "https://api.ssi.com.vn/api/v3/auth/token")
    response = httpx.Response(401, request=request, json={"code": 401100, "msg": "invalid"})
    error = credentials_api._ssi_auth_error(
        httpx.HTTPStatusError("unauthorized", request=request, response=response),
        "SSI authentication failed",
    )
    assert error.status_code == 502
    assert "401100" in str(error.detail)
    assert "không đúng hoặc đã hết hạn" in str(error.detail)


def test_ssi_connect_timeout_returns_safe_retryable_error() -> None:
    request = httpx.Request("POST", "https://api.ssi.com.vn/api/v3/auth/token")
    error = credentials_api._ssi_auth_error(
        httpx.ConnectTimeout("timed out", request=request),
        "SSI OTP challenge failed",
    )

    assert error.status_code == 503
    assert "thử lại sau" in str(error.detail)
    assert "api.ssi.com.vn" not in str(error.detail)


def test_credentials_are_encrypted_and_not_returned_as_plaintext() -> None:
    vault = _vault()
    creds = SsiCredentials("id", "secret", "public", "private")
    stored = vault.save("user", ProviderService.TRADING, creds)
    assert stored.ciphertext != "id\x1fsecret\x1fpublic\x1fprivate"
    assert "secret" not in stored.ciphertext
    assert vault.get("user", ProviderService.TRADING)[1] == creds


def test_trading_session_requires_otp_and_expires() -> None:
    vault = _vault()
    vault.save("user", ProviderService.TRADING, SsiCredentials("id", "secret", "public", "private"))
    session = vault.start_trading_session("user")
    assert session.status == "otp_required"
    with pytest.raises(ValueError, match="invalid OTP"):
        vault.verify_otp(session.id, "user", "12")
    session.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(ValueError, match="expired"):
        vault.verify_otp(session.id, "user", "1234")


def test_otp_retries_are_bounded_and_lock_the_session() -> None:
    vault = _vault()
    vault.save("user", ProviderService.TRADING, SsiCredentials("id", "secret", "public", "private"))
    session = vault.start_trading_session("user")

    for _ in range(5):
        with pytest.raises(ValueError, match="invalid OTP"):
            vault.verify_otp(session.id, "user", "bad")

    assert session.otp_attempts == 5
    assert session.status == "otp_required"
    with pytest.raises(ValueError, match="too many OTP attempts"):
        vault.verify_otp(session.id, "user", "123456")
    assert session.status == "locked"


def test_live_otp_attempt_never_creates_a_fixture_token() -> None:
    vault = _vault()
    vault.save("user", ProviderService.TRADING, SsiCredentials("id", "secret", "public", "private"))
    session = vault.start_trading_session("user")

    pending = vault.verify_otp(session.id, "user", "123456", fixture_mode=False)

    assert pending.status == "otp_required"
    assert pending.otp_attempts == 1
    assert pending.access_token_ciphertext is None


def test_live_session_encrypts_access_and_refresh_tokens() -> None:
    vault = _vault()
    vault.save("user", ProviderService.TRADING, SsiCredentials("id", "secret", "public", "private"))
    session = vault.start_trading_session("user")
    authenticated = vault.authenticate_session(
        session.id,
        "user",
        "live-access-token",
        "live-refresh-token",
    )

    assert authenticated.status == "authenticated"
    assert authenticated.access_token_ciphertext != "live-access-token"
    assert authenticated.refresh_token_ciphertext != "live-refresh-token"
    assert vault.access_token(session.id, "user") == "live-access-token"
    assert vault.refresh_token(session.id, "user") == "live-refresh-token"


def test_expired_access_token_is_rejected_but_refresh_token_can_rotate() -> None:
    vault = _vault()
    vault.save("user", ProviderService.TRADING, SsiCredentials("id", "secret", "public", "private"))
    session = vault.start_trading_session("user")
    vault.authenticate_session(
        session.id,
        "user",
        "old-access",
        "refresh",
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    assert vault.access_token(session.id, "user") is None
    assert vault.refresh_token(session.id, "user") == "refresh"
    rotated = vault.authenticate_session(
        session.id,
        "user",
        "new-access",
        "new-refresh",
        expires_at=datetime.now(UTC) + timedelta(minutes=1),
        allow_expired=True,
    )
    assert rotated.status == "authenticated"
    assert vault.access_token(session.id, "user") == "new-access"


def test_sessions_are_isolated_by_provider_service() -> None:
    vault = _vault()
    creds = SsiCredentials("id", "secret", "public", "private")
    vault.save("user", ProviderService.TRADING, creds)
    vault.save("user", ProviderService.FCDATA, creds)
    trading = vault.start_trading_session("user")
    fcdata = vault.start_fcdata_session("user")
    vault.authenticate_session(trading.id, "user", "trading-access", "trading-refresh")
    vault.authenticate_session(fcdata.id, "user", "fcdata-access", "fcdata-refresh")

    assert vault.access_token(trading.id, "user", ProviderService.TRADING) == "trading-access"
    assert vault.access_token(fcdata.id, "user", ProviderService.FCDATA) == "fcdata-access"
    assert vault.access_token(trading.id, "user", ProviderService.FCDATA) is None
    assert vault.access_token(fcdata.id, "user", ProviderService.TRADING) is None
    assert vault.refresh_token(trading.id, "user", ProviderService.FCDATA) is None
    assert vault.refresh_token(fcdata.id, "user", ProviderService.TRADING) is None


def test_fcdata_session_cannot_enter_trading_otp_flow() -> None:
    vault = _vault()
    vault.save(
        "user", ProviderService.FCDATA, SsiCredentials("id", "secret", "public", "private")
    )
    session = vault.start_fcdata_session("user")
    with pytest.raises(LookupError, match="trading session not found"):
        vault.verify_otp(session.id, "user", "1234")


def test_fcdata_system_session_does_not_require_user_credential() -> None:
    vault = _vault()
    session = vault.start_fcdata_session("user", system_fingerprint="system-fp")
    assert session.service is ProviderService.FCDATA
    assert session.credential_fingerprint == "system-fp"


def test_durable_system_fcdata_session_creates_its_owner_without_personal_credentials() -> None:
    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    cipher = CredentialCipher(Fernet.generate_key().decode())
    try:
        with session_factory() as db:
            vault = SqlAlchemyCredentialVault(db, cipher)
            first = vault.start_fcdata_session("telegram:42", system_fingerprint="system-fp")
            second = vault.start_fcdata_session("telegram:42", system_fingerprint="system-fp")
            assert first.id != second.id
            assert db.get(UserRecord, "telegram:42") is not None
            assert db.get(ProviderAuthSessionRecord, first.id).credential_id is None
            assert db.scalar(select(func.count()).select_from(ProviderCredentialRecord)) == 0
            assert vault.session(first.id, "telegram:99") is None
            assert vault.session(first.id, "telegram:42").service is ProviderService.FCDATA
            with pytest.raises(LookupError, match="trading credentials"):
                vault.start_trading_session("telegram:42")
    finally:
        engine.dispose()


def test_sqlalchemy_vault_persists_encrypted_credentials_and_otp_session() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    creds = SsiCredentials("id", "secret", "public", "private")
    cipher = CredentialCipher(Fernet.generate_key().decode())

    with session_factory() as db:
        vault = SqlAlchemyCredentialVault(db, cipher)
        stored = vault.save("user", ProviderService.TRADING, creds)
        repeated = vault.save("user", ProviderService.TRADING, creds)
        assert repeated.fingerprint == stored.fingerprint
        assert db.scalar(select(func.count()).select_from(ProviderCredentialRecord)) == 1
        session = vault.start_trading_session("user")
        assert vault.verify_otp(session.id, "user", "1234").status == "authenticated_fixture"
        assert stored.ciphertext != "id\x1fsecret\x1fpublic\x1fprivate"

    with session_factory() as db:
        restored = SqlAlchemyCredentialVault(db, cipher)
        item = restored.get("user", ProviderService.TRADING)
        assert item is not None
        assert item[1] == creds
        assert restored.session(session.id, "user").status == "authenticated_fixture"


def test_sqlalchemy_live_session_encrypts_both_tokens() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    cipher = CredentialCipher(Fernet.generate_key().decode())

    with session_factory() as db:
        vault = SqlAlchemyCredentialVault(db, cipher)
        vault.save(
            "user",
            ProviderService.TRADING,
            SsiCredentials("id", "secret", "public", "private"),
        )
        session = vault.start_trading_session("user")
        result = vault.authenticate_session(
            session.id,
            "user",
            "live-access-token",
            "live-refresh-token",
        )
        record = db.get(ProviderAuthSessionRecord, session.id)
        assert result.status == "authenticated"
        assert record.access_token_ciphertext != "live-access-token"
        assert record.refresh_token_ciphertext != "live-refresh-token"
        assert vault.refresh_token(session.id, "user") == "live-refresh-token"


def test_sqlalchemy_fcdata_system_session_has_no_user_credential_dependency() -> None:
    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    cipher = CredentialCipher(Fernet.generate_key().decode())

    with session_factory() as db:
        vault = SqlAlchemyCredentialVault(db, cipher)
        session = vault.start_fcdata_session("user", system_fingerprint="system-fp")
        record = db.get(ProviderAuthSessionRecord, session.id)
        assert session.credential_fingerprint == ""
        assert record is not None
        assert record.credential_id is None


def test_request_vault_reuses_fixture_vault_across_requests(monkeypatch) -> None:
    # A deterministic valid Fernet key keeps this test independent of .env.
    from cryptography.fernet import Fernet

    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    credentials_api._memory_vault = None
    credentials_api._memory_vault_key = None

    first = next(credentials_api.request_vault())
    second = next(credentials_api.request_vault())

    assert first is second


def test_global_fcdata_credentials_are_complete_and_not_user_scoped(monkeypatch) -> None:
    monkeypatch.setenv("SSI_FCDATA_CONSUMER_ID", "system-id")
    monkeypatch.setenv("SSI_FCDATA_CONSUMER_SECRET", "system-secret")
    monkeypatch.setenv("SSI_FCDATA_PUBLIC_KEY", "system-public")
    monkeypatch.setenv("SSI_FCDATA_PRIVATE_KEY", "system-private")

    credentials = credentials_api._global_fcdata_credentials()

    assert credentials is not None
    assert credentials.consumer_id == "system-id"
    assert credentials.api_key == "system-id"


def test_global_fcdata_credentials_reject_partial_configuration(monkeypatch) -> None:
    monkeypatch.setenv("SSI_FCDATA_CONSUMER_ID", "system-id")
    monkeypatch.delenv("SSI_FCDATA_CONSUMER_SECRET", raising=False)
    monkeypatch.delenv("SSI_FCDATA_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("SSI_FCDATA_PRIVATE_KEY", raising=False)

    with pytest.raises(SsiContractError, match="incomplete"):
        credentials_api._global_fcdata_credentials()


def test_system_trading_credentials_keep_consumer_id_separate_from_api_pair(monkeypatch) -> None:
    monkeypatch.setenv("SSI_FCDATA_CONSUMER_ID", "consumer-id")
    monkeypatch.setenv("SSI_FCDATA_CONSUMER_SECRET", "consumer-secret")
    monkeypatch.setenv("SSI_FCDATA_API_KEY", "api-key")
    monkeypatch.setenv("SSI_FCDATA_API_SECRET", "api-secret")
    monkeypatch.setenv("SSI_FCDATA_PUBLIC_KEY", "public")
    monkeypatch.setenv("SSI_FCDATA_PRIVATE_KEY", "private")

    credentials = credentials_api._system_trading_credentials()

    assert credentials is not None
    assert credentials.consumer_id == "consumer-id"
    assert credentials.consumer_secret == "consumer-secret"
    assert credentials.api_key == "api-key"
    assert credentials.api_secret == "api-secret"
