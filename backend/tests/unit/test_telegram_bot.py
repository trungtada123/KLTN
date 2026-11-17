"""Channel contract tests: real HTTP/SSE framing with no Telegram/provider network."""

import json
from uuid import UUID

import httpx
import pytest
from app.core.config import Settings
from app.integrations.telegram.state import SQLiteTelegramState
from app.integrations.telegram_bot import RequestLimiter, TelegramBot, format_query_response


def update(text, chat=42, *, update_id=1, kind="private"):
    return {
        "update_id": update_id,
        "message": {
            "from": {"id": chat},
            "chat": {"id": chat, "type": kind},
            "text": text,
        },
    }


@pytest.fixture
def bot(tmp_path):
    state = SQLiteTelegramState(tmp_path / "state.sqlite3")
    return TelegramBot(
        Settings(
            _env_file=None,
            telegram_bot_token="12345678:" + "x" * 35,
            telegram_state_path=str(state.path),
        ),
        state=state,
        pace_outbound=False,
    )


class Channel:
    def __init__(self):
        self.calls = []
        self.question = None
        self.questions = []
        self.conversations = []
        self._next_conversation = 42
        self.result = {
            "trace_id": "tr_public",
            "status": "success",
            "answer": "Tổng hợp cuối từ News Agent.",
            "claims": [
                {
                    "ticker": "FPT",
                    "statement": "Theo báo A",
                    "source": "Báo A",
                    "support_status": "reported",
                    "published_at": "2026-10-05T10:00:00+07:00",
                    "source_url": "https://example.org/news",
                }
            ],
            "warnings": [],
            "dataset_snapshot_id": "news",
        }

    def handle(self, request):
        body = json.loads(request.content) if request.content else {}
        self.calls.append((request.url.path, request.method, body, dict(request.headers)))
        if request.url.path.startswith("/bot"):
            method = request.url.path.rsplit("/", 1)[1]
            return httpx.Response(
                200,
                json={"ok": True, "result": {"message_id": 9} if method == "sendMessage" else True},
            )
        if request.url.path == "/api/v1/conversations":
            capability = request.headers["x-conversation-key"]
            if request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "conversations": [
                            {"id": row["id"], "title": "Telegram"}
                            for row in self.conversations
                            if row["capability"] == capability
                        ]
                    },
                )
            if request.method == "POST":
                identifier = str(UUID(int=self._next_conversation))
                self._next_conversation += 1
                self.conversations.append({"id": identifier, "capability": capability})
                return httpx.Response(200, json={"id": identifier, "title": "Telegram"})
        if request.url.path.startswith("/api/v1/conversations/") and request.method == "DELETE":
            identifier = request.url.path.rsplit("/", 1)[1]
            capability = request.headers["x-conversation-key"]
            before = len(self.conversations)
            self.conversations = [
                row
                for row in self.conversations
                if not (row["id"] == identifier and row["capability"] == capability)
            ]
            return httpx.Response(200 if len(self.conversations) < before else 404, json={})
        if request.url.path == "/api/v1/query/stream":
            self.question = body["question"]
            self.questions.append(body["question"])
            frame = (
                'event: progress\ndata: {"stage":"routing","state":"completed",'
                '"label":"Đã chọn nhánh","agents":["news","synthesis"]}\n\n'
            )
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                text=frame + "event: result\ndata: " + json.dumps(self.result) + "\n\n",
            )
        if request.url.path.startswith("/api/v1/integrations/telegram/price/"):
            return httpx.Response(200, json=self.result)
        raise AssertionError(f"Unexpected route: {request.url.path}")


@pytest.mark.asyncio
async def test_news_uses_shared_synthesis_real_progress_and_correct_sources(bot):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update("/news FPT tuần này"))
    queries = [call for call in channel.calls if call[0] == "/api/v1/query/stream"]
    assert len(queries) == 1
    assert queries[0][2]["channel"] == "telegram"
    assert queries[0][3]["x-user-id"] == "telegram:42"
    assert UUID(queries[0][2]["conversation_id"])
    assert UUID(queries[0][2]["client_turn_id"])
    assert len(queries[0][3]["x-conversation-key"]) >= 32
    edits = [call[2]["text"] for call in channel.calls if call[0].endswith("editMessageText")]
    assert any("News → Tổng hợp" in text for text in edits)
    assert "Tổng hợp cuối từ News Agent." in edits[-1]
    assert "Báo A" in edits[-1]
    assert "SSI FCData" not in edits[-1]
    final = [call[2] for call in channel.calls if call[0].endswith("editMessageText")][-1]
    buttons = final["reply_markup"]["inline_keyboard"]
    assert any(
        button.get("url", "").endswith("/evidence/tr_public") for row in buttons for button in row
    )


