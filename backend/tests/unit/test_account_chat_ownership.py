"""Use real account session records to check account, guest and source boundaries."""

import asyncio
import base64
import json
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.api.v1 import conversations, financial_reports, query, traces
from app.api.v1.credentials import request_vault
from app.contexts.query.application.conversation_history import ConversationOwner, owner_hash
from app.contexts.query.application.progress import report_progress
from app.core import account_identity, session_identity
from app.core.config import Settings
from app.db.models import (
    AccountLoginRecord,
    AccountSessionRecord,
    Base,
    ConversationRecord,
    ConversationTurnRecord,
    QueryTraceRecord,
    UserRecord,
)
from app.db.session import get_db
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from test_financial_reports import CELL, DOC, PNG
from test_financial_reports import demo as demo

GUEST_KEY = "g" * 64
SECOND_KEY = "h" * 64


@pytest.fixture
def account_chat(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    settings = Settings(
        account_auth_enabled=True,
        query_router_mode="legacy",
        ssi_live_enabled=False,
        llm_enabled=False,
        news_enabled=False,
        query_trace_mode="database",
    )
    for module in (query, account_identity, session_identity):
        monkeypatch.setattr(module, "get_settings", lambda: settings)

    app = FastAPI()
    for router in (conversations.router, query.router, traces.router, financial_reports.router):
        app.include_router(router, prefix="/api/v1")

    def sessions():
        with Session(engine, expire_on_commit=False) as db:
            yield db

    app.dependency_overrides[get_db] = sessions
    app.dependency_overrides[request_vault] = lambda: object()
    users = [str(uuid4()), str(uuid4())]
    headers = []
    with Session(engine) as db:
        for index, user_id in enumerate(users):
            db.add(
                UserRecord(
                    id=user_id,
                    email=None,
                    display_name=f"User {index}",
                    created_at=datetime.now(UTC),
                    status="active",
                )
            )
            db.flush()
            db.add(
                AccountLoginRecord(
                    user_id=user_id,
                    username=f"chat{index}",
                    password_hash="not-used-by-this-test",
                )
            )
            db.flush()
            for _browser in range(2):
                token = secrets.token_urlsafe(32)
                db.add(
                    AccountSessionRecord(
                        token_hash=account_identity.token_digest(token),
                        user_id=user_id,
                        expires_at=datetime.now(UTC) + timedelta(hours=1),
                    )
                )
                headers.append(
                    {
                        "Cookie": f"{account_identity.ACCOUNT_COOKIE}={token}",
                        "X-Conversation-Key": GUEST_KEY,
                    }
                )
        db.commit()

    async def compose(_request, result, _user_id, **_kwargs):
        return query.QueryResponse.model_validate(result).model_dump(mode="json", exclude_none=True)

    monkeypatch.setattr(query, "_compose_final_answer", compose)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client, engine, users, headers, settings
    engine.dispose()


def create(client, headers):
    response = client.post("/api/v1/conversations", headers=headers, json={})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def ask(client, conversation_id, headers, question="Giá đóng cửa FPT", **options):
    return client.post(
        "/api/v1/query",
        headers=headers,
        json={
            "question": question,
            "conversation_id": conversation_id,
            "client_turn_id": str(uuid4()),
            **options,
        },
    )


def test_account_history_is_shared_across_browsers_without_sharing_guest_capability(account_chat):
    client, engine, users, (a, a_other_browser, b, _), _settings = account_chat
    conversation = create(client, a)
    # This browser sends another guest key. The server account owns the history.
    a_other_browser = {**a_other_browser, "X-Conversation-Key": SECOND_KEY}
    response = client.get("/api/v1/conversations", headers=a_other_browser)
    assert response.json()["conversations"][0]["id"] == conversation
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["vary"] == "Cookie, X-Conversation-Key"
    assert (
        client.get(f"/api/v1/conversations/{conversation}", headers=a_other_browser).status_code
        == 200
    )

    for intruder in ({"X-Conversation-Key": GUEST_KEY}, {**b, "X-User-Id": users[0]}):
        assert client.get("/api/v1/conversations", headers=intruder).json()["total"] == 0
        assert (
            client.get(f"/api/v1/conversations/{conversation}", headers=intruder).status_code == 404
        )
        assert (
            client.delete(f"/api/v1/conversations/{conversation}", headers=intruder).status_code
            == 404
        )
        assert ask(client, conversation, intruder).status_code == 404

    with Session(engine) as db:
        row = db.get(ConversationRecord, conversation)
        assert row.user_id == users[0]
        assert row.owner_hash == ConversationOwner.from_credentials(None, users[0]).scope
        assert row.owner_hash != owner_hash(GUEST_KEY)
    assert (
        client.delete(f"/api/v1/conversations/{conversation}", headers=a_other_browser).status_code
        == 200
    )


def test_account_and_guest_histories_do_not_implicitly_import_or_claim_each_other(account_chat):
    client, _engine, users, (a, _, _, _), _settings = account_chat
    guest = {"X-Conversation-Key": GUEST_KEY}
    guest_conversation = create(client, guest)
    account_conversation = create(client, a)
    assert client.get("/api/v1/conversations", headers=a).json()["total"] == 1
    assert client.get("/api/v1/conversations", headers=guest).json()["total"] == 1
    assert client.get(f"/api/v1/conversations/{guest_conversation}", headers=a).status_code == 404
    assert (
        client.get(f"/api/v1/conversations/{account_conversation}", headers=guest).status_code
        == 404
    )
    # Neither the public channel nor a user header is an account credential.
    spoof = {"X-Conversation-Key": GUEST_KEY, "X-User-Id": users[0], "X-Channel": "web"}
    assert (
        client.get(f"/api/v1/conversations/{account_conversation}", headers=spoof).status_code
        == 404
    )
    assert ask(client, guest_conversation, guest).status_code == 200
    no_key = {"Cookie": a["Cookie"]}
    assert create(client, no_key)
    assert (
        client.post("/api/v1/query", headers=no_key, json={"question": "Giá FPT"}).status_code
        == 422
    )


@pytest.mark.parametrize("stream", [False, True])
def test_account_query_and_trace_aliases_never_publish_private_history(
    account_chat, monkeypatch, stream
):
    client, engine, _users, (a, a_other_browser, b, _), _settings = account_chat
    conversation = create(client, a)
    registered = []
    monkeypatch.setattr(query.service, "register_result", lambda result: registered.append(result))
    path = "/api/v1/query/stream" if stream else "/api/v1/query"
    response = client.post(
        path,
        headers=a,
        json={
            "question": "Giá đóng cửa FPT",
            "conversation_id": conversation,
            "client_turn_id": str(uuid4()),
        },
    )
    assert response.status_code == 200, response.text
    if stream:
        body = next(
            json.loads(part.split("data: ", 1)[1])
            for part in response.text.split("\n\n")
            if part.startswith("event: result")
        )
    else:
        body = response.json()
    assert body["trace_id"].startswith("aq_") and body["owner_scoped"] is True
    assert "private, no-store" in response.headers["cache-control"]
    assert registered == []
    with Session(engine) as db:
        assert db.scalar(select(QueryTraceRecord)) is None
        turn = db.get(ConversationTurnRecord, body["turn_id"])
        assert turn.response["trace_id"] == body["trace_id"]
    for prefix in ("", "/query"):
        for kind in ("traces", "evidence"):
            url = f"/api/v1{prefix}/{kind}/{body['trace_id']}"
            assert client.get(url, headers=a_other_browser).status_code == 200
            for intruder in (b, {"X-Conversation-Key": GUEST_KEY}, {}):
                denied = client.get(url, headers=intruder)
                assert denied.status_code == 404, denied.text
                assert denied.headers["cache-control"] == "private, no-store"


def test_account_sse_refuses_another_account_before_running_query(account_chat, monkeypatch):
    client, _engine, _users, (a, _, b, _), _settings = account_chat
    conversation = create(client, a)

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("Another account must not start processing")

    monkeypatch.setattr(query, "_execute_query", forbidden)
    response = client.post(
        "/api/v1/query/stream",
        headers=b,
        json={
            "question": "Giá FPT",
            "conversation_id": conversation,
            "client_turn_id": str(uuid4()),
        },
    )
    assert "event: error" in response.text
    assert "conversation not found" in response.text
    assert "event: result" not in response.text


def test_cookie_authenticated_mutations_check_origin(account_chat):
    client, _engine, _users, (a, _, _, _), _settings = account_chat
    assert (
        client.post(
            "/api/v1/conversations",
            headers={**a, "Origin": "https://attacker.example", "Sec-Fetch-Site": "cross-site"},
            json={},
        ).status_code
        == 403
    )


@pytest.mark.parametrize(
    "method,path,payload",
    [
        ("POST", "/api/v1/conversations", {"title": "PRIVATE_INPUT_" * 20}),
        ("GET", "/api/v1/conversations?limit=0", None),
        ("POST", "/api/v1/query", {"question": "PRIVATE_INPUT_" * 500}),
        ("POST", "/api/v1/query/stream", {"question": "PRIVATE_INPUT_" * 500}),
        ("POST", "/api/v1/financial-reports/questions", {"question": "PRIVATE_INPUT_" * 500}),
        ("POST", "/api/v1/financial-reports/questions/turn/clarify", {"revision": 0}),
        ("GET", "/api/v1/financial-reports/questions/bad!/pdf", None),
        ("GET", "/api/v1/financial-reports/questions/turn/sources/bad!", None),
    ],
)
def test_account_validation_errors_are_private_and_do_not_echo_chat_input(
    account_chat,
    method,
    path,
    payload,
):
    client, _engine, _users, (a, _, _, _), _settings = account_chat
    client.app.state.financial_reports = object()
    response = client.request(method, path, headers=a, json=payload)
    assert response.status_code == 422, response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["vary"] == "Cookie, X-Conversation-Key"
    assert "PRIVATE_INPUT" not in response.text


def test_guest_validation_error_shape_is_preserved_with_private_cache_headers(account_chat):
    client, _engine, _users, _headers, _settings = account_chat
    response = client.post(
        "/api/v1/conversations",
        headers={"X-Conversation-Key": GUEST_KEY},
        json={"title": "long" * 100},
    )
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)
    assert response.headers["cache-control"] == "private, no-store"


