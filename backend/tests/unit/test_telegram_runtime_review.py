import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from app.core.config import Settings
from app.integrations.telegram.state import SQLiteTelegramState
from app.integrations.telegram.transport import TelegramTransport
from app.integrations.telegram_bot import TelegramBot

_TOKEN = "987654:review-only-token-abcdefghijklmnopqrstuvwxyz"
_CHAT_ID = 4242


def make_bot(tmp_path) -> TelegramBot:
    return TelegramBot(
        Settings(
            _env_file=None,
            telegram_enabled=True,
            telegram_bot_token=_TOKEN,
            telegram_state_path=str(tmp_path / "state.sqlite3"),
            telegram_web_url="https://app.example.test",
            telegram_allowed_chat_ids="",
            telegram_concurrency=1,
            telegram_queue_size=8,
        ),
        state=SQLiteTelegramState(tmp_path / "test-state.sqlite3"),
        pace_outbound=False,
    )


def private_message(text: str, *, update_id: int = 1) -> dict[str, object]:
    return {
        "update_id": update_id,
        "message": {
            "from": {"id": _CHAT_ID},
            "chat": {"id": _CHAT_ID, "type": "private"},
            "text": text,
        }
    }


def telegram_success(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": {"message_id": 91}})


@pytest.mark.asyncio
async def test_worker_calls_backend_at_configured_compose_host(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", "http://api:8000/")
    bot = make_bot(tmp_path)
    urls = set()

    def handler(request: httpx.Request) -> httpx.Response:
        urls.add(str(request.url))
        return httpx.Response(200, json={"mode": "database"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert "snapshot" in await bot._backend_status(client)

    assert bot.api_url == "http://api:8000/api/v1/query"
    assert urls == {"http://api:8000/api/v1/health", "http://api:8000/api/v1/ready"}


@pytest.mark.asyncio
async def test_unknown_news_source_keeps_name_but_never_emits_unsafe_citation(tmp_path) -> None:
    bot = make_bot(tmp_path)
    telegram_payloads: list[dict[str, object]] = []
    result = {
        "trace_id": "tr_unknown_source",
        "status": "partial",
        "answer": "Theo nguồn đưa tin, diễn biến đang được đối chiếu.",
        "claims": [
            {
                "claim_type": "news_fact",
                "statement": "Một nguồn chưa quen thuộc nêu thông tin cần kiểm tra.",
                "support_status": "reported",
                "source": "Nguồn Chưa Có Trong Danh Mục",
                "source_url": "javascript:alert(1)",
                "evidence": [
                    {
                        "source": "Nguồn Chưa Có Trong Danh Mục",
                        "url": "javascript:alert(1)",
                        "published_at": "2026-10-05",
                    }
                ],
            }
        ],
        "warnings": [],
        "dataset_snapshot_id": "news-snapshot",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/conversations":
            if request.method == "GET":
                return httpx.Response(200, json={"conversations": []})
            if request.method == "POST":
                return httpx.Response(
                    200,
                    json={"id": "00000000-0000-0000-0000-000000000042", "title": "Telegram"},
                )
        if request.url.path == "/api/v1/query/stream":
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text="event: result\ndata: " + json.dumps(result, ensure_ascii=False) + "\n\n",
            )
        if request.url.path.endswith(("/sendMessage", "/editMessageText")):
            telegram_payloads.append(json.loads(request.content))
        return telegram_success(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        bot._transport = TelegramTransport(_TOKEN, client=client)
        await bot.handle_update(client, private_message("Hỏi về tin mới"))

    rendered_text = "\n".join(str(payload.get("text", "")) for payload in telegram_payloads)
    assert "Nguồn Chưa Có Trong Danh Mục" in rendered_text
    assert "javascript:" not in rendered_text
    assert "SSI" not in rendered_text


@pytest.mark.asyncio
async def test_cancel_stops_a_same_chat_query_waiting_for_a_semaphore_slot(tmp_path) -> None:
    bot = make_bot(tmp_path)
    bot._slots = asyncio.Semaphore(1)
    await bot._slots.acquire()
    bot._answer = AsyncMock()
    client = httpx.AsyncClient(transport=httpx.MockTransport(telegram_success))
    bot._transport = TelegramTransport(
        _TOKEN,
        client=client,
    )

    request = asyncio.create_task(bot.handle_update(client, private_message("/ask Hỏi FPT")))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert _CHAT_ID in bot._busy
    assert _CHAT_ID in bot._active
    queued_task = bot._active[_CHAT_ID][0]

    await bot.handle_update(client, private_message("/cancel"))
    await request
    bot._slots.release()

    assert queued_task.cancelled()
    bot._answer.assert_not_awaited()
    await client.aclose()


@pytest.mark.asyncio
async def test_stale_cancel_button_does_not_cancel_a_newer_query(tmp_path) -> None:
    bot = make_bot(tmp_path)
    transport_client = httpx.AsyncClient(transport=httpx.MockTransport(telegram_success))
    bot._transport = TelegramTransport(_TOKEN, client=transport_client)
    active_task = asyncio.create_task(asyncio.Event().wait())
    bot._active[_CHAT_ID] = (active_task, "bbbbbbbbbbbb")
    stale_callback = {
        "callback_query": {
            "id": "callback-1",
            "from": {"id": _CHAT_ID},
            "data": "astro:cancel:aaaaaaaaaaaa",
            "message": {"chat": {"id": _CHAT_ID, "type": "private"}},
        }
    }

    await bot.handle_update(transport_client, stale_callback)

    assert active_task.cancelling() == 0
    active_task.cancel()
    await asyncio.gather(active_task, return_exceptions=True)
    await transport_client.aclose()


@pytest.mark.asyncio
async def test_ambiguous_telegram_send_failure_marks_update_terminal_without_retry(
    tmp_path,
) -> None:
    bot = make_bot(tmp_path)
    attempts = 0

    async def timeout(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("mock delivery uncertainty")

    client = httpx.AsyncClient(transport=httpx.MockTransport(timeout))
    bot._transport = TelegramTransport(_TOKEN, client=client)
    bot.state.enqueue_update(71, private_message("/help"))
    record = bot.state.claim_next()
    assert record is not None

    await bot._dispatch(client, record)

    stored = bot.state.get_update(71)
    assert attempts == 1
    assert stored is not None
    assert stored.status == "failed"
    assert stored.failure_code == "delivery_unknown"
    await client.aclose()


@pytest.mark.asyncio
async def test_cancel_dispatch_removes_earlier_queued_query_but_keeps_newer_one(tmp_path):
    bot = make_bot(tmp_path)
    bot._answer = AsyncMock()
    bot.state.enqueue_update(
        10, {"update_id": 10, **private_message("/ask Old FPT", update_id=10)}, now=100
    )
    bot.state.enqueue_update(
        11, {"update_id": 11, **private_message("/cancel", update_id=11)}, now=101
    )
    bot.state.enqueue_update(
        12, {"update_id": 12, **private_message("/ask New FPT", update_id=12)}, now=102
    )
    control = bot.state.claim_control_next()
    assert control is not None and control.update_id == 11
    async with httpx.AsyncClient(transport=httpx.MockTransport(telegram_success)) as client:
        bot._transport = TelegramTransport(_TOKEN, client=client)
        await bot._dispatch(client, control)
        bot._answer.assert_not_awaited()
        assert bot.state.get_update(10).failure_code == "cancelled"
        assert bot.state.get_update(10).payload == {}
        assert bot.state.get_update(12).status == "received"
        later = bot.state.claim_next()
        assert later is not None and later.update_id == 12
        await bot._dispatch(client, later)
        bot._answer.assert_awaited_once()
    assert bot.state.get_update(11).status == "completed"