@pytest.mark.parametrize("command", ["/price fpt", "/quote F P T"])
@pytest.mark.asyncio
async def test_price_is_cache_only_not_a_costly_query(bot, command):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update(command))
    backend = [call for call in channel.calls if call[0].startswith("/api/")]
    assert [call[0] for call in backend] == ["/api/v1/integrations/telegram/price/FPT"]
    assert backend[0][1] == "GET"


@pytest.mark.asyncio
async def test_refresh_is_explicit_and_uses_normal_shared_query(bot):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update("/refresh FPT"))
    query = next(call for call in channel.calls if call[0] == "/api/v1/query/stream")
    assert query[2]["options"]["force_refresh"] is True


@pytest.mark.parametrize(
    ("text", "question"),
    [
        (
            "Số dư tiền và các khoản tương đương tiền của FPT là bao nhiêu?",
            "Số dư tiền và các khoản tương đương tiền của FPT là bao nhiêu?",
        ),
        (
            "/ask Xem giúp tôi số dư các khoản phải thu theo BCTC riêng của FPT.",
            "Xem giúp tôi số dư các khoản phải thu theo BCTC riêng của FPT.",
        ),
        (
            "so du tien & tuong duong tien cua FPT cuoi thang 6/2026?",
            "so du tien & tuong duong tien cua FPT cuoi thang 6/2026?",
        ),
    ],
)
@pytest.mark.asyncio
async def test_public_report_balance_reaches_query_through_intake(bot, text, question):
    channel = Channel()
    intake = bot._safe_update(update(text))
    assert intake["message"]["text"] == text
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, intake)
    assert channel.questions == [question]


@pytest.mark.parametrize(
    "text",
    [
        "Số dư là bao nhiêu?",
        "Số dư tài khoản là bao nhiêu?",
        "Số dư tiền mặt trong tài khoản hôm nay?",
        "Cho tôi số dư tài khoản SSI.",
        "Số dư tiền của em là bao nhiêu?",
        "Số dư tiền và tương đương tiền của tui là bao nhiêu?",
        "/ask Theo BCTC FPT có bao nhiêu tiền, và cho xem số dư tài khoản của tôi.",
        "Xem BCTC FPT rồi kiểm tra số dư hiện tại của tôi.",
    ],
)
@pytest.mark.asyncio
async def test_private_balance_is_removed_before_intake_and_stays_on_web(bot, text):
    channel = Channel()
    intake = bot._safe_update(update(text))
    assert intake["message"]["text"] == "/portfolio"
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, intake)
    assert not any(call[0].startswith("/api/") for call in channel.calls)
    buttons = channel.calls[-1][2]["reply_markup"]["inline_keyboard"]
    assert buttons[0][0]["url"].endswith("/portfolio")


@pytest.mark.parametrize(
    "text",
    [
        "123456",
        "mã OTP 123456",
        "accessToken: secret",
        "My password is testsecret",
        "API Secret: local-secret",
        "Cho xem số dư tiền và tương đương tiền theo BCTC FPT. OTP: 123456",
        "Danh mục của tôi",
        "Số dư của tôi",
    ],
)
@pytest.mark.asyncio
async def test_private_or_secret_inputs_never_reach_query(bot, text):
    channel = Channel()
    assert bot._safe_update(update(text))["message"]["text"] != text
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update(text))
    assert not any(call[0].startswith("/api/") for call in channel.calls)
    assert all(text not in str(call[2]) for call in channel.calls)


@pytest.mark.asyncio
async def test_group_sender_mismatch_and_allowlist_fail_closed(bot):
    channel = Channel()
    bad = update("/news FPT")
    bad["message"]["from"]["id"] = 99
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update("/news FPT", kind="group"))
        await bot.handle_update(client, bad)
        bot._allowed = {99}
        await bot.handle_update(client, update("/news FPT"))
    assert not channel.calls


@pytest.mark.asyncio
async def test_watchlist_survives_restart_and_other_users_cannot_read_it(bot):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update("/watch FPT"))
        restarted = TelegramBot(
            bot.settings, state=SQLiteTelegramState(bot.state.path), pace_outbound=False
        )
        await restarted.handle_update(client, update("/watch"))
        await restarted.handle_update(client, update("/watch", chat=99))
    texts = [call[2]["text"] for call in channel.calls if call[0].endswith("sendMessage")]
    assert "FPT" in texts[-2]
    assert "FPT" not in texts[-1]