def test_account_history_storage_errors_keep_private_headers(account_chat, monkeypatch):
    client, _engine, _users, (a, _, _, _), _settings = account_chat

    def unavailable(*_args, **_kwargs):
        raise SQLAlchemyError("PRIVATE_DATABASE_DIAGNOSTIC")

    monkeypatch.setattr(conversations, "list_conversations", unavailable)
    response = client.get("/api/v1/conversations", headers=a)
    assert response.status_code == 503
    assert "PRIVATE_DATABASE_DIAGNOSTIC" not in response.text
    assert response.headers["cache-control"] == "private, no-store"


def test_ai_query_uses_the_same_account_scope_without_a_browser_capability(
    account_chat, monkeypatch
):
    client, _engine, users, (a, a_other_browser, b, _), settings = account_chat
    settings.query_router_mode = "ai"
    settings.market_query_engine = "text_to_sql"
    conversation = create(client, {"Cookie": a["Cookie"]})
    scopes = []

    async def owned_plan(_request, _vault, _db, _user_id, _reports, owner, *_args):
        scopes.append(owner)
        return query.QueryResponse(
            trace_id="aq_account_plan",
            status="success",
            answer="Account plan result",
            claims=[],
            warnings=[],
            dataset_snapshot_id="not_queried",
            owner_scoped=True,
        )

    monkeypatch.setattr(query, "_execute_owned_plan", owned_plan)
    response = ask(client, conversation, {"Cookie": a_other_browser["Cookie"]})
    assert response.status_code == 200, response.text
    scope = ConversationOwner.from_credentials(None, users[0]).scope
    assert scopes == [financial_reports.conversation_report_owner(scope, conversation)]
    assert ask(client, conversation, b).status_code == 404
    assert len(scopes) == 1
    url = "/api/v1/traces/aq_account_plan"
    assert client.get(url, headers=a_other_browser).status_code == 200
    assert client.delete(f"/api/v1/conversations/{conversation}", headers=a).status_code == 200
    assert client.get(url, headers=a_other_browser).status_code == 404


