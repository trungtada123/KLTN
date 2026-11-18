"""Username registration and server-side Astro Fi account sessions."""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.account_identity import (
    ACCOUNT_COOKIE,
    ACCOUNT_COOKIE_PATH,
    read_account_session,
    token_digest,
)
from app.core.config import Settings, get_settings
from app.core.session_identity import validate_private_origin
from app.db.models import (
    AccountLoginRecord,
    AccountRateRecord,
    AccountSessionRecord,
    UserRecord,
    new_id,
)
from app.db.session import get_db


class _AuthRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def guarded(request: Request):
            try:
                response = await handler(request)
            except RequestValidationError:
                # The default validation envelope can echo password inputs.
                response = JSONResponse({"detail": "Thông tin gửi lên chưa hợp lệ."}, 422)
            except HTTPException as exc:
                response = JSONResponse({"detail": exc.detail}, exc.status_code, exc.headers)
            except SQLAlchemyError:
                response = JSONResponse({"detail": "Dịch vụ tài khoản chưa sẵn sàng."}, 503)
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["Vary"] = "Cookie"
            return response

        return guarded


router = APIRouter(prefix="/auth", tags=["accounts"], route_class=_AuthRoute)
Database = Annotated[Session, Depends(get_db)]
_hasher = PasswordHasher()
_USERNAME = re.compile(r"[a-z0-9_.-]{3,40}")
_BAD_LOGIN = "Tên đăng nhập hoặc mật khẩu không đúng."


class LoginForm(BaseModel):
    username: str = Field(max_length=100)
    password: SecretStr = Field(min_length=1, max_length=128)

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        canonical = value.strip().lower()
        if not _USERNAME.fullmatch(canonical):
            raise ValueError("Tên đăng nhập chưa hợp lệ")
        return canonical


class RegisterForm(LoginForm):
    password: SecretStr = Field(min_length=12, max_length=128)
    password_confirmation: SecretStr = Field(min_length=12, max_length=128)

    @model_validator(mode="after")
    def matching_passwords(self):
        if self.password.get_secret_value() != self.password_confirmation.get_secret_value():
            raise ValueError("Hai mật khẩu chưa khớp")
        return self


class ChangePasswordForm(BaseModel):
    current_password: SecretStr = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=12, max_length=128)
    password_confirmation: SecretStr = Field(min_length=12, max_length=128)

    @model_validator(mode="after")
    def matching_passwords(self):
        if self.password.get_secret_value() != self.password_confirmation.get_secret_value():
            raise ValueError("Hai mật khẩu chưa khớp")
        return self


def _enabled(request: Request) -> Settings:
    settings = get_settings()
    if not settings.account_auth_enabled:
        raise HTTPException(404, "Chức năng tài khoản chưa bật.")
    validate_private_origin(request)
    return settings


