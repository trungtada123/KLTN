"""Capability-scoped durable conversation API and bounded follow-up context."""

import asyncio
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from app.api.v1 import news_query, query
from app.api.v1.credentials import request_vault
from app.contexts.query.application import conversation_history
from app.contexts.query.application.conversation_history import owner_hash
from app.contexts.query.application.progress import report_progress
from app.core.config import Settings
from app.db.models import Base, ConversationRecord, ConversationTurnRecord
from app.db.session import get_db
from app.main import app
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from test_news_api import news_client as news_client


@pytest.fixture
def history_client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(
        query,
        "get_settings",
        lambda: Settings(news_enabled=True, llm_enabled=False, ssi_live_enabled=False),
    )

    def sessions():
        with Session(engine, expire_on_commit=False) as db:
            yield db

    original_overrides = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = sessions
    app.dependency_overrides[request_vault] = lambda: object()
    with TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False) as client:
        yield client, engine
    app.dependency_overrides.clear()
    app.dependency_overrides.update(original_overrides)
    engine.dispose()


def _new_conversation(client: TestClient, capability: str) -> dict[str, object]:
    response = client.post(
        "/api/v1/conversations", headers={"X-Conversation-Key": capability}, json={}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _request(
    question: str,
    conversation_id: str,
    turn_id: str | None = None,
    **values: object,
) -> dict[str, object]:
    body: dict[str, object] = {"question": question, "conversation_id": conversation_id}
    if turn_id is not None:
        body["client_turn_id"] = turn_id
    body.update(values)
    return body


def _fake_query(monkeypatch, *, status: str = "success"):
    calls = []

    async def execute(request, _vault, db, _user_id):
        turn = db.scalar(
            select(ConversationTurnRecord).where(
                ConversationTurnRecord.id == str(request.client_turn_id)
            )
        )
        assert turn is not None and turn.status == "running"
        calls.append(request)
        return query.QueryResponse(
            trace_id=f"tr_test_{len(calls)}",
            status=status,
            answer=f"Kết quả cho: {request.question}",
            claims=[],
            warnings=[],
            dataset_snapshot_id="result-snapshot",
        )

    monkeypatch.setattr(query, "_execute_query", execute)
    return calls


def test_conversation_capability_scopes_every_endpoint_and_only_hash_is_stored(
    history_client,
):
    client, engine = history_client
    key_a = "a" * 64
    key_b = "b" * 64

    assert client.get("/api/v1/conversations").status_code == 400
    created = _new_conversation(client, key_a)
    conversation_id = created["id"]
    assert created["title"] == "Cuộc trò chuyện mới"
    listing = client.get(
        "/api/v1/conversations", headers={"X-Conversation-Key": key_a}
    )
    assert listing.json()["total"] == 1
    assert listing.headers["cache-control"] == "private, no-store"
    assert "X-Conversation-Key" in listing.headers["vary"]
    assert client.get(
        "/api/v1/conversations", headers={"X-Conversation-Key": key_b}
    ).json()["conversations"] == []
    assert client.get(
        f"/api/v1/conversations/{conversation_id}", headers={"X-Conversation-Key": key_b}
    ).status_code == 404
    assert client.delete(
        f"/api/v1/conversations/{conversation_id}", headers={"X-Conversation-Key": key_b}
    ).status_code == 404

    with Session(engine) as db:
        stored = db.get(ConversationRecord, conversation_id)
        assert stored is not None
        assert stored.owner_hash == owner_hash(key_a)
        assert stored.owner_hash != key_a

    assert client.delete(
        f"/api/v1/conversations/{conversation_id}", headers={"X-Conversation-Key": key_a}
    ).json() == {"deleted": True}
    assert client.get(
        f"/api/v1/conversations/{conversation_id}", headers={"X-Conversation-Key": key_a}
    ).status_code == 404


def test_query_persists_turn_replays_matching_idempotent_request_and_rejects_reuse(
    history_client, monkeypatch
):
    client, _engine = history_client
    key = "k" * 64
    conversation = _new_conversation(client, key)
    conversation_id = str(conversation["id"])
    turn_id = str(uuid4())
    calls = _fake_query(monkeypatch)
    body = _request(
        "P/E của FPT ngày 2026-10-03",
        conversation_id,
        turn_id,
        context={"as_of": "2026-10-01T05:00:00Z"},
        dataset_snapshot_id="pinned-snapshot",
    )
    headers = {"X-Conversation-Key": key}

    response = client.post("/api/v1/query", headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["conversation_id"] == conversation_id
    assert result["turn_id"] == turn_id
    assert calls[0].question == "P/E của FPT ngày 2026-10-03"
    assert calls[0].dataset_snapshot_id == "pinned-snapshot"
    assert calls[0].context.as_of == datetime(2026, 10, 1, 5, tzinfo=UTC)

    duplicate = client.post("/api/v1/query", headers=headers, json=body)
    assert duplicate.status_code == 200
    assert duplicate.json() == result
    assert len(calls) == 1
    conflict = client.post(
        "/api/v1/query",
        headers=headers,
        json={**body, "question": "P/B của FPT ngày 2026-10-03"},
    )
    assert conflict.status_code == 409

    detail = client.get(f"/api/v1/conversations/{conversation_id}", headers=headers).json()
    assert detail["turns_total"] == 1
    turn = detail["turns"][0]
    assert turn["id"] == turn_id
    assert turn["question"] == "P/E của FPT ngày 2026-10-03"
    assert turn["resolved_question"] == turn["question"]
    assert turn["status"] == "success"
    assert turn["request_context"]["context"]["as_of"] == "2026-10-01T05:00:00Z"
    assert turn["request_context"]["effective_dataset_snapshot_id"] == "pinned-snapshot"
    assert turn["dataset_snapshot_id"] == "result-snapshot"
    assert turn["response"] == result


def test_turn_ids_are_rejected_across_conversations_and_terminal_turns_need_new_ids(
    history_client, monkeypatch
):
    client, engine = history_client
    key = "u" * 64
    first_conversation = _new_conversation(client, key)
    second_conversation = _new_conversation(client, key)
    turn_id = str(uuid4())
    _fake_query(monkeypatch)
    headers = {"X-Conversation-Key": key}
    first_body = _request("P/E của FPT", str(first_conversation["id"]), turn_id)
    assert client.post("/api/v1/query", headers=headers, json=first_body).status_code == 200

    reused_in_another_conversation = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request("P/E của VCB", str(second_conversation["id"]), turn_id),
    )
    assert reused_in_another_conversation.status_code == 409
    assert "mã lượt mới" in reused_in_another_conversation.json()["detail"]

    with Session(engine) as db:
        turn = db.get(ConversationTurnRecord, turn_id)
        assert turn is not None
        turn.status = "error"
        turn.error = "Không thể hoàn tất truy vấn."
        db.commit()
    terminal_retry = client.post("/api/v1/query", headers=headers, json=first_body)
    assert terminal_retry.status_code == 409
    assert "tạo mã lượt mới" in terminal_retry.json()["detail"]


def test_turn_order_survives_a_repeated_wall_clock(history_client, monkeypatch):
    client, _ = history_client
    key = "t" * 64
    _fake_query(monkeypatch)
    current = datetime(2026, 11, 7, 1, tzinfo=UTC)
    monkeypatch.setattr(conversation_history, "_now", lambda: current)
    conversation = _new_conversation(client, key)["id"]
    for index in range(3):
        response = client.post(
            "/api/v1/query", headers={"X-Conversation-Key": key},
            json=_request(f"Giá HPG lần {index}?", conversation, str(uuid4())),
        )
        assert response.status_code == 200, response.text
    history = client.get(
        f"/api/v1/conversations/{conversation}", headers={"X-Conversation-Key": key},
    ).json()["turns"]
    assert [turn["question"] for turn in history] == [f"Giá HPG lần {i}?" for i in range(3)]
    assert len({turn["started_at"] for turn in history}) == 3


def test_followup_keeps_topic_window_asof_and_explicit_snapshot_but_replaces_ticker(
    history_client, monkeypatch
):
    client, _engine = history_client
    key = "n" * 64
    conversation = _new_conversation(client, key)
    conversation_id = str(conversation["id"])
    calls = _fake_query(monkeypatch)
    headers = {"X-Conversation-Key": key}
    restored_context = {"as_of": "2026-10-07T09:00:00Z"}
    first = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request(
            "Tin lãi suất ảnh hưởng đến FPT trong 7 ngày?",
            conversation_id,
            str(uuid4()),
            context=restored_context,
            dataset_snapshot_id="news-pinned-snapshot",
        ),
    )
    assert first.status_code == 200, first.text
    second = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request(
            "Còn VCB thì sao?",
            conversation_id,
            str(uuid4()),
            context=restored_context,
            dataset_snapshot_id="news-pinned-snapshot",
        ),
    )
    assert second.status_code == 200, second.text

    effective = calls[1]
    assert effective.question == "Tin tức về lãi suất ảnh hưởng đến VCB trong 7 ngày qua"
    assert effective.context.as_of == datetime(2026, 10, 7, 9, tzinfo=UTC)
    assert effective.context.ticker == "VCB"
    assert effective.dataset_snapshot_id == "news-pinned-snapshot"
    detail = client.get(f"/api/v1/conversations/{conversation_id}", headers=headers).json()
    assert detail["turns"][1]["question"] == "Còn VCB thì sao?"
    assert detail["turns"][1]["resolved_question"] == effective.question
    assert detail["turns"][1]["request_context"]["context"]["as_of"] == restored_context["as_of"]


