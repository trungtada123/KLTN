import asyncio
import json

import httpx
import pytest
from app.integrations.telegram.backend_client import BackendQueryError, query_backend
from app.integrations.telegram.security import contains_credentials

CONVERSATION_ID = "00000000-0000-0000-0000-000000000042"
TURN_ID = "00000000-0000-0000-0000-000000000099"
CAPABILITY = "C" * 43


@pytest.mark.asyncio
async def test_news_stream_uses_same_backend_and_only_actual_progress():
    observed = []

    async def capture(event):
        observed.append(event)

    def handle(request):
        assert request.url.path == "/api/v1/query/stream"
        assert request.headers["X-User-ID"] == "telegram:42"
        assert request.headers["X-Conversation-Key"] == CAPABILITY
        body = json.loads(request.content)
        assert body["channel"] == "telegram"
        assert body["options"]["force_refresh"] is False
        assert body["question"] == "Tin FPT tuần này"
        assert body["conversation_id"] == CONVERSATION_ID
        assert body["client_turn_id"] == TURN_ID
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text=(
                ': keep-alive\n\nevent: progress\ndata: {"stage":"news","state":"running",'
                '"label":"Đang đọc tin","agents":["news","synthesis"]}\n\n'
                'event: result\ndata: {"answer":"Kết quả tổng hợp","claims":[],"status":'
                '"insufficient_evidence"}\n\n'
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        result = await query_backend(
            client,
            "http://127.0.0.1:8000",
            question="Tin FPT tuần này",
            user_id="telegram:42",
            progress=capture,
            conversation_id=CONVERSATION_ID,
            client_turn_id=TURN_ID,
            conversation_capability=CAPABILITY,
        )
    assert result["answer"] == "Kết quả tổng hợp"
    assert [e["stage"] for e in observed] == ["news"]


@pytest.mark.asyncio
async def test_conversation_create_list_and_delete_use_private_capability():
    calls = []

    def handle(request):
        calls.append(request)
        assert request.headers["X-Conversation-Key"] == CAPABILITY
        if request.method == "GET":
            return httpx.Response(
                200,
                json={"conversations": [{"id": CONVERSATION_ID, "title": "Telegram"}]},
            )
        if request.method == "POST":
            return httpx.Response(200, json={"id": CONVERSATION_ID, "title": "Telegram"})
        if request.method == "DELETE":
            return httpx.Response(200, json={"deleted": True})
        raise AssertionError(request.method)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        from app.integrations.telegram.backend_client import (
            create_backend_conversation,
            delete_backend_conversation,
            list_backend_conversations,
        )

        created = await create_backend_conversation(
            client, "http://backend", capability=CAPABILITY
        )
        listed = await list_backend_conversations(
            client, "http://backend", capability=CAPABILITY
        )
        await delete_backend_conversation(
            client,
            "http://backend",
            conversation_id=CONVERSATION_ID,
            capability=CAPABILITY,
        )

    assert created == CONVERSATION_ID
    assert listed[0]["id"] == CONVERSATION_ID
    assert [request.method for request in calls] == ["POST", "GET", "DELETE"]
    assert "X-Conversation-Key" not in str(calls[0].url)


@pytest.mark.asyncio
async def test_same_update_turn_id_can_be_replayed_without_changing_request():
    request_bodies = []

    def handle(request):
        request_bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text='event: result\ndata: {"answer":"saved","claims":[],"status":"success"}\n\n',
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        args = {
            "question": "Tin FPT",
            "user_id": "telegram:42",
            "conversation_id": CONVERSATION_ID,
            "client_turn_id": TURN_ID,
            "conversation_capability": CAPABILITY,
        }
        first = await query_backend(client, "http://backend", **args)
        replay = await query_backend(client, "http://backend", **args)

    assert first == replay
    assert request_bodies[0] == request_bodies[1]
    assert request_bodies[0]["client_turn_id"] == TURN_ID


@pytest.mark.asyncio
async def test_cancelling_query_closes_the_sse_stream():
    opened = asyncio.Event()
    closed = asyncio.Event()

    class PendingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            opened.set()
            yield b"event: progress\ndata: {\"stage\":\"news\"}\n\n"
            await asyncio.Event().wait()

        async def aclose(self):
            closed.set()

    def handle(request):
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            stream=PendingStream(),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        task = asyncio.create_task(
            query_backend(client, "http://backend", question="Tin FPT", user_id="telegram:42")
        )
        await opened.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert closed.is_set()


@pytest.mark.parametrize(
    "body",
    [
        'event: error\ndata: {"message":"secret diagnostics"}\n\n',
        'event: result\ndata: {"claims":[]}\n\n',
        "event: result\ndata: invalid-json\n\n",
        'event: progress\ndata: {"stage":"news"}\n\n',
    ],
)
@pytest.mark.asyncio
async def test_broken_stream_abstains_without_retry(body):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(BackendQueryError) as error:
            await query_backend(client, "http://backend", question="Tin FPT", user_id="telegram:42")
    assert "secret diagnostics" not in str(error.value)
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("trace_bytes,accepted", [(1_750_000, True), (4_200_000, False)])
async def test_bounded_stream_accepts_realistic_year_history_trace(trace_bytes, accepted):
    payload = {"answer": "Lịch sử FPT có nguồn", "claims": [], "sql_trace": "x" * trace_bytes}

    def handle(request):
        return httpx.Response(
            200, headers={"Content-Type": "text/event-stream"},
            text="event: result\ndata: " + json.dumps(payload) + "\n\n",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        if accepted:
            result = await query_backend(
                client, "http://backend", question="Lịch sử FPT 1 năm", user_id="telegram:42"
            )
            assert result["answer"] == payload["answer"]
        else:
            with pytest.raises(BackendQueryError, match="frame_too_large"):
                await query_backend(
                    client, "http://backend", question="Lịch sử FPT 1 năm", user_id="telegram:42"
                )


@pytest.mark.parametrize(
    "text",
    [
        "123456789:" + "a" * 35,
        "TELEGRAM_BOT_TOKEN=123456789:" + "b" * 35,
        "API Secret: hiddenvalue",
        "-----BEGIN PRIVATE KEY-----",
        "123456",
        "OTP: 345678",
    ],
)
def test_credentials_not_sent_to_shared_query(text):
    assert contains_credentials(text)


@pytest.mark.parametrize("text", ["Giá FPT năm 2026", "Lợi nhuận 123456 tỷ", "/price fpt"])
def test_financial_numbers_are_not_mistaken_for_credentials(text):
    assert not contains_credentials(text)
