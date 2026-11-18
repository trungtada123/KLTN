import logging
import os
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, SecretStr
from sqlalchemy.exc import SQLAlchemyError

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
from app.core.session_identity import get_private_user, private_response_headers, read_identity
from app.db.session import get_db


class _ConnectionRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def guarded(request: Request):
            try:
                response = await handler(request)
            except RequestValidationError:
                # The default validation envelope can echo a malformed key or OTP.
                response = JSONResponse({"detail": "Thông tin kết nối chưa hợp lệ."}, 422)
            except HTTPException as exc:
                response = JSONResponse({"detail": exc.detail}, exc.status_code, exc.headers)
            except SQLAlchemyError:
                response = JSONResponse({"detail": "Kho lưu kết nối SSI chưa sẵn sàng."}, 503)
            private_response_headers(response)
            return response

        return guarded


router = APIRouter(
    prefix="/connections/ssi", tags=["ssi-connections"], route_class=_ConnectionRoute
)
logger = logging.getLogger(__name__)

_SSI_AUTH_HINTS = {
    "400104": "SSI không gửi được OTP. Kiểm tra Smart OTP/số điện thoại đã đăng ký rồi thử lại.",
    "401100": "Mã OTP không đúng hoặc đã hết hạn. Hãy yêu cầu mã mới và nhập lại.",
    "401105": "ApiKey hoặc ApiSecret không hợp lệ. Kiểm tra đúng cặp khóa SSI đang cấu hình.",
    "401114": "SSI đang chờ bạn phê duyệt yêu cầu đăng nhập trên ứng dụng.",
    "403102": "Tài khoản SSI chưa được bật sản phẩm FastConnect/Trading tương ứng.",
    "502100": "SSI chưa cung cấp dữ liệu CashPosition cho tài khoản này.",
    "502101": "SSI chưa cung cấp số dư tiền mặt cho tài khoản này.",
}


def _ssi_error_code(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    for key in ("code", "errorCode", "error_code", "statusCode"):
        value = body.get(key)
        if isinstance(value, (int, str)) and str(value).isascii() and str(value).isdecimal():
            return str(value)
    nested = body.get("data")
    if isinstance(nested, dict):
        for key in ("code", "errorCode", "error_code", "statusCode"):
            value = nested.get(key)
            if isinstance(value, (int, str)) and str(value).isascii() and str(value).isdecimal():
                return str(value)
    return None


def _ssi_auth_error(exc: Exception, fallback: str) -> HTTPException:
    """Expose approved SSI hints or HTTP status, never raw provider text."""
    # Read the response attribute defensively: HTTP client wrappers and test
    # doubles may expose the same contract without sharing the exact class.
    response = getattr(exc, "response", None)
    if not isinstance(response, httpx.Response):
        response = None
    if response is None:
        # Network/TLS errors have no HTTP response. Expose only the exception
        # class so operators can distinguish connectivity from SSI rejection;
        # never include URLs, headers, credentials, or token material.
        kind = type(exc).__name__
        logger.warning("SSI request failed before HTTP response: %s", kind)
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout)):
            return HTTPException(
                status_code=503,
                detail=(
                    f"{fallback}: không kết nối được máy chủ SSI. "
                    "Kiểm tra Internet/DNS hoặc thử lại sau."
                ),
            )
        return HTTPException(status_code=503, detail=f"{fallback} ({kind})")
    code = _ssi_error_code(response)
    if code:
        logger.warning("SSI authentication rejected: code=%s status=%s", code, response.status_code)
        hint = _SSI_AUTH_HINTS.get(code)
        if hint:
            return HTTPException(status_code=502, detail=f"SSI từ chối xác thực ({code}): {hint}")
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


