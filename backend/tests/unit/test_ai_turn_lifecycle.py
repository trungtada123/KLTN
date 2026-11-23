"""Actual owned HTTP/SQLite turn lifecycle with controlled slow AI, not model accuracy."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from app.api.v1 import conversations, query
from app.api.v1.credentials import request_vault
from app.contexts.query.infrastructure import ai_query_runtime
from app.core.config import Settings
from app.db.models import Base, ConversationTurnRecord, InstrumentRecord
from app.db.session import get_db
from fastapi import FastAPI
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

KEY = "lifecycle_owner_" + "x" * 48


@pytest.fixture
def runtime(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(
            InstrumentRecord(
                id="alpha",
                ticker="AAA",
                exchange="HOSE",
                company_name="Alpha",
                sector="test",
                currency="VND",
            )
        )
        db.commit()
    settings = Settings(query_router_mode="ai", market_query_engine="text_to_sql")
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    entered = asyncio.Event()
    calls = []

    async def slow(question, context, user, gateway):
        calls.append(question)
        entered.set()
        await asyncio.Event().wait()

    async def closed():
        pass

    app = FastAPI()
    app.include_router(query.router, prefix="/api/v1")
    app.include_router(conversations.router, prefix="/api/v1")
    app.state.ai_market_service_factory = lambda _provider: SimpleNamespace(close=closed)
    app.state.ai_calendar_clock = lambda: datetime(2026, 7, 3, tzinfo=UTC)

    def sessions():
        with Session(engine, expire_on_commit=False) as db:
            yield db

    app.dependency_overrides[get_db] = sessions
    app.dependency_overrides[request_vault] = lambda: object()
    app.dependency_overrides[query._report_service] = lambda: None
    monkeypatch.setattr(ai_query_runtime, "interpret_question", slow)
    yield app, engine, entered, calls
    engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["web", "telegram"])
async def test_cancelled_ai_request_finishes_durable_turn_and_does_not_retry(runtime, channel):
    app, engine, entered, calls = runtime
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        conversation = (
            await client.post("/api/v1/conversations", headers={"X-Conversation-Key": KEY}, json={})
        ).json()["id"]
        identity = str(uuid4())
        payload = {
            "channel": channel,
            "question": "giá đóng cửa Alpha",
            "conversation_id": conversation,
            "client_turn_id": identity,
        }
        first = asyncio.create_task(
            client.post("/api/v1/query", headers={"X-Conversation-Key": KEY}, json=payload)
        )
        await asyncio.wait_for(entered.wait(), timeout=2)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        with Session(engine) as db:
            turn = db.scalar(
                select(ConversationTurnRecord).where(
                    ConversationTurnRecord.client_turn_id == identity
                )
            )
            assert turn.status == "cancelled" and turn.response is None
        repeated = await client.post(
            "/api/v1/query", headers={"X-Conversation-Key": KEY}, json=payload
        )
        assert repeated.status_code == 409
        assert len(calls) == 1


@pytest.mark.asyncio
async def test_duplicate_active_turn_and_another_turn_in_same_conversation_do_not_call_ai_again(
    runtime,
):
    app, engine, entered, calls = runtime
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        conversation = (
            await client.post("/api/v1/conversations", headers={"X-Conversation-Key": KEY}, json={})
        ).json()["id"]
        identity = str(uuid4())
        payload = {
            "question": "giá đóng cửa Alpha",
            "conversation_id": conversation,
            "client_turn_id": identity,
        }
        first = asyncio.create_task(
            client.post("/api/v1/query", headers={"X-Conversation-Key": KEY}, json=payload)
        )
        await asyncio.wait_for(entered.wait(), timeout=2)
        try:
            same = await client.post(
                "/api/v1/query", headers={"X-Conversation-Key": KEY}, json=payload
            )
            other = await client.post(
                "/api/v1/query",
                headers={"X-Conversation-Key": KEY},
                json={**payload, "client_turn_id": str(uuid4()), "question": "giá mã khác"},
            )
            assert same.status_code == other.status_code == 409
            assert len(calls) == 1
        finally:
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
