"""Server-issued browser identity for private portfolio resources.

The signed cookie carries an unguessable browser actor. SSI credentials and
tokens stay in the existing owner-scoped vault. Public market data keeps its
separate connection policy.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException, Request, Response

from app.core.config import get_settings, split_csv

SESSION_COOKIE = "astrofi_private_session"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_DEVELOPMENT_ENVS = {"development", "test", "local"}


@dataclass(frozen=True, slots=True)
class BrowserIdentity:
    actor_id: str
    expires_at: int


@lru_cache(maxsize=1)
def _development_secret() -> bytes:
    return secrets.token_bytes(32)


def _signing_secret() -> bytes:
    settings = get_settings()
    configured = settings.identity_session_secret.get_secret_value()
    if configured:
        if len(configured.encode("utf-8")) < 32:
            raise HTTPException(
                status_code=503, detail="Identity session signing is not configured"
            )
        return configured.encode("utf-8")
    if settings.app_env.lower() in _DEVELOPMENT_ENVS:
        return _development_secret()
    raise HTTPException(status_code=503, detail="Identity session signing is not configured")


def validate_private_origin(request: Request) -> None:
    """Reject cross-site browser writes before creating or using a session."""
    if request.method in _SAFE_METHODS:
        return
    settings = get_settings()
    origin = request.headers.get("origin")
    allowed = set(split_csv(settings.cors_origins))
    allowed.add(settings.frontend_origin.rstrip("/"))
    allowed.add(str(request.base_url).rstrip("/"))
    if origin is not None and origin.rstrip("/") not in allowed:
        raise HTTPException(status_code=403, detail="Private request origin is not allowed")
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        raise HTTPException(status_code=403, detail="Private request origin is not allowed")


def _encode_identity(identity: BrowserIdentity) -> str:
    payload = json.dumps(
        {"sub": identity.actor_id, "exp": identity.expires_at},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("ascii")
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=")
    signature = hmac.new(_signing_secret(), encoded, hashlib.sha256).hexdigest()
    return encoded.decode("ascii") + "." + signature


@contextmanager
def _session_store():
    """Keep issued sessions durable and make logout effective across workers."""
    path = Path(get_settings().identity_session_store)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path, timeout=5) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS browser_sessions ("
                "token_hash TEXT PRIMARY KEY, actor_id TEXT NOT NULL, expires_at INTEGER NOT NULL)"
            )
            yield db
    except (OSError, sqlite3.Error) as exc:
        raise HTTPException(
            status_code=503, detail="Private session storage is unavailable"
        ) from exc


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def read_identity(request: Request) -> BrowserIdentity | None:
    if get_settings().account_auth_enabled:
        from app.core.account_identity import read_account_session

        account = read_account_session(request)
        if account is None:
            return None
        return BrowserIdentity(account.user_id, int(account.expires_at.timestamp()))

    token = request.cookies.get(SESSION_COOKIE)
    if not token or len(token) > 512:
        return None
    try:
        encoded, signature = token.split(".", 1)
        expected = hmac.new(_signing_secret(), encoded.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return None
        decoded = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        payload = json.loads(decoded)
        actor_id = str(UUID(payload["sub"]))
        expires_at = payload["exp"]
        if not isinstance(expires_at, int) or isinstance(expires_at, bool):
            return None
        if expires_at <= int(time.time()):
            return None
        with _session_store() as db:
            issued = db.execute(
                "SELECT actor_id, expires_at FROM browser_sessions WHERE token_hash = ?",
                (_token_hash(token),),
            ).fetchone()
        if issued != (actor_id, expires_at):
            return None
        return BrowserIdentity(actor_id, expires_at)
    except (KeyError, ValueError, TypeError, UnicodeError):
        return None


def get_private_user(request: Request) -> str:
    """Resolve the private resource owner without trusting a claimed user ID."""
    validate_private_origin(request)
    settings = get_settings()
    if not settings.account_auth_enabled and not settings.portfolio_private_auth_enabled:
        if settings.app_env.lower() not in _DEVELOPMENT_ENVS:
            raise HTTPException(status_code=503, detail="Private identity is required")
        return request.headers.get("x-user-id") or "demo-user"
    identity = read_identity(request)
    if identity is None:
        message = (
            "Đăng nhập Astro Fi để mở Danh mục."
            if settings.account_auth_enabled
            else "Open a private Astro Fi session first"
        )
        raise HTTPException(status_code=401, detail=message)
    return identity.actor_id


def open_identity(request: Request, response: Response) -> BrowserIdentity:
    validate_private_origin(request)
    identity = read_identity(request)
    if get_settings().account_auth_enabled:
        if identity is None:
            raise HTTPException(status_code=401, detail="Đăng nhập Astro Fi để mở Danh mục.")
        return identity

    if identity is None:
        identity = BrowserIdentity(
            str(uuid4()), int(time.time()) + get_settings().identity_session_seconds
        )
    token = _encode_identity(identity)
    with _session_store() as db:
        db.execute("DELETE FROM browser_sessions WHERE expires_at <= ?", (int(time.time()),))
        db.execute(
            "INSERT OR IGNORE INTO browser_sessions (token_hash, actor_id, expires_at) "
            "VALUES (?, ?, ?)",
            (_token_hash(token), identity.actor_id, identity.expires_at),
        )
    secure = (
        request.url.scheme == "https" or get_settings().app_env.lower() not in _DEVELOPMENT_ENVS
    )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max(0, identity.expires_at - int(time.time())),
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/api/v1",
    )
    return identity


def revoke_identity(request: Request) -> BrowserIdentity | None:
    validate_private_origin(request)
    if get_settings().account_auth_enabled:
        return None

    identity = read_identity(request)
    token = request.cookies.get(SESSION_COOKIE)
    if identity is not None and token is not None:
        with _session_store() as db:
            db.execute("DELETE FROM browser_sessions WHERE token_hash = ?", (_token_hash(token),))
    return identity


def identity_payload(identity: BrowserIdentity) -> dict[str, str]:
    return {
        "actor_id": identity.actor_id,
        "expires_at": datetime.fromtimestamp(identity.expires_at, tz=UTC).isoformat(),
        "kind": "browser_session",
    }


def private_response_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    vary = {part.strip().lower() for part in response.headers.get("Vary", "").split(",")}
    if "cookie" not in vary:
        response.headers.add_vary_header("Cookie")