def require_trading_vault(vault: Vault) -> None:
    if get_settings().account_auth_enabled and not isinstance(vault, SqlAlchemyCredentialVault):
        raise HTTPException(status_code=503, detail="Kho lưu kết nối SSI chưa được cấu hình.")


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
    api_key = configured("SSI_FCDATA_API_KEY", settings.ssi_fcdata_api_key)
    api_secret = configured("SSI_FCDATA_API_SECRET", settings.ssi_fcdata_api_secret)
    if settings.ssi_fcdata_protocol == "v2":
        if not any(values):
            return None
        if not all(values[:2]):
            raise SsiContractError("system FCData ConsumerID/ConsumerSecret are incomplete")
        return SsiCredentials(*values)
    if settings.ssi_fcdata_protocol != "v3":
        raise SsiContractError("unsupported SSI FCData protocol")
    if api_key or api_secret:
        if not api_key or not api_secret:
            raise SsiContractError("system FCData API Key/API Secret are incomplete")
        # The v3 token endpoint needs only the API pair. Public/private signing
        # keys and legacy Consumer* identifiers are not data-auth requirements.
        return SsiCredentials(*values, api_key=api_key, api_secret=api_secret)
    if not any(values):
        return None
    # Preserve existing complete legacy profiles, without mixing a partial
    # issued API pair with Consumer* values.
    if not all(values):
        raise SsiContractError("system FCData credentials are incomplete")
    return SsiCredentials(*values, api_key=values[0], api_secret=values[1])


def _system_trading_credentials() -> SsiCredentials | None:
    """Temporary Trading profile for the owner account during SSI integration.

    SSI uses the same apiKey/apiSecret pair to issue the Trading token; the
    account itself is selected after authentication through account/info.
    User-supplied Trading credentials remain supported by the vault and can be
    enabled later without changing the token flow.
    """
    if os.getenv("SSI_TRADING_USE_SYSTEM_CREDENTIALS", "true").lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return None
    settings = Settings()
    api_key = os.getenv("SSI_FCDATA_API_KEY", settings.ssi_fcdata_api_key).strip()
    api_secret = os.getenv("SSI_FCDATA_API_SECRET", settings.ssi_fcdata_api_secret).strip()
    consumer_id = os.getenv("SSI_FCDATA_CONSUMER_ID", settings.ssi_fcdata_consumer_id).strip()
    consumer_secret = os.getenv(
        "SSI_FCDATA_CONSUMER_SECRET", settings.ssi_fcdata_consumer_secret
    ).strip()
    # API-pair authentication (including OTP) does not require ConsumerID.
    # Keep any separately provisioned client identifier distinct from apiKey.
    if api_key or api_secret:
        if not api_key or not api_secret:
            return None
    else:
        api_key, api_secret = consumer_id, consumer_secret
        if not api_key or not api_secret:
            return None
    public_key = os.getenv("SSI_FCDATA_PUBLIC_KEY", settings.ssi_fcdata_public_key).strip()
    private_key = os.getenv("SSI_FCDATA_PRIVATE_KEY", settings.ssi_fcdata_private_key).strip()
    return SsiCredentials(
        consumer_id=consumer_id,
        consumer_secret=consumer_secret,
        public_key=public_key,
        private_key=private_key,
        api_key=api_key,
        api_secret=api_secret,
    )


def _ensure_system_trading_credentials(vault: Vault, user_id: str) -> bool:
    """Seed the development vault with system credentials when Trading is empty."""
    stored = vault.status(user_id, ProviderService.TRADING)
    settings = get_settings()
    if settings.account_auth_enabled or settings.portfolio_private_auth_enabled:
        return stored is not None
    credentials = _system_trading_credentials()
    if credentials is None:
        return stored is not None
    if stored is not None and stored.fingerprint == credential_fingerprint(credentials):
        return True
    try:
        vault.save(user_id, ProviderService.TRADING, credentials)
    except (RuntimeError, ValueError):
        return False
    return True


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
    database_mode = (
        os.getenv("CREDENTIAL_STORAGE_MODE", get_settings().credential_storage_mode).lower()
        == "database"
    )
    if key and get_settings().database_url and database_mode:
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
    private_key: SecretStr = SecretStr("")
    consumer_id: SecretStr | None = None
    consumer_secret: SecretStr | None = None
    public_key: SecretStr = SecretStr("")

    def to_credentials(self) -> SsiCredentials:
        api_key = self.api_key.get_secret_value() if self.api_key else None
        api_secret = self.api_secret.get_secret_value() if self.api_secret else None
        consumer_id = self.consumer_id.get_secret_value() if self.consumer_id else None
        consumer_secret = self.consumer_secret.get_secret_value() if self.consumer_secret else None
        if api_key or api_secret:
            if not api_key or not api_secret:
                raise ValueError("api_key and api_secret are required together")
        elif not consumer_id or not consumer_secret:
            raise ValueError("consumer_id and consumer_secret are required together")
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
    otp: SecretStr


def _user_id(value: str | None) -> str:
    return value or "demo-user"