def test_followup_inherits_snapshot_news_mode_without_discovery_and_keeps_raw_retry_options(
    news_client, monkeypatch
):
    client, _snapshot, _engine = news_client
    settings = Settings(news_mode="live", llm_enabled=False, ssi_live_enabled=False)
    monkeypatch.setattr(news_query, "get_settings", lambda: settings)
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    discovery_calls = []

    class ForbiddenCollector:
        async def collect(self, *_args, **_kwargs):
            discovery_calls.append(True)
            raise AssertionError("Snapshot follow-ups must not run live news discovery")

    monkeypatch.setattr(news_query, "collector", lambda *_args: ForbiddenCollector())
    key = "q" * 64
    conversation = _new_conversation(client, key)
    conversation_id = str(conversation["id"])
    headers = {"X-Conversation-Key": key}
    first_body = _request(
        "Tin tức FPT",
        conversation_id,
        str(uuid4()),
        options={"news_mode": "snapshot"},
    )
    first = client.post("/api/v1/query", headers=headers, json=first_body)
    assert first.status_code == 200, first.text

    second_body = _request("Còn VCB thì sao?", conversation_id, str(uuid4()))
    second = client.post("/api/v1/query", headers=headers, json=second_body)
    assert second.status_code == 200, second.text
    retry = client.post("/api/v1/query", headers=headers, json=second_body)
    assert retry.status_code == 200
    assert retry.json() == second.json()
    third = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request("Nguồn đâu?", conversation_id, str(uuid4())),
    )
    assert third.status_code == 200, third.text

    detail = client.get(
        f"/api/v1/conversations/{conversation_id}", headers=headers
    ).json()
    assert detail["turns"][0]["request_options"]["news_mode"] == "snapshot"
    assert detail["turns"][0]["request_context"]["resolved_options"]["news_mode"] == "snapshot"
    assert detail["turns"][1]["request_options"]["news_mode"] is None
    assert detail["turns"][1]["request_context"]["resolved_options"]["news_mode"] == "snapshot"
    assert detail["turns"][2]["request_options"]["news_mode"] is None
    assert detail["turns"][2]["request_context"]["resolved_options"]["news_mode"] == "snapshot"
    assert discovery_calls == []


