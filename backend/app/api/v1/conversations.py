"""Durable account and guest conversation endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.v1.conversation_access import (
    PRIVATE_QUERY_HEADERS,
    PrivateConversationRoute,
    request_conversation_owner,
)
from app.contexts.query.application.conversation_history import (
    ConversationNotFound,
    ConversationOwner,
    TurnInProgress,
    conversation_summary,
    create_conversation,
    delete_conversation,
    get_conversation_detail,
    list_conversations,
)
from app.db.session import get_db


def history_cache_policy(response: Response) -> None:
    response.headers.update(PRIVATE_QUERY_HEADERS)


router = APIRouter(
    prefix="/conversations",
    tags=["conversations"],
    route_class=PrivateConversationRoute,
    dependencies=[Depends(history_cache_policy)],
)


class CreateConversationRequest(BaseModel):
    title: str | None = Field(default=None, max_length=160)


Database = Annotated[Session, Depends(get_db)]


def _conversation_owner(
    request: Request,
    db: Database,
    x_conversation_key: Annotated[str | None, Header()] = None,
) -> ConversationOwner:
    try:
        return request_conversation_owner(request, x_conversation_key, db)
    except ValueError as exc:
        raise HTTPException(400, str(exc), headers=PRIVATE_QUERY_HEADERS) from exc


Owner = Annotated[ConversationOwner, Depends(_conversation_owner)]


@router.get("")
def get_conversations(
    owner: Owner,
    db: Database,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
) -> dict[str, object]:
    conversations, total = list_conversations(db, owner, offset=offset, limit=limit)
    return {
        "conversations": [conversation_summary(row) for row in conversations],
        "offset": offset,
        "limit": limit,
        "total": total,
        "has_more": offset + len(conversations) < total,
    }


@router.post("")
def post_conversation(
    owner: Owner,
    db: Database,
    request: CreateConversationRequest | None = None,
) -> dict[str, object]:
    conversation = create_conversation(
        db,
        owner,
        request.title if request is not None else None,
    )
    return conversation_summary(conversation)


@router.get("/{conversation_id}")
def get_conversation(
    conversation_id: str,
    owner: Owner,
    db: Database,
    turns_offset: int | None = Query(default=None, ge=0),
    turns_limit: int | None = Query(default=None, ge=1, le=500),
    offset: int | None = Query(default=None, ge=0, deprecated=True),
    limit: int | None = Query(default=None, ge=1, le=500, deprecated=True),
) -> dict[str, object]:
    effective_offset = turns_offset if turns_offset is not None else offset
    effective_limit = turns_limit if turns_limit is not None else limit or 200
    try:
        return get_conversation_detail(
            db,
            owner,
            conversation_id,
            offset=effective_offset,
            limit=effective_limit,
        )
    except ConversationNotFound as exc:
        raise HTTPException(
            404, "Không tìm thấy cuộc trò chuyện.", headers=PRIVATE_QUERY_HEADERS,
        ) from exc


@router.delete("/{conversation_id}")
def remove_conversation(
    conversation_id: str,
    owner: Owner,
    db: Database,
) -> dict[str, bool]:
    try:
        delete_conversation(db, owner, conversation_id)
    except ConversationNotFound as exc:
        raise HTTPException(404, "conversation not found", headers=PRIVATE_QUERY_HEADERS) from exc
    except TurnInProgress as exc:
        raise HTTPException(409, str(exc), headers=PRIVATE_QUERY_HEADERS) from exc
    return {"deleted": True}
