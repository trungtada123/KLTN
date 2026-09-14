import os
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from pydantic import BaseModel, Field, SecretStr

from app.contexts.identity.application.credential_vault import (
    CredentialCipher,
    InMemoryCredentialVault,
    ProviderService,
    SqlAlchemyCredentialVault,
    SsiCredentials,
    credential_fingerprint,
)
from app.contexts.market.infrastructure.ssi_client import (
    SsiApiCredentialMapping,
    SsiAuthClient,
    SsiContractError,
    extract_optional_otp_transaction_id,
    extract_token_expiry,
    extract_token_response,
)
from app.core.config import Settings, get_settings
from app.db.session import get_db

router = APIRouter(prefix="/connections/ssi", tags=["ssi-connections"])


def _ssi_auth_error(exc: Exception, fallback: str) -> HTTPException:
    """Expose only SSI status/code/message; never echo request credentials."""
    # Read the response attribute defensively: HTTP client wrappers and test
    # doubles may expose the same contract without sharing the exact class.
    response = getattr(exc, "response", None)
    if not isinstance(response, httpx.Response):
        response = None
    if response is None:
        return HTTPException(status_code=503, detail=fallback)
    code = None
    message = None
    try:
        body = response.json()
        if isinstance(body, dict):
            code = body.get("code")
            message = body.get("msg") or body.get("message")
    except ValueError:
        pass
    if isinstance(code, (int, str)) and isinstance(message, str) and message:
        return HTTPException(
            status_code=502,
            detail=f"SSI từ chối xác thực ({code}): {message[:180]}",
        )
    return HTTPException(
        status_code=502,
        detail=f"SSI từ chối xác thực (HTTP {response.status_code})",
    )


def _ssi_mapping() -> SsiApiCredentialMapping:
    settings = Settings()
    override_key = settings.ssi_api_key_field or None
    override_secret = settings.ssi_api_secret_field or None
    if not override_key and not override_secret:
        return SsiApiCredentialMapping.documented_contract()
    try:
        return SsiApiCredentialMapping.from_environment(override_key, override_secret)
    except SsiContractError:
        raise


Vault = InMemoryCredentialVault | SqlAlchemyCredentialVault


def _global_fcdata_credentials() -> SsiCredentials | None:
    """Read system-wide FCData credentials; never expose them to a user vault."""
    settings = Settings()
    # An explicitly provided process environment value (including an empty
    # value in tests/CI) must override the repository .env fallback.
    names = {
        "SSI_FCDATA_CONSUMER_ID",
        "SSI_FCDATA_CONSUMER_SECRET",
        "SSI_FCDATA_PUBLIC_KEY",
        "SSI_FCDATA_PRIVATE_KEY",
        "SSI_FCDATA_API_KEY",
        "SSI_FCDATA_API_SECRET",
    }
    env_profile_present = any(name in os.environ for name in names)

    def configured(name: str, fallback: str) -> str:
        if env_profile_present:
            return os.environ.get(name, "").strip()
        return fallback.strip()

    values = [
        configured(name, value)
        for name, value in (
            ("SSI_FCDATA_CONSUMER_ID", settings.ssi_fcdata_consumer_id),
            ("SSI_FCDATA_CONSUMER_SECRET", settings.ssi_fcdata_consumer_secret),
            ("SSI_FCDATA_PUBLIC_KEY", settings.ssi_fcdata_public_key),
            ("SSI_FCDATA_PRIVATE_KEY", settings.ssi_fcdata_private_key),
        )
    ]
    if not any(values):
        return None
    if not all(values):
        raise SsiContractError("system FCData credentials are incomplete")
    api_key = configured("SSI_FCDATA_API_KEY", settings.ssi_fcdata_api_key) or values[0]
    api_secret = configured("SSI_FCDATA_API_SECRET", settings.ssi_fcdata_api_secret) or values[1]
    if not api_key or not api_secret:
        raise SsiContractError("system FCData API credentials are incomplete")
    return SsiCredentials(*values, api_key=api_key, api_secret=api_secret)


# Keep fixture-mode credentials/session metadata alive across HTTP requests.
# The production path uses SqlAlchemyCredentialVault; this singleton is only
# an in-process development fallback and still stores encrypted values.
_memory_vault: InMemoryCredentialVault | None = None
_memory_vault_key: str | None = None


def request_vault() -> Iterator[Vault]:
    global _memory_vault, _memory_vault_key
    key = get_settings().credential_encryption_key or os.getenv("CREDENTIAL_ENCRYPTION_KEY")
    # Storage mode is explicit: a local DATABASE_URL must not unexpectedly
    # switch fixture/demo requests to a database that is not migrated yet.
    database_mode = os.getenv("CREDENTIAL_STORAGE_MODE", "memory").lower() == "database"
    if key and os.getenv("DATABASE_URL") and database_mode:
        db_iterator = get_db()
        db = next(db_iterator)
        try:
            yield SqlAlchemyCredentialVault(db, CredentialCipher(key))
        finally:
            next(db_iterator, None)
        return
    if _memory_vault is None or _memory_vault_key != key:
        _memory_vault = (
            InMemoryCredentialVault(CredentialCipher(key)) if key else InMemoryCredentialVault()
        )
        _memory_vault_key = key
    yield _memory_vault