def test_explicit_followup_news_mode_overrides_inherited_mode(history_client, monkeypatch):
    client, _engine = history_client
    key = "o" * 64
    conversation = _new_conversation(client, key)
    conversation_id = str(conversation["id"])
    calls = _fake_query(monkeypatch)
    headers = {"X-Conversation-Key": key}
    first = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request(
            "Tin tức FPT",
            conversation_id,
            str(uuid4()),
            options={"news_mode": "snapshot"},
        ),
    )
    second = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request(
            "Còn VCB thì sao?",
            conversation_id,
            str(uuid4()),
            options={"news_mode": "live"},
        ),
    )

    assert first.status_code == second.status_code == 200
    assert calls[1].options.news_mode == "live"
    detail = client.get(
        f"/api/v1/conversations/{conversation_id}", headers=headers
    ).json()
    assert detail["turns"][1]["request_options"]["news_mode"] == "live"
    assert detail["turns"][1]["request_context"]["resolved_options"]["news_mode"] == "live"


def test_short_task_shifts_keep_one_ticker_and_resolve_new_intent_from_user_history(
    history_client, monkeypatch
):
    client, _engine = history_client
    key = "s" * 64
    conversation = _new_conversation(client, key)
    conversation_id = str(conversation["id"])
    calls = _fake_query(monkeypatch)
    headers = {"X-Conversation-Key": key}

    first = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request("P/E của FPT trong 7 ngày?", conversation_id, str(uuid4())),
    )
    second = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request("RSI thì sao?", conversation_id, str(uuid4())),
    )
    third = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request("Vì sao?", conversation_id, str(uuid4())),
    )

    assert first.status_code == second.status_code == third.status_code == 200
    assert calls[1].question == "RSI của FPT trong 7 ngày qua"
    assert calls[1].context.ticker == "FPT"
    assert calls[2].question == "Tin tức có thể giải thích diễn biến của FPT trong 7 ngày qua"
    assert calls[2].context.ticker == "FPT"


