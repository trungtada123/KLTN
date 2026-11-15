import asyncio
import json

import httpx
import pytest
from app.core.config import Settings
from app.integrations import telegram_bot as module
from app.integrations.telegram.state import SQLiteTelegramState


@pytest.mark.asyncio
async def test_polling_persists_before_ack_and_duplicate_does_not_repeat_query(
    tmp_path, monkeypatch
):
    settings = Settings(
        _env_file=None,
        telegram_bot_token="12345678:" + "x" * 35,
        telegram_state_path=str(tmp_path / "state.sqlite3"),
    )
    bot = module.TelegramBot(settings, pace_outbound=False)
    answer_sent = asyncio.Event()
    offsets, queries, methods = [], [], []
    payload = {
        "update_id": 10,
        "message": {"from": {"id": 42}, "chat": {"id": 42, "type": "private"}, "text": "/news FPT"},
    }

    class Transport:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def call(self, method, body):
            methods.append(method)
            if method == "getWebhookInfo":
                return {"url": ""}
            if method == "sendMessage":
                return {"message_id": 2}
            if method == "editMessageText" and "Kết quả đầy đủ" in body["text"]:
                answer_sent.set()
            return True

        async def get_updates(self, **kwargs):
            offsets.append(kwargs["offset"])
            if len(offsets) == 1:
                return [payload]
            if len(offsets) == 2:
                assert bot.state.get_update(10) is not None
                await asyncio.wait_for(answer_sent.wait(), timeout=2)
                for _ in range(100):
                    if bot.state.get_update(10).status == "completed":
                        break
                    await asyncio.sleep(0.01)
                assert bot.state.get_update(10).status == "completed"
                return [payload]
            raise asyncio.CancelledError

    def backend(request):
        if request.url.path == "/api/v1/conversations":
            if request.method == "GET":
                return httpx.Response(200, json={"conversations": []})
            if request.method == "POST":
                return httpx.Response(
                    200,
                    json={"id": "00000000-0000-0000-0000-000000000042", "title": "Telegram"},
                )
        assert request.url.path == "/api/v1/query/stream"
        queries.append(json.loads(request.content))
        result = {"answer": "Kết quả đầy đủ từ pipeline", "claims": [], "status": "success"}
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text="event: result\ndata: " + json.dumps(result) + "\n\n",
        )

    client_type = httpx.AsyncClient
    monkeypatch.setattr(module, "TelegramTransport", lambda *_args, **_kwargs: Transport())
    monkeypatch.setattr(
        module.httpx,
        "AsyncClient",
        lambda *_args, **_kwargs: client_type(transport=httpx.MockTransport(backend)),
    )
    with pytest.raises(asyncio.CancelledError):
        await bot.poll()
    assert offsets == [None, 11, 11]
    assert len(queries) == 1
    record = SQLiteTelegramState(bot.state_path).get_update(10)
    assert record.status == "completed"
    assert record.payload == {}
    assert "deleteWebhook" not in methods


@pytest.mark.asyncio
async def test_existing_webhook_is_reported_without_deleting_it(tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None,
        telegram_bot_token="12345678:" + "x" * 35,
        telegram_state_path=str(tmp_path / "state.sqlite3"),
    )
    bot = module.TelegramBot(settings, pace_outbound=False)
    methods = []

    class Transport:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def call(self, method, body):
            methods.append(method)
            return (
                {"url": "https://existing.example/webhook"} if method == "getWebhookInfo" else True
            )

    monkeypatch.setattr(module, "TelegramTransport", lambda *_args, **_kwargs: Transport())
    await bot.poll()
    assert methods == ["getMe", "getWebhookInfo"]
    assert (
        json.loads(bot.state_path.with_suffix(".status.json").read_text())["state"]
        == "webhook_conflict"
    )