def test_revoked_account_cookie_cannot_reopen_private_history(account_chat):
    client, engine, _users, (a, a_other_browser, _b, _), _settings = account_chat
    conversation = create(client, a)
    with Session(engine) as db:
        token = a["Cookie"].split("=", 1)[1]
        db.delete(db.get(AccountSessionRecord, account_identity.token_digest(token)))
        db.commit()
    assert client.get(f"/api/v1/conversations/{conversation}", headers=a).status_code == 404
    assert ask(client, conversation, a).status_code == 404
    assert (
        client.get(f"/api/v1/conversations/{conversation}", headers=a_other_browser).status_code
        == 200
    )


def revoke(engine, header):
    with Session(engine) as db:
        token = header["Cookie"].split("=", 1)[1]
        db.delete(db.get(AccountSessionRecord, account_identity.token_digest(token)))
        db.commit()


@pytest.mark.parametrize("stream", [False, True])
def test_logout_during_query_does_not_release_the_completed_private_answer(
    account_chat,
    monkeypatch,
    stream,
):
    client, engine, _users, (a, _a_other_browser, _b, _), _settings = account_chat
    conversation = create(client, a)

    async def slow_result(_request, _vault, _db, _user_id, **_kwargs):
        revoke(engine, a)
        return query.QueryResponse(
            trace_id="tr_private_slow",
            status="success",
            answer="PRIVATE_COMPLETED_ANSWER",
            claims=[],
            warnings=[],
            dataset_snapshot_id="not_queried",
        )

    monkeypatch.setattr(query, "_execute_query", slow_result)
    path = "/api/v1/query/stream" if stream else "/api/v1/query"
    response = client.post(
        path,
        headers=a,
        json={
            "question": "Giá FPT",
            "conversation_id": conversation,
            "client_turn_id": str(uuid4()),
        },
    )
    assert "PRIVATE_COMPLETED_ANSWER" not in response.text
    assert "private, no-store" in response.headers["cache-control"]
    if stream:
        assert "event: error" in response.text and "event: result" not in response.text
    else:
        assert response.status_code == 401