def test_now_followup_clears_only_restored_scope_and_detail_pages_keep_latest_turn(
    history_client, monkeypatch
):
    client, _engine = history_client
    key = "w" * 64
    conversation = _new_conversation(client, key)
    conversation_id = str(conversation["id"])
    calls = _fake_query(monkeypatch)
    headers = {"X-Conversation-Key": key}
    restored_context = {"as_of": "2026-10-07T09:00:00Z"}
    first_id, second_id, third_id = (str(uuid4()) for _ in range(3))
    client.post(
        "/api/v1/query",
        headers=headers,
        json=_request(
            "P/E của FPT",
            conversation_id,
            first_id,
            context=restored_context,
            dataset_snapshot_id="pinned-snapshot",
        ),
    )
    response = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request(
            "Giá gần nhất của VCB bây giờ",
            conversation_id,
            second_id,
            context=restored_context,
            dataset_snapshot_id="pinned-snapshot",
        ),
    )
    assert response.status_code == 200, response.text
    assert calls[1].context.as_of is None
    assert calls[1].dataset_snapshot_id is None
    detail = client.get(
        f"/api/v1/conversations/{conversation_id}?limit=1", headers=headers
    ).json()
    second = detail["turns"][0]
    assert second["id"] == second_id
    assert second["request_context"]["context"]["as_of"] == restored_context["as_of"]
    assert second["request_context"]["resolved_context"]["as_of"] is None
    assert second["request_context"]["effective_dataset_snapshot_id"] is None
    assert detail["turns_has_more"] is True
    oldest = client.get(
        f"/api/v1/conversations/{conversation_id}?offset=0&limit=1", headers=headers
    ).json()
    assert oldest["turns"][0]["id"] == first_id
    assert oldest["turns_offset"] == 0
    assert third_id not in {turn["id"] for turn in oldest["turns"]}


def test_ambiguous_pronoun_after_multi_ticker_news_requests_clarification(
    history_client, monkeypatch
):
    client, _engine = history_client
    key = "m" * 64
    conversation = _new_conversation(client, key)
    conversation_id = str(conversation["id"])
    calls = _fake_query(monkeypatch)
    headers = {"X-Conversation-Key": key}
    first = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request("Tin ngân hàng ảnh hưởng FPT và HPG?", conversation_id, str(uuid4())),
    )
    assert first.status_code == 200
    response = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request("Còn nó thì sao?", conversation_id, str(uuid4())),
    )
    assert response.status_code == 200
    assert "mã nào" in response.json()["answer"]
    assert response.json()["claims"] == []
    assert "ambiguous_followup_entity" in response.json()["warnings"]
    assert len(calls) == 1


def test_active_turn_conflicts_and_cannot_be_deleted(history_client, monkeypatch):
    client, engine = history_client
    key = "r" * 64
    conversation = _new_conversation(client, key)
    conversation_id = str(conversation["id"])
    active_id = str(uuid4())
    with Session(engine) as db:
        db.add(
            ConversationTurnRecord(
                id=active_id,
                client_turn_id=active_id,
                conversation_id=conversation_id,
                question="P/E FPT",
                resolved_question="P/E FPT",
                status="running",
                started_at=datetime.now(UTC),
                request_context={"context": {}, "followup": {"task": "pe", "tickers": ["FPT"]}},
                request_options={},
                dataset_snapshot_id=None,
            )
        )
        db.commit()
    calls = _fake_query(monkeypatch)
    headers = {"X-Conversation-Key": key}
    response = client.post(
        "/api/v1/query",
        headers=headers,
        json=_request("P/E của VCB", conversation_id, str(uuid4())),
    )
    assert response.status_code == 409
    assert client.delete(
        f"/api/v1/conversations/{conversation_id}", headers=headers
    ).status_code == 409
    assert calls == []


