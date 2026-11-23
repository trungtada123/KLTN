"""Read private AI envelopes only through their durable conversation owner.

The aq_ namespace must never fall back to the public trace cache/repository.
Capabilities are validated and hashed before lookup; the raw key is not stored.
"""

from copy import deepcopy

from app.contexts.query.application.conversation_history import ConversationOwner
from app.db.models import ConversationRecord, ConversationTurnRecord
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

OWNED_TRACE_PREFIX = "aq_"
OWNED_TRACE_HEADERS = {"Cache-Control": "private, no-store", "Vary": "Cookie, X-Conversation-Key"}
_RESOLVED_STATUSES = ("success", "partial", "error")


def _not_found() -> HTTPException:
    # Same result for malformed/missing capabilities, wrong owners and unknown IDs.
    return HTTPException(status_code=404, detail="trace not found", headers=OWNED_TRACE_HEADERS)


def owned_query_trace(
    db: Session, trace_id: str, key: str | None, account_id: str | None = None
) -> dict[str, object]:
    """Load a resolved aq_ envelope by owner-scoped conversation join or raise 404."""
    if not trace_id.startswith(OWNED_TRACE_PREFIX):
        raise _not_found()
    try:
        owner = ConversationOwner.from_credentials(key, account_id)
    except ValueError:
        raise _not_found() from None
    turns = db.scalars(
        select(ConversationTurnRecord)
        .join(ConversationRecord, ConversationRecord.id == ConversationTurnRecord.conversation_id)
        .where(
            *owner.conditions(),
            ConversationTurnRecord.status.in_(_RESOLVED_STATUSES),
            ConversationTurnRecord.response["trace_id"].as_string() == trace_id,
        )
        .limit(2)
    ).all()
    if len(turns) != 1:
        raise _not_found()
    result = turns[0].response
    if (
        not isinstance(result, dict)
        or result.get("trace_id") != trace_id
        or result.get("owner_scoped") is not True
    ):
        raise _not_found()
    return deepcopy(result)
