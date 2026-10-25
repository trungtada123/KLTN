"""Capability-scoped durable conversation endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.contexts.query.application.conversation_history import (
    ConversationNotFound,
    TurnInProgress,
    conversation_summary,
    create_conversation,
    delete_conversation,
    get_conversation_detail,
    list_conversations,
    owner_hash,
)
from app.db.session import get_db


def history_cache_policy(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "X-Conversation-Key"


router = APIRouter(
    prefix="/conversations",
    tags=["conversations"],
    dependencies=[Depends(history_cache_policy)],
)


class CreateConversationRequest(BaseModel):
    title: str | None = Field(default=None, max_length=160)


def _capability_hash(value: str | None) -> str:
    try:
        return owner_hash(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("")
def get_conversations(
    x_conversation_key: Annotated[str | None, Header()] = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, object]:
    capability_hash = _capability_hash(x_conversation_key)
    conversations, total = list_conversations(db, capability_hash, offset=offset, limit=limit)
    return {
        "conversations": [conversation_summary(row) for row in conversations],
        "offset": offset,
        "limit": limit,
        "total": total,
        "has_more": offset + len(conversations) < total,
    }


@router.post("")
def post_conversation(
    request: CreateConversationRequest | None = None,
    x_conversation_key: Annotated[str | None, Header()] = None,
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, object]:
    capability_hash = _capability_hash(x_conversation_key)
    conversation = create_conversation(
        db,
        capability_hash,
        request.title if request is not None else None,
    )
    return conversation_summary(conversation)


@router.get("/{conversation_id}")
def get_conversation(
    conversation_id: str,
    x_conversation_key: Annotated[str | None, Header()] = None,
    turns_offset: int | None = Query(default=None, ge=0),
    turns_limit: int | None = Query(default=None, ge=1, le=500),
    offset: int | None = Query(default=None, ge=0, deprecated=True),
    limit: int | None = Query(default=None, ge=1, le=500, deprecated=True),
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, object]:
    capability_hash = _capability_hash(x_conversation_key)
    effective_offset = turns_offset if turns_offset is not None else offset
    effective_limit = turns_limit if turns_limit is not None else limit or 200
    try:
        return get_conversation_detail(
            db,
            capability_hash,
            conversation_id,
            offset=effective_offset,
            limit=effective_limit,
        )
    except ConversationNotFound as exc:
        raise HTTPException(status_code=404, detail="Không tìm thấy cuộc trò chuyện.") from exc


@router.delete("/{conversation_id}")
def remove_conversation(
    conversation_id: str,
    x_conversation_key: Annotated[str | None, Header()] = None,
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, bool]:
    capability_hash = _capability_hash(x_conversation_key)
    try:
        delete_conversation(db, capability_hash, conversation_id)
    except ConversationNotFound as exc:
        raise HTTPException(status_code=404, detail="conversation not found") from exc
    except TurnInProgress as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"deleted": True}