@pytest.mark.parametrize("with_price", [False, True])
def test_ticker_followup_preserves_impact_analysis_without_injecting_old_prose(
    history_client, monkeypatch, with_price
):
    client, _engine = history_client
    key = "i" * 64
    conversation_id = str(_new_conversation(client, key)["id"])
    calls = _fake_query(monkeypatch)
    headers = {"X-Conversation-Key": key}
    initial = "Tin tức FPT gần đây, phân tích ảnh hưởng cần theo dõi?"
    if with_price:
        initial = "Tin tức FPT và giá đóng cửa mới nhất, phân tích ảnh hưởng?"
    for question in (initial, "Còn VCB thì sao?", "Còn HPG thì sao?"):
        response = client.post(
            "/api/v1/query", headers=headers,
            json=_request(question, conversation_id, str(uuid4())),
        )
        assert response.status_code == 200
    for call, ticker in zip(calls[1:], ("VCB", "HPG"), strict=True):
        assert ticker in call.question
        assert "Phân tích ảnh hưởng có điều kiện" in call.question
        assert "FPT" not in call.question
        assert ("giá cổ phiếu" in call.question) is with_price
    response = client.post(
        "/api/v1/query", headers=headers,
        json=_request("P/E của VCB", conversation_id, str(uuid4())),
    )
    assert response.status_code == 200
    assert calls[-1].question == "P/E của VCB"
    detail = client.get(f"/api/v1/conversations/{conversation_id}", headers=headers).json()
    assert detail["turns"][-2]["request_context"]["followup"]["impact_requested"] is True
    assert detail["turns"][-1]["request_context"]["followup"]["impact_requested"] is False


def test_stream_persists_turn_with_conversation_key(history_client, monkeypatch):
    client, _engine = history_client
    key = "v" * 64
    conversation = _new_conversation(client, key)
    conversation_id = str(conversation["id"])
    _fake_query(monkeypatch)
    response = client.post(
        "/api/v1/query/stream",
        headers={"X-Conversation-Key": key},
        json=_request("P/E của FPT", conversation_id, str(uuid4())),
    )

    assert response.status_code == 200, response.text
    result_line = next(
        line.removeprefix("data: ")
        for line in response.text.splitlines()
        if line.startswith("data: ") and '"turn_id"' in line
    )
    result = json.loads(result_line)
    detail = client.get(
        f"/api/v1/conversations/{conversation_id}", headers={"X-Conversation-Key": key}
    ).json()
    assert result["conversation_id"] == conversation_id
    assert detail["turns"][0]["id"] == result["turn_id"]
    assert detail["turns"][0]["status"] == "success"


def test_disconnected_stream_persists_cancelled_turn(history_client, monkeypatch):
    client, engine = history_client
    key = "d" * 64
    conversation = _new_conversation(client, key)
    conversation_id = str(conversation["id"])
    turn_id = str(uuid4())
    started = asyncio.Event()

    async def waiting(_request, _vault, _db, _user_id):
        report_progress("routing", "running", "Đang phân tích")
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(query, "_execute_query", waiting)

    async def scenario():
        with Session(engine, expire_on_commit=False) as db:
            response = await query.query_stream(
                query.QueryRequest(
                    question="P/E của FPT",
                    conversation_id=conversation_id,
                    client_turn_id=turn_id,
                ),
                object(),
                db,
                None,
                key,
            )
            iterator = response.body_iterator
            first_chunk = await asyncio.wait_for(anext(iterator), timeout=1)
            assert first_chunk.startswith("event: progress")
            assert started.is_set()
            await iterator.aclose()
            turn = db.get(ConversationTurnRecord, turn_id)
            assert turn is not None
            assert turn.status == "cancelled"
            assert turn.error is not None and "bị hủy" in turn.error

    asyncio.run(scenario())
