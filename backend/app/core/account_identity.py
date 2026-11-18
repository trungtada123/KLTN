"""Resolve a server-issued Astro Fi account session."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import AccountLoginRecord, AccountSessionRecord, UserRecord
from app.db.session import _session_factory

ACCOUNT_COOKIE = "astrofi_account_session"
ACCOUNT_COOKIE_PATH = "/api/v1"
_TOKEN = re.compile(r"[a-zA-Z0-9_-]{43}")


def token_digest(token: str) -> str | None:
    if not _TOKEN.fullmatch(token):
        return None
    return sha256(token.encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class AccountSession:
    user_id: str
    username: str
    display_name: str
    expires_at: datetime


def _lookup(db: Session, digest: str) -> AccountSession | None:
    row = db.execute(
        select(
            UserRecord.id,
            AccountLoginRecord.username,
            UserRecord.display_name,
            AccountSessionRecord.expires_at,
        )
        .join(AccountLoginRecord, AccountLoginRecord.user_id == UserRecord.id)
        .join(AccountSessionRecord, AccountSessionRecord.user_id == AccountLoginRecord.user_id)
        .where(
            AccountSessionRecord.token_hash == digest,
            AccountSessionRecord.expires_at > datetime.now(UTC),
            UserRecord.status == "active",
        )
    ).one_or_none()
    if row is None:
        return None
    expiry = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
    return AccountSession(row.id, row.username, row.display_name, expiry)


def read_account_session(
    request: Request,
    db: Session | None = None,
    *,
    refresh: bool = False,
) -> AccountSession | None:
    settings = get_settings()
    if not settings.account_auth_enabled:
        return None
    digest = token_digest(request.cookies.get(ACCOUNT_COOKIE, ""))
    if digest is None:
        return None
    if not refresh and hasattr(request.state, "astrofi_account_session"):
        return request.state.astrofi_account_session
    if db is not None:
        session = _lookup(db, digest)
    else:
        with _session_factory(settings.database_url)() as session_db:
            session = _lookup(session_db, digest)
    request.state.astrofi_account_session = session
    return session


def account_user_id(
    request: Request,
    db: Session | None = None,
    *,
    refresh: bool = False,
) -> str | None:
    session = read_account_session(request, db, refresh=refresh)
    return session.user_id if session is not None else None
