"""Actual SQLite owner lookup and HTTP privacy boundary; no provider calls."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from app.api.v1 import traces
from app.contexts.query.application.conversation_history import owner_hash
from app.contexts.query.infrastructure.owned_query_traces import owned_query_trace
from app.contexts.query.infrastructure.trace_repository import persist_result
from app.db.models import Base, ConversationRecord, ConversationTurnRecord
from app.db.session import get_db
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

OWNER = "owner_a_" + "a" * 40
OTHER = "owner_b_" + "b" * 40
TRACE = "aq_private_trace"


def envelope(trace_id=TRACE, **changes):
    return {
        "trace_id": trace_id, "owner_scoped": True, "status": "partial",
        "answer": "PRIVATE_FINANCIAL_ANSWER", "dataset_snapshot_id": "owner_mixed",
        "claims": [{"statement": "PRIVATE_CITATION", "evidence": [{"quote": "PRIVATE_PDF"}]}],
        "warnings": [],
        "query_plan": {"original_question": "PRIVATE_ORIGINAL_QUESTION",
                       "sql": "SELECT PRIVATE_SQL_REQUEST"},
        "sections": [{"service": "financial", "answer": "PRIVATE_SECTION"}],
        **changes,
    }


def seed(db, *, owner=OWNER, trace_id=TRACE, status="partial", response=None):
    conversation_id, turn_id = str(uuid4()), str(uuid4())
    db.add(ConversationRecord(id=conversation_id, owner_hash=owner_hash(owner), title="Private"))
    db.flush()
    db.add(ConversationTurnRecord(
        id=turn_id, client_turn_id=turn_id, conversation_id=conversation_id,
        question="PRIVATE_ORIGINAL_QUESTION", resolved_question="PRIVATE_RESOLVED_QUESTION",
        status=status, started_at=datetime.now(UTC),
        finished_at=datetime.now(UTC) if status not in {"accepted", "running"} else None,
        response=response if response is not None else envelope(trace_id),
        request_context={}, request_options={},
    ))
    db.commit()
    return conversation_id, turn_id


@pytest.fixture
def store():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        seed(db)
        seed(db, owner=OTHER, trace_id="aq_other_owner")
    yield engine
    engine.dispose()


@pytest.fixture
def client(store):
    app = FastAPI()
    app.include_router(traces.router, prefix="/api/v1")

    def sessions():
        with Session(store) as db:
            yield db

    app.dependency_overrides[get_db] = sessions
    with TestClient(app) as client:
        yield client


def test_sqlite_lookup_returns_only_owner_payload_and_does_not_mutate_stored_json(store):
    with Session(store) as db:
        result = owned_query_trace(db, TRACE, OWNER)
        assert result == envelope()
        result["query_plan"]["sql"] = "changed"
        stored_plan = owned_query_trace(db, TRACE, OWNER)["query_plan"]
        assert stored_plan["sql"] == "SELECT PRIVATE_SQL_REQUEST"
        assert owned_query_trace(db, "aq_other_owner", OTHER)["trace_id"] == "aq_other_owner"


@pytest.mark.parametrize("status", ["success", "partial", "error"])
def test_terminal_responses_are_owned_even_when_a_section_failed(store, status):
    with Session(store) as db:
        seed(db, trace_id="aq_terminal", status=status)
        assert owned_query_trace(db, "aq_terminal", OWNER)["owner_scoped"] is True


@pytest.mark.parametrize("key", [None, "", "bad-key", OTHER])
def test_missing_malformed_and_wrong_capabilities_all_get_same_404(store, key):
    with Session(store) as db, pytest.raises(HTTPException) as error:
        owned_query_trace(db, TRACE, key)
    assert error.value.status_code == 404
    assert error.value.detail == "trace not found"
    assert error.value.headers["Cache-Control"] == "private, no-store"


@pytest.mark.parametrize("status", ["accepted", "running", "cancelled"])
def test_nonresolved_or_cancelled_turn_never_exposes_a_stale_payload(store, status):
    with Session(store) as db:
        seed(db, trace_id="aq_unfinished", status=status)
        with pytest.raises(HTTPException) as error:
            owned_query_trace(db, "aq_unfinished", OWNER)
        assert error.value.status_code == 404


@pytest.mark.parametrize("flag", [False, None, "true", 1])
def test_missing_or_nonboolean_owner_flag_is_not_treated_as_private_envelope(store, flag):
    with Session(store) as db:
        payload = envelope("aq_flag", owner_scoped=flag)
        if flag is None:
            payload.pop("owner_scoped")
        seed(db, trace_id="aq_flag", response=payload)
        with pytest.raises(HTTPException):
            owned_query_trace(db, "aq_flag", OWNER)


@pytest.mark.parametrize("kind", ["traces", "evidence"])
def test_private_routes_return_owned_evidence_and_cache_headers(client, kind):
    response = client.get(f"/api/v1/{kind}/{TRACE}", headers={"X-Conversation-Key": OWNER})
    assert response.status_code == 200, response.text
    assert "PRIVATE_CITATION" in response.text and "PRIVATE_PDF" in response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["vary"] == "Cookie, X-Conversation-Key"
    if kind == "traces":
        assert response.json()["answer"] == "PRIVATE_FINANCIAL_ANSWER"


@pytest.mark.parametrize("kind", ["traces", "evidence"])
@pytest.mark.parametrize("key", [None, "malformed", OTHER])
def test_denied_private_trace_never_falls_back_to_public_sources(client, monkeypatch, kind, key):
    def public_access(*_args, **_kwargs):
        raise AssertionError("Private namespace must never access public trace cache or repository")

    monkeypatch.setattr(traces.service, "trace", public_access)
    monkeypatch.setattr(traces, "load_result", public_access)
    response = client.get(
        f"/api/v1/{kind}/{TRACE}", headers={"X-Conversation-Key": key} if key else {}
    )
    assert response.status_code == 404
    assert "PRIVATE_" not in response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["vary"] == "Cookie, X-Conversation-Key"


@pytest.mark.parametrize("kind", ["traces", "evidence"])
def test_unknown_private_id_does_not_use_public_cache_even_for_correct_owner(
    client, monkeypatch, kind
):
    monkeypatch.setattr(traces.service, "trace", lambda _id: envelope("aq_missing"))
    response = client.get(
        f"/api/v1/{kind}/aq_missing", headers={"X-Conversation-Key": OWNER}
    )
    assert response.status_code == 404


@pytest.mark.parametrize("kind", ["traces", "evidence"])
def test_private_database_failure_keeps_no_store_headers_and_does_not_try_public_fallback(
    client, monkeypatch, kind
):
    def unavailable(*_args):
        raise SQLAlchemyError("database unavailable")

    monkeypatch.setattr(traces, "owned_query_trace", unavailable)
    monkeypatch.setattr(traces.service, "trace", lambda _id: envelope())
    response = client.get(f"/api/v1/{kind}/{TRACE}", headers={"X-Conversation-Key": OWNER})
    assert response.status_code == 503
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["vary"] == "Cookie, X-Conversation-Key"
    assert "PRIVATE_" not in response.text


@pytest.mark.parametrize("kind", ["traces", "evidence"])
def test_legacy_public_cache_stays_readable_without_capability(client, monkeypatch, kind):
    public = envelope("tr_legacy", owner_scoped=False, answer="Public answer", claims=[])
    monkeypatch.setattr(traces.service, "trace", lambda _id: public)
    response = client.get(f"/api/v1/{kind}/tr_legacy")
    assert response.status_code == 200
    assert response.json()["trace_id"] == "tr_legacy"


def test_legacy_public_database_result_stays_readable_without_capability(
    client, store, monkeypatch
):
    monkeypatch.setattr(traces.service, "trace", lambda _id: None)
    monkeypatch.setenv("QUERY_TRACE_MODE", "database")
    with Session(store) as db:
        persist_result(db, result={
            "trace_id": "tr_persisted", "status": "success", "answer": "Public DB answer",
            "claims": [], "warnings": [], "dataset_snapshot_id": "",
        }, question="Public question", user_id=None, as_of=None)
    response = client.get("/api/v1/traces/tr_persisted")
    assert response.status_code == 200, response.text
    assert response.json()["answer"] == "Public DB answer"
