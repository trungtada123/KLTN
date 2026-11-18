from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.conversation_access import (
    PRIVATE_QUERY_HEADERS,
    PrivateConversationRoute,
    ensure_account_session,
    request_conversation_owner,
)
from app.contexts.query.application.conversation_history import (
    ConversationNotFound,
    ConversationOwner,
    ensure_owned_conversation,
)
from app.db.models import ConversationTurnRecord
from app.db.session import get_db
from app.integrations.financial_reports import FinancialReports, ReportError

PRIVATE_HEADERS = PRIVATE_QUERY_HEADERS
Database = Annotated[Session, Depends(get_db)]


def _owner(
    request: Request,
    response: Response,
    db: Database,
    x_conversation_key: Annotated[str | None, Header()] = None,
) -> ConversationOwner:
    response.headers.update(PRIVATE_HEADERS)
    try:
        return request_conversation_owner(request, x_conversation_key, db)
    except ValueError:
        raise HTTPException(
            400, "FINANCIAL_REPORT_CAPABILITY_REQUIRED", headers=PRIVATE_HEADERS
        ) from None


def report_service(request: Request) -> FinancialReports:
    return request.app.state.financial_reports


Service = Annotated[FinancialReports, Depends(report_service)]
Owner = Annotated[ConversationOwner, Depends(_owner)]
Identity = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Correction = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1500)]


class Ask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: Identity | None = None
    question: Question
    previous_turn_id: Identity | None = None


class Clarify(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1, strict=True)
    option_id: Identity | None = None
    text: Correction | None = None

    @model_validator(mode="after")
    def exactly_one_choice(self):
        if (self.option_id is None) == (self.text is None):
            raise ValueError("Provide exactly one of option_id or text.")
        return self


router = APIRouter(
    prefix="/financial-reports", tags=["financial reports"], route_class=PrivateConversationRoute,
)


def _perform(method, *args):
    try:
        return method(*args)
    except ReportError as error:
        raise HTTPException(error.status, error.code, headers=PRIVATE_HEADERS) from None


def _perform_owned(request: Request, owner: ConversationOwner, db: Session, method, *args):
    result = _perform(method, *args)
    ensure_account_session(request, db, owner.user_id)
    return result


def conversation_report_owner(owner: str, conversation_id: str) -> str:
    return f"conversation:{conversation_id}:{owner}"


def _source_owner(
    owner: ConversationOwner,
    db: Session,
    conversation_id: UUID | None,
    revision: int | None,
) -> str:
    if conversation_id is None and revision is None:
        return owner.scope
    if conversation_id is None or revision is None:
        raise HTTPException(422, "FINANCIAL_REPORT_CONTEXT_REQUIRED", headers=PRIVATE_HEADERS)
    try:
        ensure_owned_conversation(db, owner, str(conversation_id))
    except ConversationNotFound:
        raise HTTPException(
            404, "FINANCIAL_REPORT_TURN_NOT_FOUND", headers=PRIVATE_HEADERS,
        ) from None
    return conversation_report_owner(owner.scope, str(conversation_id))


def _owned_old_source(service: FinancialReports, method, scoped_owner: str, db: Session,
                      conversation_id: UUID | None, turn_id: str, revision: int | None,
                      source_id: str | None = None):
    """Older chats stored citations but relied on process-local report turns."""
    try:
        arguments = (source_id,) if source_id is not None else ()
        return method(scoped_owner, turn_id, *arguments, revision)
    except ReportError as error:
        if error.code != "FINANCIAL_REPORT_TURN_NOT_FOUND" or conversation_id is None:
            raise
    general = ConversationTurnRecord.response
    responses = db.scalars(select(general).where(
        ConversationTurnRecord.conversation_id == str(conversation_id),
        general.is_not(None),
    ))
    for response in responses:
        if not isinstance(response, dict):
            continue
        for public in (response.get("financial"), *(section.get("financial")
                        for section in response.get("sections", ()) if isinstance(section, dict))):
            if (isinstance(public, dict) and public.get("turn_id") == turn_id
                    and public.get("revision") == revision):
                return service.legacy_source(public, source_id)
    raise ReportError(404, "FINANCIAL_REPORT_TURN_NOT_FOUND")


@router.get("")
def catalog(service: Service, owner: Owner, request: Request, db: Database) -> dict:
    result = _perform_owned(request, owner, db, service.catalog)
    if service.unified_chat_enabled:
        result["unified_chat_enabled"] = True
    return result


@router.post("/questions")
def ask(body: Ask, service: Service, owner: Owner, request: Request, db: Database) -> dict:
    ask_report = service.ask_with_ai if service.ai_dialogue_enabled else service.ask
    return _perform_owned(
        request, owner, db, ask_report,
        owner.scope, body.document_id, body.question, body.previous_turn_id,
    )


@router.get("/questions/{turn_id}")
def get_turn(
    turn_id: Identity, service: Service, owner: Owner, request: Request, db: Database,
) -> dict:
    return _perform_owned(request, owner, db, service.get_turn, owner.scope, turn_id)


@router.post("/questions/{turn_id}/clarify")
def clarify(
    turn_id: Identity, body: Clarify, service: Service, owner: Owner,
    request: Request, db: Database,
) -> dict:
    return _perform_owned(
        request, owner, db, service.clarify,
        owner.scope, turn_id, body.revision, body.option_id, body.text,
    )


@router.get("/questions/{turn_id}/sources/{source_id}")
def source(
    turn_id: Identity, source_id: Identity, service: Service, owner: Owner, db: Database,
    request: Request,
    conversation_id: UUID | None = None, revision: int | None = None,
) -> dict:
    scoped_owner = _source_owner(owner, db, conversation_id, revision)
    return _perform_owned(
        request, owner, db, _owned_old_source, service, service.source, scoped_owner, db,
        conversation_id, turn_id, revision, source_id,
    )


@router.get("/questions/{turn_id}/pdf", response_class=Response)
def pdf(
    turn_id: Identity, service: Service, owner: Owner, db: Database,
    request: Request,
    conversation_id: UUID | None = None, revision: int | None = None,
) -> Response:
    scoped_owner = _source_owner(owner, db, conversation_id, revision)
    data = _perform_owned(
        request, owner, db, _owned_old_source, service, service.pdf, scoped_owner, db,
        conversation_id, turn_id, revision,
    )
    return Response(
        data,
        media_type="application/pdf",
        headers={
            **PRIVATE_HEADERS,
            "Content-Disposition": "inline; filename=report.pdf",
            "X-Content-Type-Options": "nosniff",
        },
    )