@router.put("/credentials/{service}", response_model=CredentialStatus)
def save_credentials(
    http_request: Request,
    response: Response,
    vault: Annotated[Vault, Depends(request_vault)],
    service: ProviderService,
    request: CredentialRequest,
    x_user_id: str | None = Header(default=None),
) -> CredentialStatus:
    private_response_headers(response)
    if service is ProviderService.FCDATA:
        raise HTTPException(status_code=403, detail="FCData credentials are managed by the system")
    user_id = get_private_user(http_request)
    require_trading_vault(vault)
    try:
        configured = request.to_credentials()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Nhập đủ cặp khóa SSI.") from exc
    try:
        stored = vault.save(user_id, service, configured)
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
    http_request: Request,
    response: Response,
    vault: Annotated[Vault, Depends(request_vault)],
    service: ProviderService,
    x_user_id: str | None = Header(default=None),
) -> CredentialStatus:
    private_response_headers(response)
    if service is ProviderService.FCDATA:
        try:
            configured = _global_fcdata_credentials() is not None
        except SsiContractError:
            configured = False
        return CredentialStatus(service=service, configured=configured, encryption_configured=True)
    user_id = get_private_user(http_request)
    if service is ProviderService.TRADING:
        _ensure_system_trading_credentials(vault, user_id)
    stored = vault.status(user_id, service)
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
    http_request: Request,
    vault: Annotated[Vault, Depends(request_vault)],
    service: ProviderService,
    x_user_id: str | None = Header(default=None),
) -> Response:
    if service is ProviderService.FCDATA:
        raise HTTPException(status_code=403, detail="FCData credentials are managed by the system")
    user_id = get_private_user(http_request)
    require_trading_vault(vault)
    vault.revoke(user_id, service)
    response = Response(status_code=204)
    private_response_headers(response)
    return response


