"""Resolve a conversation owner from a server session or a guest capability."""

from fastapi import HTTPException, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.contexts.query.application.conversation_history import ConversationOwner
from app.contexts.query.infrastructure.owned_query_traces import OWNED_TRACE_HEADERS
from app.core.account_identity import ACCOUNT_COOKIE, account_user_id
from app.core.session_identity import validate_private_origin

PRIVATE_QUERY_HEADERS = OWNED_TRACE_HEADERS


class PrivateConversationRoute(APIRoute):
    """Keep private responses uncached even when FastAPI rejects the input."""

    always_private = True

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def guarded(request: Request):
            private = (
                self.always_private
                or ACCOUNT_COOKIE in request.cookies
                or "x-conversation-key" in request.headers
                or request.path_params.get("trace_id", "").startswith("aq_")
            )
            try:
                response = await handler(request)
            except RequestValidationError as exc:
                if not private:
                    raise
                if ACCOUNT_COOKIE in request.cookies:
                    # Validation errors may otherwise include submitted chat text.
                    response = JSONResponse({"detail": "Thông tin gửi lên chưa hợp lệ."}, 422)
                else:
                    response = await request_validation_exception_handler(request, exc)
            except HTTPException as exc:
                if not private:
                    raise
                response = await http_exception_handler(request, exc)
            except SQLAlchemyError:
                if not private:
                    raise
                response = JSONResponse({"detail": "Kho hội thoại chưa sẵn sàng."}, 503)
            if private:
                suffix = ", no-transform" if "no-transform" in response.headers.get(
                    "cache-control", ""
                ) else ""
                response.headers["Cache-Control"] = PRIVATE_QUERY_HEADERS["Cache-Control"] + suffix
                vary = ["Cookie", "X-Conversation-Key"]
                vary.extend(
                    value.strip() for value in response.headers.get("vary", "").split(",")
                    if value.strip()
                    and value.strip().lower() not in {"cookie", "x-conversation-key"}
                )
                response.headers["Vary"] = ", ".join(vary)
            return response

        return guarded


class ConditionalPrivateConversationRoute(PrivateConversationRoute):
    """Leave stateless public queries and legacy public traces unchanged."""

    always_private = False


def ensure_account_session(request: Request | None, db: Session, user_id: str | None) -> None:
    """Do not release a private result after its login session was revoked."""
    if user_id is not None and (
        request is None or account_user_id(request, db, refresh=True) != user_id
    ):
        raise HTTPException(401, "Phiên đăng nhập đã hết hạn.", headers=PRIVATE_QUERY_HEADERS)


def request_conversation_owner(
    request: Request | None, key: str | None, db: Session
) -> ConversationOwner:
    """Prefer the authenticated account, even if a browser sends a guest key."""
    user_id = account_user_id(request, db) if request is not None else None
    if request is not None and user_id is not None:
        try:
            validate_private_origin(request)
        except HTTPException as exc:
            exc.headers = {**PRIVATE_QUERY_HEADERS, **(exc.headers or {})}
            raise
    return ConversationOwner.from_credentials(key, user_id)
