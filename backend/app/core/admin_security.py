"""Separate operator authentication. X-User-ID and browser roles grant no privileges."""

import base64
import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.config import get_settings, split_csv
from app.db.models import AdminAuditRecord, AdminSessionRecord
from app.db.session import get_db

COOKIE = "finagent_admin"
COOKIE_PATH = "/api/v1/admin"
Database = Annotated[Session, Depends(get_db)]


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def hash_password(password: str) -> str:
    if not 14 <= len(password) <= 256:
        raise ValueError("Use a password of 14–256 characters.")
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=3, maxmem=67108864)
    return "scrypt-v1$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(derived).decode()


def verify_password(password: str, encoded: str) -> bool:
    try:
        version, salt, expected = encoded.split("$")
        if version != "scrypt-v1" or len(password) > 256:
            return False
        salt_bytes = base64.b64decode(salt, validate=True)
        expected_bytes = base64.b64decode(expected, validate=True)
        if len(salt_bytes) != 16 or len(expected_bytes) != 64:
            return False
        actual = hashlib.scrypt(
            password.encode(), salt=salt_bytes, n=32768, r=8, p=3, maxmem=67108864
        )
        return hmac.compare_digest(actual, expected_bytes)
    except (ValueError, TypeError):
        return False


def configured() -> bool:
    settings = get_settings()
    return settings.admin_enabled and settings.admin_password_hash.get_secret_value().startswith(
        "scrypt-v1$"
    )


def auth_version() -> str:
    settings = get_settings()
    return digest(settings.admin_username + ":" + settings.admin_password_hash.get_secret_value())


def check_origin(request: Request) -> None:
    settings = get_settings()
    origin = request.headers.get("origin", "")
    if origin not in split_csv(settings.admin_origins):
        raise HTTPException(403, "Nguồn yêu cầu quản trị không được phép.")
    if not settings.admin_cookie_secure and urlsplit(origin).hostname not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        raise HTTPException(403, "Quản trị từ xa yêu cầu cookie Secure và HTTPS.")


def audit(
    db: Session,
    action: str,
    outcome: str,
    *,
    actor: str | None = None,
    targets: list[str] | None = None,
) -> None:
    db.add(
        AdminAuditRecord(
            created_at=datetime.now(UTC),
            actor=actor,
            action=action,
            outcome=outcome,
            targets=targets or [],
        )
    )


def require_admin(request: Request, db: Database) -> AdminSessionRecord:
    if not configured():
        raise HTTPException(503, "Khu quản trị chưa được cấu hình bởi người vận hành.")
    token = request.cookies.get(COOKIE, "")
    if len(token) != 43:
        raise HTTPException(401, "Cần đăng nhập quản trị.")
    session = db.get(AdminSessionRecord, digest(token))
    now = datetime.now(UTC)
    settings = get_settings()
    if (
        session is None
        or not hmac.compare_digest(session.auth_version, auth_version())
        or utc(session.expires_at) <= now
        or utc(session.last_seen_at) + timedelta(minutes=settings.admin_idle_minutes) <= now
    ):
        raise HTTPException(401, "Phiên quản trị đã hết hạn; hãy đăng nhập lại.")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        check_origin(request)
        if not hmac.compare_digest(
            request.headers.get("x-admin-csrf", "").encode(), session.csrf_token.encode()
        ):
            raise HTTPException(403, "Yêu cầu quản trị thiếu xác minh CSRF.")
    # GET polling is not user activity. Only explicit actions extend idle expiry.
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        session.last_seen_at = now
        db.flush()
    return session


Admin = Annotated[AdminSessionRecord, Depends(require_admin)]


class AdminBodyLimitMiddleware:
    """Bound authentication/action JSON before parsing, including chunked requests."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or not scope.get("path", "").startswith("/api/v1/admin")
            or scope.get("method") not in {"POST", "PUT", "PATCH"}
        ):
            return await self.app(scope, receive, send)
        from starlette.responses import JSONResponse

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > 8192:
                response = JSONResponse(
                    {"detail": "Yêu cầu quản trị quá lớn."},
                    status_code=413,
                    headers={"Cache-Control": "no-store"},
                )
                return await response(scope, receive, send)
            if not message.get("more_body", False):
                break
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)
