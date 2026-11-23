"""Account-authenticated consent and removal for Telegram links."""

import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.contexts.identity.application.telegram_link import (
    CHALLENGE_PATTERN,
    CODE_ALPHABET,
    CODE_LENGTH,
    TelegramAlreadyLinked,
    TelegramLinkProofInvalid,
    complete_link,
    has_telegram_link,
    unlink_telegram,
)
from app.core.account_identity import read_account_session
from app.core.config import get_settings
from app.core.session_identity import private_response_headers, validate_private_origin
from app.db.session import get_db


class _TelegramAccountRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def guarded(request: Request):
            try:
                response = await handler(request)
            except RequestValidationError:
                # FastAPI's default body can contain the confirmation code.
                response = JSONResponse({"detail": "Thông tin liên kết chưa hợp lệ."}, 422)
            except HTTPException as exc:
                response = JSONResponse({"detail": exc.detail}, exc.status_code, exc.headers)
            except SQLAlchemyError:
                response = JSONResponse({"detail": "Dịch vụ liên kết Telegram chưa sẵn sàng."}, 503)
            private_response_headers(response)
            return response

        return guarded


router = APIRouter(prefix="/account/telegram", tags=["accounts"], route_class=_TelegramAccountRoute)
Database = Annotated[Session, Depends(get_db)]
_CODE = re.compile(rf"[{CODE_ALPHABET}]{{{CODE_LENGTH}}}")


class TelegramLinkProof(BaseModel):
    model_config = ConfigDict(extra="forbid")
    challenge: str = Field(pattern=CHALLENGE_PATTERN)
    code: SecretStr = Field(min_length=1, max_length=32)


class TelegramLinkStatus(BaseModel):
    linked: bool


def _owner(request: Request, db: Session) -> str:
    if not get_settings().account_auth_enabled:
        raise HTTPException(404, "Chức năng tài khoản chưa bật.")
    validate_private_origin(request)
    account = read_account_session(request, db, refresh=True)
    if account is None:
        raise HTTPException(401, "Đăng nhập Astro Fi để quản lý liên kết Telegram.")
    if request.method in {"POST", "DELETE"} and request.headers.get("X-AstroFi-Expected-Account") != account.user_id:
        raise HTTPException(409, "Phiên đăng nhập đã thay đổi. Tải lại trang rồi xác nhận lại.")
    return account.user_id


@router.get("", response_model=TelegramLinkStatus)
def link_status(request: Request, db: Database) -> TelegramLinkStatus:
    return TelegramLinkStatus(linked=has_telegram_link(db, _owner(request, db)))


@router.post("", response_model=TelegramLinkStatus)
def confirm_link(proof: TelegramLinkProof, request: Request, db: Database) -> TelegramLinkStatus:
    owner = _owner(request, db)
    code = proof.code.get_secret_value().strip().upper()
    if _CODE.fullmatch(code) is None:
        raise HTTPException(422, "Mã xác nhận chưa hợp lệ.")
    try:
        complete_link(db, owner, proof.challenge, code)
    except TelegramLinkProofInvalid as exc:
        raise HTTPException(410, "Mã liên kết không còn dùng được. Mở chat riêng với bot để lấy mã mới.") from exc
    except TelegramAlreadyLinked as exc:
        raise HTTPException(409, "Đã có liên kết Telegram. Hủy liên kết cũ trước khi tạo liên kết mới.") from exc
    return TelegramLinkStatus(linked=True)


@router.delete("", status_code=204)
def remove_link(request: Request, db: Database) -> Response:
    unlink_telegram(db, _owner(request, db))
    return Response(status_code=204)