def test_logout_stops_private_stream_progress_before_the_answer_is_ready(account_chat, monkeypatch):
    client, engine, _users, (a, _a_other_browser, _b, _), _settings = account_chat
    conversation = create(client, a)

    async def slow_result(_request, _vault, _db, _user_id, **_kwargs):
        revoke(engine, a)
        report_progress("private_step", "running", "PRIVATE_PROGRESS")
        await asyncio.sleep(0)
        return query.QueryResponse(
            trace_id="tr_private_slow",
            status="success",
            answer="PRIVATE_ANSWER",
            claims=[],
            warnings=[],
            dataset_snapshot_id="not_queried",
        )

    monkeypatch.setattr(query, "_execute_query", slow_result)
    response = client.post(
        "/api/v1/query/stream",
        headers=a,
        json={
            "question": "Giá FPT",
            "conversation_id": conversation,
            "client_turn_id": str(uuid4()),
        },
    )
    assert "event: error" in response.text
    assert "event: result" not in response.text
    assert "PRIVATE_PROGRESS" not in response.text
    assert "PRIVATE_ANSWER" not in response.text


@pytest.mark.parametrize("source_kind", ["source", "pdf"])
def test_logout_during_a_financial_source_render_does_not_release_image_or_pdf(
    account_chat,
    demo,
    monkeypatch,
    source_kind,
):
    client, engine, _users, (a, _a_other_browser, _b, _), _settings = account_chat
    demo_client, _worker, _report_settings, _ = demo
    reports = demo_client.app.state.financial_reports
    client.app.state.financial_reports = reports
    result = client.post(
        "/api/v1/financial-reports/questions",
        headers=a,
        json={
            "document_id": DOC,
            "question": "clear",
        },
    ).json()
    original = getattr(reports, source_kind)

    def slow_source(*args):
        source = original(*args)
        revoke(engine, a)
        return source

    monkeypatch.setattr(reports, source_kind, slow_source)
    tail = f"sources/{CELL}" if source_kind == "source" else "pdf"
    response = client.get(
        f"/api/v1/financial-reports/questions/{result['turn_id']}/{tail}",
        headers=a,
    )
    assert response.status_code == 401, response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert "png_base64" not in response.text
    assert b"%PDF" not in response.content


def test_financial_standalone_and_conversation_sources_follow_account_identity(account_chat, demo):
    client, _engine, _users, (a, a_other_browser, b, _), _settings = account_chat
    demo_client, _worker, report_settings, _ = demo
    report_settings.financial_reports_unified_chat_enabled = True
    client.app.state.financial_reports = demo_client.app.state.financial_reports
    standalone = client.post(
        "/api/v1/financial-reports/questions",
        headers=a,
        json={
            "document_id": DOC,
            "question": "clear",
        },
    )
    assert standalone.status_code == 200, standalone.text
    financial = standalone.json()
    urls = [f"/api/v1/financial-reports/questions/{financial['turn_id']}"]
    base = f"/api/v1/financial-reports/questions/{financial['turn_id']}"
    urls.extend([f"{base}/sources/{CELL}", f"{base}/pdf"])
    for url in urls:
        assert client.get(url, headers=a_other_browser).status_code == 200, url
        for intruder in (b, {"X-Conversation-Key": GUEST_KEY}):
            assert client.get(url, headers=intruder).status_code == 404, url

    conversation = create(client, a)
    response = ask(client, conversation, a, "clear", context={"document_id": DOC})
    assert response.status_code == 200, response.text
    financial = response.json()["financial"]
    base = f"/api/v1/financial-reports/questions/{financial['turn_id']}"
    context = f"?conversation_id={conversation}&revision={financial['revision']}"
    for path in (f"sources/{CELL}", "pdf"):
        url = f"{base}/{path}{context}"
        opened = client.get(url, headers=a_other_browser)
        assert opened.status_code == 200, opened.text
        if path.startswith("sources/"):
            assert opened.json()["page"] == 7
            assert opened.json()["boxes"]
            assert base64.b64decode(opened.json()["png_base64"]) == PNG
        for intruder in (b, {"X-Conversation-Key": GUEST_KEY}):
            assert client.get(url, headers=intruder).status_code == 404