@pytest.mark.asyncio
async def test_followups_use_backend_history_without_rewriting_question(bot):
    channel = Channel()
    bot.state.set_last_ticker("42", "FPT")
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update("Tin ngân hàng hôm nay"))
        await bot.handle_update(client, update("Tin về mã đó tuần này"))
        assert channel.questions == ["Tin ngân hàng hôm nay", "Tin về mã đó tuần này"]
        queries = [call for call in channel.calls if call[0] == "/api/v1/query/stream"]
        assert queries[0][2]["conversation_id"] == queries[1][2]["conversation_id"]
        assert queries[0][3]["x-conversation-key"] == queries[1][3]["x-conversation-key"]
        bot.state.enqueue_update(30, update("/reset", update_id=30))
        control = bot.state.claim_control_next()
        assert control is not None
        await bot._dispatch(client, control)
    assert bot.state.get_last_ticker("42") is None
    assert bot.state.get_backend_conversation("42") is None


@pytest.mark.asyncio
async def test_backend_conversation_is_per_chat_and_survives_bot_restart(bot):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update("Tin FPT", chat=42, update_id=11))
        first = bot.state.get_backend_conversation("42")
        restarted = TelegramBot(
            bot.settings, state=SQLiteTelegramState(bot.state.path), pace_outbound=False
        )
        await restarted.handle_update(client, update("Tin VCB", chat=42, update_id=12))
        await restarted.handle_update(client, update("Tin HPG", chat=99, update_id=13))

    queries = [call for call in channel.calls if call[0] == "/api/v1/query/stream"]
    second = restarted.state.get_backend_conversation("42")
    other = restarted.state.get_backend_conversation("99")
    assert first is not None and second is not None and other is not None
    assert queries[0][2]["conversation_id"] == queries[1][2]["conversation_id"]
    assert queries[0][3]["x-conversation-key"] == queries[1][3]["x-conversation-key"]
    assert other.conversation_id != second.conversation_id
    assert other.capability != second.capability


@pytest.mark.asyncio
async def test_new_deletes_old_context_and_next_update_gets_fresh_identity(bot):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update("Tin FPT", update_id=20))
        old = bot.state.get_backend_conversation("42")
        await bot.handle_update(client, update("/new", update_id=21))
        assert bot.state.get_backend_conversation("42") is None
        await bot.handle_update(client, update("Tin mã đó tuần này", update_id=22))

    new = bot.state.get_backend_conversation("42")
    queries = [call for call in channel.calls if call[0] == "/api/v1/query/stream"]
    assert old is not None and new is not None
    assert new.conversation_id != old.conversation_id
    assert new.capability != old.capability
    assert queries[1][2]["question"] == "Tin mã đó tuần này"
    assert not any(
        call[0] == f"/api/v1/conversations/{old.conversation_id}"
        and call[1] == "GET"
        for call in channel.calls
    )
    assert any(
        path == f"/api/v1/conversations/{old.conversation_id}" and method == "DELETE"
        for path, method, *_ in channel.calls
    )


@pytest.mark.asyncio
async def test_same_telegram_update_uses_same_backend_turn_id_on_replay(bot):
    channel = Channel()
    repeated = update("Tin FPT", update_id=31)
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, repeated)
        await bot.handle_update(client, repeated)

    queries = [call for call in channel.calls if call[0] == "/api/v1/query/stream"]
    assert len(queries) == 2
    assert queries[0][2]["client_turn_id"] == queries[1][2]["client_turn_id"]


def test_secret_is_removed_before_durable_enqueue(bot):
    secret = "123456789:" + "s" * 35
    sanitized = bot._safe_update(update(secret, update_id=8))
    bot.state.enqueue_update(8, sanitized)
    assert secret not in json.dumps(bot.state.get_update(8).payload)


def test_limiter_applies_chat_and_global_budgets():
    limiter = RequestLimiter(2, 5)
    assert limiter.allow("a")
    assert limiter.allow("b")
    assert not limiter.allow("c")


def test_long_answer_is_not_cut_at_telegram_limit():
    text = format_query_response({"answer": "🚀 Tin có nguồn. " * 600, "claims": []})
    assert text.count("Tin có nguồn.") == 600


@pytest.mark.asyncio
async def test_broken_backend_does_not_generate_substitute_news(bot):
    channel = Channel()

    def handle(request):
        if request.url.path == "/api/v1/query/stream":
            return httpx.Response(503, text="private server diagnostic")
        return channel.handle(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        await bot.handle_update(client, update("/news FPT"))
    final = [call[2]["text"] for call in channel.calls if call[0].endswith("editMessageText")][-1]
    assert "Chưa hoàn tất" in final
    assert "private server diagnostic" not in final