class CredentialRequest(BaseModel):
    api_key: SecretStr | None = None
    api_secret: SecretStr | None = None
    private_key: SecretStr = Field(min_length=1)
    consumer_id: SecretStr | None = None
    consumer_secret: SecretStr | None = None
    public_key: SecretStr = Field(min_length=1)

    def to_credentials(self) -> SsiCredentials:
        api_key = self.api_key.get_secret_value() if self.api_key else None
        api_secret = self.api_secret.get_secret_value() if self.api_secret else None
        consumer_id = self.consumer_id.get_secret_value() if self.consumer_id else api_key
        consumer_secret = (
            self.consumer_secret.get_secret_value() if self.consumer_secret else api_secret
        )
        public_key = self.public_key.get_secret_value()
        if not api_key and not consumer_id:
            raise ValueError("api_key or consumer_id is required")
        if not api_secret and not consumer_secret:
            raise ValueError("api_secret or consumer_secret is required")
        return SsiCredentials(
            consumer_id or "",
            consumer_secret or "",
            public_key,
            self.private_key.get_secret_value(),
            api_key,
            api_secret,
        )


class CredentialStatus(BaseModel):
    service: ProviderService
    configured: bool
    fingerprint: str | None = None
    created_at: datetime | None = None
    encryption_configured: bool


class TradingSessionResponse(BaseModel):
    session_id: str
    status: str
    expires_at: datetime
    attempts_remaining: int


class OtpRequest(BaseModel):
    otp: SecretStr = Field(min_length=4, max_length=8)


def _user_id(value: str | None) -> str:
    return value or "demo-user"


@router.put("/credentials/{service}", response_model=CredentialStatus)
def save_credentials(
    vault: Annotated[Vault, Depends(request_vault)],
    service: ProviderService,
    request: CredentialRequest,
    x_user_id: str | None = Header(default=None),
) -> CredentialStatus:
    if service is ProviderService.FCDATA:
        raise HTTPException(status_code=403, detail="FCData credentials are managed by the system")
    try:
        stored = vault.save(_user_id(x_user_id), service, request.to_credentials())
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Configure CREDENTIAL_ENCRYPTION_KEY on the server before storing credentials",
        ) from exc
    return CredentialStatus(
        service=service,
        configured=True,
        fingerprint=stored.fingerprint,
        created_at=stored.created_at,
        encryption_configured=True,
    )


@router.get("/credentials/{service}", response_model=CredentialStatus)
def credential_status(
    vault: Annotated[Vault, Depends(request_vault)],
    service: ProviderService,
    x_user_id: str | None = Header(default=None),
) -> CredentialStatus:
    if service is ProviderService.FCDATA:
        try:
            configured = _global_fcdata_credentials() is not None
        except SsiContractError:
            configured = False
        return CredentialStatus(service=service, configured=configured, encryption_configured=True)
    stored = vault.status(_user_id(x_user_id), service)
    return CredentialStatus(
        service=service,
        configured=stored is not None,
        fingerprint=stored.fingerprint if stored else None,
        created_at=stored.created_at if stored else None,
        encryption_configured=bool(
            get_settings().credential_encryption_key or os.getenv("CREDENTIAL_ENCRYPTION_KEY")
        ),
    )


@router.delete("/credentials/{service}", status_code=204)
def revoke_credentials(
    vault: Annotated[Vault, Depends(request_vault)],
    service: ProviderService,
    x_user_id: str | None = Header(default=None),
) -> Response:
    if service is ProviderService.FCDATA:
        raise HTTPException(status_code=403, detail="FCData credentials are managed by the system")
    vault.revoke(_user_id(x_user_id), service)
    return Response(status_code=204)