def _limit(db: Session, request: Request, action: str, owner: str | None = None) -> None:
    # Durable limits shared by workers and retained across restarts.
    now = int(time.time())
    window = 900
    expiry = datetime.fromtimestamp((now // window + 1) * window, UTC)
    client = request.client.host if request.client else "unknown"
    quotas = [(f"ip:{client}", 50 if action == "login" else 18)]
    if owner is not None:
        quotas.append((f"owner:{owner}", 10 if action == "login" else 4))
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    db.execute(delete(AccountRateRecord).where(AccountRateRecord.expires_at <= datetime.now(UTC)))
    for scope, maximum in quotas:
        key = hashlib.sha256(f"{action}:{now // window}:{scope}".encode()).hexdigest()
        statement = insert(AccountRateRecord).values(key=key, attempts=1, expires_at=expiry)
        attempts = db.scalar(
            statement.on_conflict_do_update(
                index_elements=[AccountRateRecord.key],
                set_={"attempts": AccountRateRecord.attempts + 1},
            ).returning(AccountRateRecord.attempts)
        )
        if attempts is not None and attempts > maximum:
            db.commit()
            raise HTTPException(
                429,
                "Bạn đã thử quá nhiều lần. Vui lòng thử lại sau.",
                {"Retry-After": str(int(expiry.timestamp()) - now)},
            )
    db.commit()


def _login_row(db: Session, username: str):
    return db.execute(
        select(UserRecord, AccountLoginRecord)
        .join(AccountLoginRecord, AccountLoginRecord.user_id == UserRecord.id)
        .where(AccountLoginRecord.username == username, UserRecord.status == "active")
    ).one_or_none()


def _secure_cookie(request: Request, settings: Settings) -> bool:
    return request.url.scheme == "https" or settings.app_env.lower() not in {
        "test",
        "local",
        "development",
    }


def _delete_cookie(request: Request, response: Response, settings: Settings) -> None:
    response.delete_cookie(
        ACCOUNT_COOKIE,
        path=ACCOUNT_COOKIE_PATH,
        httponly=True,
        secure=_secure_cookie(request, settings),
        samesite="lax",
    )


def _create_session(db: Session, request: Request, settings: Settings, user_id: str) -> str:
    """Stage a fresh login in the caller's transaction before setting any cookie."""
    now = datetime.now(UTC)
    db.execute(delete(AccountSessionRecord).where(AccountSessionRecord.expires_at <= now))
    old_digest = token_digest(request.cookies.get(ACCOUNT_COOKIE, ""))
    if old_digest is not None:
        db.execute(
            delete(AccountSessionRecord).where(AccountSessionRecord.token_hash == old_digest)
        )
    token = secrets.token_urlsafe(32)
    digest = token_digest(token)
    assert digest is not None
    db.add(
        AccountSessionRecord(
            token_hash=digest,
            user_id=user_id,
            expires_at=now + timedelta(seconds=settings.account_session_seconds),
        )
    )
    return token


def _set_cookie(request: Request, response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        ACCOUNT_COOKIE,
        token,
        path=ACCOUNT_COOKIE_PATH,
        httponly=True,
        secure=_secure_cookie(request, settings),
        samesite="lax",
        max_age=settings.account_session_seconds,
    )


def _session_payload(user: UserRecord, username: str) -> dict:
    return {
        "enabled": True,
        "user": {
            "id": user.id,
            "username": username,
            "display_name": user.display_name,
        },
    }


@router.get("/session")
def current_session(request: Request, db: Database) -> dict:
    session = read_account_session(request, db)
    return {
        "enabled": get_settings().account_auth_enabled,
        "user": {
            "id": session.user_id,
            "username": session.username,
            "display_name": session.display_name,
        }
        if session is not None
        else None,
    }


@router.post("/register", status_code=201)
def register(form: RegisterForm, request: Request, response: Response, db: Database) -> dict:
    settings = _enabled(request)
    _limit(db, request, "register", form.username)
    user = UserRecord(
        id=new_id(),
        email=None,
        display_name=form.username,
        created_at=datetime.now(UTC),
    )
    try:
        db.add(user)
        db.flush()
        db.add(
            AccountLoginRecord(
                user_id=user.id,
                username=form.username,
                password_hash=_hasher.hash(form.password.get_secret_value()),
            )
        )
        db.flush()
        token = _create_session(db, request, settings, user.id)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Tên đăng nhập đã được sử dụng. Bạn chọn tên khác nhé.") from None
    _set_cookie(request, response, settings, token)
    return {
        **_session_payload(user, form.username),
        "message": "Đã tạo tài khoản và đăng nhập Astro Fi.",
        "username": form.username,
    }


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return _hasher.hash(secrets.token_urlsafe(32))


def _valid_password(stored_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerificationError, ValueError):
        return False


@router.post("/login")
def login(form: LoginForm, request: Request, response: Response, db: Database) -> dict:
    settings = _enabled(request)
    _limit(db, request, "login", form.username)
    row = _login_row(db, form.username)
    stored_hash = row[1].password_hash if row else _dummy_hash()
    password = form.password.get_secret_value()
    if not _valid_password(stored_hash, password) or row is None:
        raise HTTPException(401, _BAD_LOGIN)
    user, credentials = row
    # Serialize with password changes and reject a hash replaced after verification.
    locked = db.scalar(
        update(AccountLoginRecord)
        .where(
            AccountLoginRecord.user_id == user.id,
            AccountLoginRecord.password_hash == stored_hash,
        )
        .values(
            password_hash=_hasher.hash(password)
            if _hasher.check_needs_rehash(stored_hash)
            else credentials.password_hash
        )
        .returning(AccountLoginRecord.user_id)
    )
    if locked is None:
        raise HTTPException(401, _BAD_LOGIN)
    token = _create_session(db, request, settings, user.id)
    db.commit()
    _set_cookie(request, response, settings, token)
    return _session_payload(user, credentials.username)


@router.post("/logout", status_code=204)
def logout(request: Request, db: Database) -> Response:
    settings = _enabled(request)
    digest = token_digest(request.cookies.get(ACCOUNT_COOKIE, ""))
    if digest is not None:
        db.execute(delete(AccountSessionRecord).where(AccountSessionRecord.token_hash == digest))
        db.commit()
    response = Response(status_code=204)
    _delete_cookie(request, response, settings)
    return response


@router.post("/change-password")
def change_password(
    form: ChangePasswordForm,
    request: Request,
    response: Response,
    db: Database,
) -> dict:
    settings = _enabled(request)
    account = read_account_session(request, db)
    if account is None:
        raise HTTPException(401, "Đăng nhập Astro Fi để đổi mật khẩu.")
    _limit(db, request, "change_password", account.user_id)
    login_record = db.get(AccountLoginRecord, account.user_id)
    if login_record is None:
        raise HTTPException(401, "Phiên đăng nhập không còn hiệu lực.")
    stored_hash = login_record.password_hash
    if not _valid_password(stored_hash, form.current_password.get_secret_value()):
        raise HTTPException(400, "Mật khẩu hiện tại chưa đúng.")
    if read_account_session(request, db, refresh=True) is None:
        raise HTTPException(401, "Phiên đăng nhập không còn hiệu lực.")
    changed = db.scalar(
        update(AccountLoginRecord)
        .where(
            AccountLoginRecord.user_id == account.user_id,
            AccountLoginRecord.password_hash == stored_hash,
        )
        .values(password_hash=_hasher.hash(form.password.get_secret_value()))
        .returning(
            AccountLoginRecord.user_id,
        )
    )
    if changed is None:
        raise HTTPException(409, "Mật khẩu đã thay đổi. Bạn đăng nhập lại nhé.")
    db.execute(delete(AccountSessionRecord).where(AccountSessionRecord.user_id == account.user_id))
    db.commit()
    _delete_cookie(request, response, settings)
    return {"message": "Đã đổi mật khẩu. Bạn đăng nhập lại bằng mật khẩu mới nhé."}