@router.get("/live-status")
def live_status(
    http_request: Request,
    response: Response,
    vault: Annotated[Vault, Depends(request_vault)],
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    """Explain live readiness without exposing credentials or tokens."""
    private_response_headers(response)
    settings = get_settings()
    identity = read_identity(http_request)
    user_id = identity.actor_id if identity is not None else None
    if not settings.account_auth_enabled and not settings.portfolio_private_auth_enabled:
        user_id = get_private_user(http_request)
    mapping_configured = True
    mapping_error: str | None = None
    try:
        _ssi_mapping()
    except SsiContractError as exc:
        mapping_configured = False
        mapping_error = str(exc)
    live_enabled = settings.ssi_live_enabled
    try:
        fcdata_configured = _global_fcdata_credentials() is not None
    except SsiContractError as exc:
        fcdata_configured = False
        mapping_error = str(exc)
    trading_configured = (
        _ensure_system_trading_credentials(vault, user_id) if user_id is not None else False
    )
    trading_configured_from_env = (
        trading_configured
        and not settings.account_auth_enabled
        and not settings.portfolio_private_auth_enabled
        and _system_trading_credentials() is not None
    )
    return {
        "live_enabled": live_enabled,
        "protocol": settings.ssi_fcdata_protocol,
        "market_data_requires_otp": False,
        "stream_requires_otp": settings.ssi_fcdata_protocol == "v3",
        "mapping_configured": mapping_configured,
        "mapping_error": mapping_error,
        "fcdata_configured": fcdata_configured,
        "trading_configured": trading_configured,
        "trading_configured_from_env": trading_configured_from_env,
        "private_session_required": user_id is None,
        "ready_for_fcdata": live_enabled and mapping_configured and fcdata_configured,
        "ready_for_trading": live_enabled and mapping_configured and trading_configured,
    }


@router.post("/trading/sessions", response_model=TradingSessionResponse)
async def start_trading_session(
    http_request: Request,
    response: Response,
    vault: Annotated[Vault, Depends(request_vault)],
    x_user_id: str | None = Header(default=None),
) -> TradingSessionResponse:
    private_response_headers(response)
    user_id = get_private_user(http_request)
    require_trading_vault(vault)
    try:
        _ensure_system_trading_credentials(vault, user_id)
        session = vault.start_trading_session(user_id)
        if get_settings().ssi_live_enabled:
            configured = vault.get(user_id, ProviderService.TRADING)
            if configured is None:
                raise LookupError("trading credentials are not configured")
            mapping = _ssi_mapping()
            try:
                # requestOtp is supported only for SSI profiles that use the
                # SMS/SmartOTP challenge flow.  Some Trading entitlements
                # intentionally omit this endpoint and accept the OTP on the
                # token request directly.  Do not discard the local session
                # in that case; verify_otp() will send the code without a
                # transactionId.
                challenge = await SsiAuthClient().request_otp(configured[1], mapping=mapping)
                transaction_id = extract_optional_otp_transaction_id(challenge)
                if transaction_id is not None:
                    session = vault.set_otp_transaction(session.id, user_id, transaction_id)
            except httpx.HTTPStatusError as exc:
                # A number of SSI accounts do not expose requestOtp.  Their
                # token endpoint still accepts {otp, transactionId?} and is
                # the supported path for SmartOTP.  Only treat 404/405 as an
                # unavailable optional endpoint; preserve real auth errors.
                if exc.response.status_code not in {404, 405}:
                    raise
                logger.warning(
                    "SSI requestOtp returned %s; continuing with direct OTP token flow",
                    exc.response.status_code,
                )
    except SsiContractError as exc:
        # Keep contract/configuration errors actionable while never exposing
        # credentials or the raw SSI response.
        raise HTTPException(status_code=502, detail=f"SSI OTP challenge failed: {exc}") from exc
    except (LookupError, RuntimeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"SSI OTP challenge failed: {exc}") from exc
    except Exception as exc:
        raise _ssi_auth_error(exc, "SSI OTP challenge failed") from exc
    return TradingSessionResponse(
        session_id=session.id,
        status=session.status,
        expires_at=session.expires_at,
        attempts_remaining=5,
    )


@router.get("/trading/session", response_model=TradingSessionResponse)
def restore_trading_session(
    http_request: Request,
    response: Response,
    vault: Annotated[Vault, Depends(request_vault)],
) -> TradingSessionResponse:
    """Find a usable, owner-scoped Trading session without issuing a challenge."""
    private_response_headers(response)
    user_id = get_private_user(http_request)
    require_trading_vault(vault)
    session_id = vault.latest_authenticated_session_id(user_id, ProviderService.TRADING)
    session = vault.session(session_id, user_id) if session_id else None
    if session is None or session.status != "authenticated":
        raise HTTPException(status_code=404, detail="Không có phiên SSI đang hoạt động.")
    return TradingSessionResponse(
        session_id=session.id,
        status=session.status,
        expires_at=session.expires_at,
        attempts_remaining=max(0, 5 - session.otp_attempts),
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
        if get_settings().ssi_fcdata_protocol == "v2":
            from app.contexts.market.infrastructure.ssi_v2_client import SsiV2FcDataClient

            payload = await SsiV2FcDataClient.issue_token(
                configured.consumer_id,
                configured.consumer_secret,
                base_url=get_settings().ssi_fcdata_base_url,
            )
        else:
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
    http_request: Request,
    response: Response,
    vault: Annotated[Vault, Depends(request_vault)],
    session_id: str,
    request: OtpRequest,
    x_user_id: str | None = Header(default=None),
) -> TradingSessionResponse:
    private_response_headers(response)
    user_id = get_private_user(http_request)
    require_trading_vault(vault)
    clean_otp = request.otp.get_secret_value()
    if not (4 <= len(clean_otp) <= 8 and clean_otp.isascii() and clean_otp.isdecimal()):
        raise HTTPException(status_code=422, detail="Mã OTP phải có từ 4 đến 8 chữ số.")
    try:
        session = vault.verify_otp(
            session_id,
            user_id,
            clean_otp,
            fixture_mode=not get_settings().ssi_live_enabled,
        )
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
            raise HTTPException(
                status_code=502, detail=f"SSI authentication failed: {exc}"
            ) from exc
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
    http_request: Request,
    response: Response,
    vault: Annotated[Vault, Depends(request_vault)],
    session_id: str,
    x_user_id: str | None = Header(default=None),
) -> TradingSessionResponse:
    """Refresh an authenticated SSI session without exposing either token."""
    private_response_headers(response)
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI live mode is disabled")
    user_id = get_private_user(http_request)
    require_trading_vault(vault)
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
    except (SsiContractError, LookupError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"SSI session refresh failed: {exc}") from exc
    except Exception as exc:
        raise _ssi_auth_error(exc, "SSI session refresh failed") from exc
    return TradingSessionResponse(
        session_id=session.id,
        status=session.status,
        expires_at=session.expires_at,
        attempts_remaining=max(0, 5 - session.otp_attempts),
    )