@router.get("/live-status")
def live_status(
    vault: Annotated[Vault, Depends(request_vault)],
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    """Explain live readiness without exposing credentials or tokens."""
    user_id = _user_id(x_user_id)
    mapping_configured = True
    mapping_error: str | None = None
    try:
        _ssi_mapping()
    except SsiContractError as exc:
        mapping_configured = False
        mapping_error = str(exc)
    live_enabled = get_settings().ssi_live_enabled
    try:
        fcdata_configured = _global_fcdata_credentials() is not None
    except SsiContractError as exc:
        fcdata_configured = False
        mapping_error = str(exc)
    trading_configured = vault.status(user_id, ProviderService.TRADING) is not None
    return {
        "live_enabled": live_enabled,
        "mapping_configured": mapping_configured,
        "mapping_error": mapping_error,
        "fcdata_configured": fcdata_configured,
        "trading_configured": trading_configured,
        "ready_for_fcdata": live_enabled and mapping_configured and fcdata_configured,
        "ready_for_trading": live_enabled and mapping_configured and trading_configured,
    }


@router.post("/trading/sessions", response_model=TradingSessionResponse)
async def start_trading_session(
    vault: Annotated[Vault, Depends(request_vault)],
    x_user_id: str | None = Header(default=None),
) -> TradingSessionResponse:
    user_id = _user_id(x_user_id)
    try:
        session = vault.start_trading_session(user_id)
        if get_settings().ssi_live_enabled:
            configured = vault.get(user_id, ProviderService.TRADING)
            if configured is None:
                raise LookupError("trading credentials are not configured")
            mapping = _ssi_mapping()
            challenge = await SsiAuthClient().request_otp(configured[1], mapping=mapping)
            transaction_id = extract_optional_otp_transaction_id(challenge)
            if transaction_id is not None:
                session = vault.set_otp_transaction(session.id, user_id, transaction_id)
    except (LookupError, RuntimeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (SsiContractError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="SSI OTP challenge failed") from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="SSI OTP challenge failed") from exc
    return TradingSessionResponse(
        session_id=session.id,
        status=session.status,
        expires_at=session.expires_at,
        attempts_remaining=5,
    )


@router.post("/fcdata/sessions", response_model=TradingSessionResponse)
async def start_fcdata_session(
    vault: Annotated[Vault, Depends(request_vault)],
    x_user_id: str | None = Header(default=None),
) -> TradingSessionResponse:
    """Issue a short-lived server-side FCData token session."""
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI live mode is disabled")
    user_id = _user_id(x_user_id)
    try:
        configured = _global_fcdata_credentials()
        if configured is None:
            raise LookupError("system FCData credentials are not configured")
        session = vault.start_fcdata_session(
            user_id, system_fingerprint=credential_fingerprint(configured)
        )
        mapping = _ssi_mapping()
        payload = await SsiAuthClient().issue_token(configured, mapping=mapping)
        access_token, refresh_token = extract_token_response(payload)
        session = vault.authenticate_session(
            session.id,
            user_id,
            access_token,
            refresh_token,
            expires_at=extract_token_expiry(payload),
        )
    except LookupError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise _ssi_auth_error(exc, "SSI FCData authentication failed") from exc
    return TradingSessionResponse(
        session_id=session.id,
        status=session.status,
        expires_at=session.expires_at,
        attempts_remaining=0,
    )


@router.post("/trading/sessions/{session_id}/otp", response_model=TradingSessionResponse)
async def verify_otp(
    vault: Annotated[Vault, Depends(request_vault)],
    session_id: str,
    request: OtpRequest,
    x_user_id: str | None = Header(default=None),
) -> TradingSessionResponse:
    user_id = _user_id(x_user_id)
    clean_otp = request.otp.get_secret_value()
    try:
        session = vault.verify_otp(session_id, user_id, clean_otp)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if get_settings().ssi_live_enabled:
        configured = vault.get(user_id, ProviderService.TRADING)
        if configured is None:
            raise HTTPException(status_code=409, detail="trading credentials are not configured")
        try:
            mapping = _ssi_mapping()
            token_payload = await SsiAuthClient().issue_token(
                configured[1],
                mapping=mapping,
                otp=clean_otp,
                transaction_id=session.otp_transaction_id,
            )
            access_token, refresh_token = extract_token_response(token_payload)
            expires_at = extract_token_expiry(token_payload)
            session = vault.authenticate_session(
                session_id,
                user_id,
                access_token,
                refresh_token,
                expires_at=expires_at,
            )
        except (SsiContractError, LookupError, ValueError) as exc:
            raise HTTPException(status_code=503, detail="SSI authentication failed") from exc
        except Exception as exc:
            raise _ssi_auth_error(exc, "SSI authentication failed") from exc
    return TradingSessionResponse(
        session_id=session.id,
        status=session.status,
        expires_at=session.expires_at,
        attempts_remaining=max(0, 5 - session.otp_attempts),
    )


@router.post("/trading/sessions/{session_id}/refresh", response_model=TradingSessionResponse)
async def refresh_trading_session(
    vault: Annotated[Vault, Depends(request_vault)],
    session_id: str,
    x_user_id: str | None = Header(default=None),
) -> TradingSessionResponse:
    """Refresh an authenticated SSI session without exposing either token."""
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI live mode is disabled")
    user_id = _user_id(x_user_id)
    refresh_token = vault.refresh_token(session_id, user_id, ProviderService.TRADING)
    if refresh_token is None:
        raise HTTPException(status_code=401, detail="authenticated Trading session is required")
    try:
        token_payload = await SsiAuthClient().refresh_token(refresh_token)
        access_token, new_refresh_token = extract_token_response(token_payload)
        expires_at = extract_token_expiry(token_payload)
        session = vault.authenticate_session(
            session_id,
            user_id,
            access_token,
            new_refresh_token or refresh_token,
            expires_at=expires_at,
            allow_expired=True,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail="SSI session refresh failed") from exc
    return TradingSessionResponse(
        session_id=session.id,
        status=session.status,
        expires_at=session.expires_at,
        attempts_remaining=max(0, 5 - session.otp_attempts),
    )
