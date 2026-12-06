"""Channel contract tests: real HTTP/SSE framing with no Telegram/provider network."""

import base64
import hashlib
import json
from uuid import UUID

import httpx
import pytest
from app.core.config import Settings
from app.integrations.telegram.state import SQLiteTelegramState
from app.integrations.telegram_bot import RequestLimiter, TelegramBot, format_query_response


def callback(data, chat=42, update_id=500):
    return {
        "update_id": update_id,
        "callback_query": {"id": "callback-test", "from": {"id": chat}, "data": data,
                           "message": {"chat": {"id": chat, "type": "private"}}},
    }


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


@pytest.mark.parametrize("pdf_available", [False, True])
def test_reference_excerpt_only_offers_pdf_when_backend_registered_it(bot, pdf_available):
    result = {
        "conversation_id": "00000000-0000-0000-0000-000000000042",
        "financial": {
            "turn_id": "turn-related", "revision": 1, "citations": [],
            "candidate_pdf_available": pdf_available,
            "candidate_sources": [{"page": 47, "quote": "Đoạn liên quan", "source_id": "note"}],
        },
    }
    rows = bot._source_buttons(42, result, "C" * 43)
    assert bool(rows) is pdf_available
    if rows:
        source_key = rows[0][0]["callback_data"].removeprefix("astro:pdf:")
        assert "Trang 47" in bot.state.pdf_source(42, source_key)["description"]
        assert bot.state.pdf_source(99, source_key) is None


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


@pytest.mark.asyncio
async def test_bctc_catalog_lists_registered_editions_and_waits_for_a_question(bot):
    class CatalogChannel(Channel):
        def handle(self, request):
            if request.url.path == "/api/v1/financial-reports":
                assert len(request.headers["X-Conversation-Key"]) >= 32
                return httpx.Response(200, json={"enabled": True, "documents": [
                    {"document_id": "tcb-consolidated", "ticker": "TCB",
                     "title": "TCB · Báo cáo quý II/2025", "period": "Quý II/2025",
                     "company_name": "Techcombank", "catalog_scope": "consolidated",
                     "status": "ready"},
                    {"document_id": "tcb-separate", "ticker": "TCB",
                     "title": "TCB · Báo cáo quý II/2025", "period": "Quý II/2025",
                     "company_name": "Techcombank", "catalog_scope": "separate",
                     "status": "ready"},
                    {"document_id": "fpt-pending", "ticker": "FPT",
                     "title": "FPT · Quý I/2026", "status": "pending_parse"},
                ]})
            return super().handle(request)

    channel = CatalogChannel()

    async def handle(client, event):
        await bot.handle_update(client, bot._safe_update(event))
        return next(call[2] for call in reversed(channel.calls) if call[0].endswith("/sendMessage"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        menu = await handle(client, callback("astro:financial"))
        assert menu["reply_markup"]["inline_keyboard"][0][0]["text"] == "Xem báo cáo đang có"
        catalog = await handle(client, callback("astro:reports"))
        assert catalog["reply_markup"]["inline_keyboard"][0] == [
            {"text": "TCB", "callback_data": "astro:reports:TCB:0"},
        ]
        options = await handle(client, update("Techcombank", update_id=2))
        buttons = [row[0] for row in options["reply_markup"]["inline_keyboard"]]
        assert {button["text"] for button in buttons[:2]} == {
            "Quý II/2025 · Hợp nhất", "Quý II/2025 · Riêng",
        }
        choice = next(
            button["callback_data"] for button in buttons if button["text"].endswith("Hợp nhất")
        )
        selected = await handle(client, callback(choice))
        assert "Đã chọn TCB · Quý II/2025 · Hợp nhất" in selected["text"]
        assert channel.questions == []
        assert bot.state.get_backend_conversation(42).conversation_id is None

        await handle(client, update("Tiền gửi tại NHNN bao nhiêu?", chat=99, update_id=3))
        await handle(client, update("Tiền gửi cuối kỳ bao nhiêu?", update_id=4))
        await handle(client, update("Còn đầu kỳ?", update_id=5))

    queries = [call[2] for call in channel.calls if call[0] == "/api/v1/query/stream"]
    assert [query["question"] for query in queries] == [
        "Tiền gửi tại NHNN bao nhiêu?", "Tiền gửi cuối kỳ bao nhiêu?", "Còn đầu kỳ?",
    ]
    assert "context" not in queries[0]
    assert queries[1]["context"] == {"document_id": "tcb-consolidated"}
    assert queries[1]["options"]["financial_new_question"] is True
    assert "context" not in queries[2]
    assert queries[2]["conversation_id"] == queries[1]["conversation_id"]


@pytest.mark.parametrize(("message", "ticker"), [
    ("/quote F P T", "FPT"), ("fpt", "FPT"), ("HPG", "HPG"), ("  vCb  ", "VCB"),
])
@pytest.mark.asyncio
async def test_quote_is_cache_only_not_a_costly_query(bot, message, ticker):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update(message))
    backend = [call for call in channel.calls if call[0].startswith("/api/")]
    assert [call[0] for call in backend] == [f"/api/v1/integrations/telegram/price/{ticker}"]
    assert backend[0][1] == "GET"


@pytest.mark.parametrize("message", ["hello", "Còn FPT?", "So sánh FPT và VCB"])
@pytest.mark.asyncio
async def test_stock_shorthand_keeps_greetings_and_questions_in_chat(bot, message):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update(message))
    assert channel.questions == [message]
    assert not any("/integrations/telegram/price/" in call[0] for call in channel.calls)


@pytest.mark.parametrize("command", ["/price FPT", "/refresh FPT"])
@pytest.mark.asyncio
async def test_refresh_is_explicit_and_uses_normal_shared_query(bot, command):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update(command))
    query = next(call for call in channel.calls if call[0] == "/api/v1/query/stream")
    assert query[2]["options"]["force_refresh"] is True


@pytest.mark.asyncio
async def test_guided_price_shows_saved_close_when_the_refresh_returns_no_price(bot):
    channel = Channel()
    channel.result.update(status="partial", claims=[], answer="AI chưa hoàn tất tạo hoặc kiểm tra SQL.")

    def handle(request):
        if request.url.path == "/api/v1/integrations/telegram/price/FPT":
            return httpx.Response(200, json={
                **channel.result,
                "status": "success",
                "answer": "FPT đóng cửa phiên 20/11/2026 ở 45.000 đồng/cổ phiếu.",
                "claims": [{"ticker": "FPT", "metric": "close", "value": 45000, "source": "ssi-fcdata"}],
            })
        return channel.handle(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        await bot.handle_update(client, callback("astro:price"))
        await bot.handle_update(client, update("fpt", update_id=501))
    assert channel.questions == ["Cập nhật giá đóng cửa phiên gần nhất của FPT"]
    text = channel.calls[-1][2]["text"]
    assert "Chưa cập nhật được giá." in text
    assert "45.000 đồng/cổ phiếu" in text
    assert "SQL" not in text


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
    assert buttons[1][0]["url"].endswith("/connections")


@pytest.mark.asyncio
async def test_portfolio_menu_and_command_open_the_same_private_web_routes(bot):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, callback("astro:more"))
        more = channel.calls[-1][2]["reply_markup"]["inline_keyboard"]
        assert any(row[0].get("callback_data") == "astro:portfolio" for row in more)
        await bot.handle_update(client, callback("astro:portfolio"))
        from_menu = channel.calls[-1][2]
        await bot.handle_update(client, update("/portfolio"))
        assert channel.calls[-1][2] == from_menu

    rows = from_menu["reply_markup"]["inline_keyboard"]
    assert [row[0]["url"] for row in rows[:2]] == [
        bot.web_url + "/portfolio", bot.web_url + "/connections",
    ]
    assert not any(call[0].startswith("/api/") for call in channel.calls)


@pytest.mark.asyncio
async def test_portfolio_news_keeps_private_question_out_of_public_query(bot, monkeypatch):
    channel = Channel()
    question = "Phân tích danh mục hiện tại của tôi và đưa ra tin tức liên uan đi"
    intake = bot._safe_update(update(question))
    assert intake["message"]["text"] == "/portfolio_agent"
    assert bot._safe_update(update("/portfolio_news 14"))["message"]["text"] == "/portfolio_news 14"
    assert "message" not in bot._safe_update(update(question, kind="group"))

    def transport(request):
        if request.url.path.endswith("/portfolio-agent"):
            assert request.headers.get("X-Astrofi-Telegram-Key")
            assert json.loads(request.content) == {"chat_id": 42, "question": question}
            return httpx.Response(200, json={
                "status": "ready", "result": {"answer": "Tin liên quan đến danh mục"},
            })
        return channel.handle(request)

    monkeypatch.setattr("app.integrations.telegram_bot.portfolio_link_available", lambda _: True)
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        await bot.handle_update(client, intake)
    assert channel.questions == []
    assert channel.calls[-1][2]["protect_content"] is True
    assert channel.calls[-1][2]["text"] == "Tin liên quan đến danh mục"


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
    rows = channel.calls[-1][2]["reply_markup"]["inline_keyboard"]
    assert any(row[0].get("url") == bot.web_url + "/connections" for row in rows)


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
async def test_public_balance_reaches_backend_and_menu_preserves_conversation(bot):
    channel = Channel()
    question = "Số dư tiền và tương đương tiền của FPT cuối tháng 6/2026 là bao nhiêu?"
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        safe = bot._safe_update(update(question, update_id=101))
        assert safe["message"]["text"] == question
        await bot.handle_update(client, safe)
        binding = bot.state.get_backend_conversation("42")
        sections = ("menu", "financial", "news", "market", "watch", "help", "ask", "more")
        for index, name in enumerate(sections):
            safe = bot._safe_update(callback("astro:" + name, update_id=200 + index))
            bot.state.enqueue_update(200 + index, safe)
            record = bot.state.claim_update(200 + index)
            await bot._dispatch(client, record)
        assert bot.state.get_backend_conversation("42") == binding
    assert channel.questions == [question]
    texts = [call[2]["text"] for call in channel.calls if call[0].endswith("sendMessage")]
    assert any("Báo cáo tài chính" in text for text in texts)
    menu = next(call[2] for call in channel.calls if "Bạn muốn xem gì?" in call[2].get("text", ""))
    assert [len(row) for row in menu["reply_markup"]["inline_keyboard"]] == [2, 2, 1]


@pytest.mark.parametrize("start", [update("/price"), callback("astro:price")])
@pytest.mark.asyncio
async def test_price_without_ticker_prompts_then_uses_reply(bot, start):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, bot._safe_update(start))
        assert "Bạn muốn xem giá mã nào?" in channel.calls[-1][2]["text"]
        assert channel.questions == []
        await bot.handle_update(client, update("FPT", update_id=501))
    query = next(call for call in channel.calls if call[0] == "/api/v1/query/stream")
    assert "giá đóng cửa" in query[2]["question"]
    assert "FPT" in query[2]["question"]
    assert query[2]["options"]["force_refresh"] is True


@pytest.mark.asyncio
async def test_chart_sends_web_link_with_validated_range_without_query(bot):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, update("/chart fpt 3m"))
    assert channel.questions == []
    buttons = channel.calls[-1][2]["reply_markup"]["inline_keyboard"]
    assert buttons[0][0]["url"].endswith("/asset/FPT?range=3m")


@pytest.mark.asyncio
async def test_source_photo_uses_owner_key_and_pdf_download_is_separate_after_restart(bot):
    pymupdf = pytest.importorskip("pymupdf")
    pdf = b"%PDF-1.7\nsource-pdf\n%%EOF"
    with pymupdf.open() as document:
        page = document.new_page(width=120, height=160)
        image = page.get_pixmap().tobytes("png")
    channel = Channel()
    channel.result.update({
        "trace_id": "aq_test", "owner_scoped": True,
        "answer": "PMS được cấp đăng ký doanh nghiệp lần đầu ngày 21/10/1999.",
        "sections": [{"service": "financial", "financial": {
            "turn_id": "report-turn", "document_id": "pms-q3", "revision": 1,
            "document_sha256": hashlib.sha256(pdf).hexdigest(),
            "citations": [{"page": 3, "source_id": "note-3", "quote": "21/10/1999"}],
        }}],
    })
    calls = []

    def handle(request):
        if request.url.path.endswith("/sources/note-3"):
            calls.append(request)
            assert request.headers["x-conversation-key"]
            assert "capability" not in str(request.url)
            return httpx.Response(200, json={
                "page": 3, "png_base64": base64.b64encode(image).decode(),
                "boxes": [{"x": .1, "y": .2, "w": .7, "h": .1}], "context_boxes": [],
            })
        if request.url.path.endswith("/sendPhoto"):
            calls.append(request)
            assert b"\x89PNG\r\n\x1a\n" in request.content
            assert b"nguon-trang-3.png" in request.content
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 24}})
        if request.url.path.endswith("/pdf"):
            calls.append(request)
            assert request.headers["x-conversation-key"]
            assert "capability" not in str(request.url)
            return httpx.Response(200, content=pdf, headers={"Content-Type": "application/pdf"})
        if request.url.path.endswith("/sendDocument"):
            calls.append(request)
            assert pdf in request.content
            assert "21/10/1999" not in request.headers
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 25}})
        return channel.handle(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        await bot.handle_update(client, update("Ngày đăng ký đầu tiên của PMS?", update_id=14))
        final = next(
            call[2] for call in reversed(channel.calls)
            if call[0].endswith("editMessageText") and "21/10/1999" in call[2].get("text", "")
        )
        action = final["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        restarted = TelegramBot(
            bot.settings, state=SQLiteTelegramState(bot.state.path), pace_outbound=False
        )
        await restarted.handle_update(client, restarted._safe_update(callback(action, chat=99)))
        assert calls == []
        await restarted.handle_update(client, restarted._safe_update(callback(action)))
        assert [call.url.path.rsplit("/", 1)[-1] for call in calls] == ["note-3", "sendPhoto"]
        download = action.replace("astro:pdf:", "astro:document:")
        assert download.encode() in calls[-1].content
        await restarted.handle_update(client, restarted._safe_update(callback(download)))
    assert [call.url.path.rsplit("/", 1)[-1] for call in calls[2:]] == ["pdf", "sendDocument"]
    assert b'name="chat_id"\r\n\r\n42' in calls[-1].content


@pytest.mark.asyncio
async def test_saved_news_preserves_metadata_and_reports_store_failure(bot):
    channel = Channel()
    failing = False

    def handle(request):
        if request.url.path == "/api/v1/query/news/library":
            assert request.url.params["ticker"] == "FPT"
            if failing:
                return httpx.Response(503, json={"detail": "store down"})
            return httpx.Response(200, json={"items": [{
                "title": "FPT công bố kết quả", "source": "Báo gốc", "url": "https://example.org/fpt",
                "published_at": "2026-11-01T08:00:00+07:00", "tickers": ["FPT"],
            }]})
        return channel.handle(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        await bot.handle_update(client, update("/news saved FPT"))
        failing = True
        await bot.handle_update(client, update("/news saved FPT", update_id=2))
    texts = [call[2]["text"] for call in channel.calls if call[0].endswith("sendMessage")]
    assert all(part in texts[0] for part in ("Báo gốc", "01/11/2026 08:00", "https://example.org/fpt"))
    assert "Bài mới nhất trong kho đăng lúc 01/11/2026 08:00" in texts[0]
    assert "Chưa đọc được kho tin" in texts[1]


@pytest.mark.asyncio
async def test_news_menu_waits_for_ticker_and_requires_explicit_live_choice(bot):
    channel = Channel()
    saved_tickers = []

    def handle(request):
        if request.url.path == "/api/v1/query/news/library":
            saved_tickers.append(request.url.params["ticker"])
            return httpx.Response(200, json={"items": []})
        return channel.handle(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        await bot.handle_update(client, bot._safe_update(callback("astro:news")))
        buttons = channel.calls[-1][2]["reply_markup"]["inline_keyboard"][0]
        assert [button["text"] for button in buttons] == ["Xem tin đã lưu", "Tìm trên web"]
        await bot.handle_update(client, bot._safe_update(
            callback(buttons[0]["callback_data"], update_id=501),
        ))
        assert "tin đã lưu về mã nào" in channel.calls[-1][2]["text"]
        assert not channel.questions and not saved_tickers

        await bot.handle_update(client, update("FPT", update_id=502))
        assert saved_tickers == ["FPT"] and not channel.questions
        reply = channel.calls[-1][2]
        assert "Kho hiện chưa có bài" in reply["text"]

        live_button = reply["reply_markup"]["inline_keyboard"][0][0]
        await bot.handle_update(client, bot._safe_update(
            callback(live_button["callback_data"], update_id=503),
        ))
        assert "trên web về mã nào" in channel.calls[-1][2]["text"]
        assert not channel.questions
        await bot.handle_update(client, update("F P T", update_id=504))

    query = next(call[2] for call in channel.calls if call[0] == "/api/v1/query/stream")
    assert query["options"]["news_mode"] == "live"
    assert "trên web" in query["question"] and "FPT" in query["question"]


@pytest.mark.asyncio
@pytest.mark.parametrize("subject,guided", [
    ("FPT", False), ("FPT VCB", False), ("Tin ngân hàng hôm nay", False),
    ("FPT", True), ("F P T", True),
])
async def test_news_live_subject_reaches_backend_with_explicit_mode(bot, subject, guided):
    channel = Channel()
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        if guided:
            await bot.handle_update(client, update("/news live"))
            assert not channel.questions
            await bot.handle_update(client, update(subject, update_id=2))
        else:
            await bot.handle_update(client, update(f"/news@AstroFiBot live {subject}"))

    queries = [call[2] for call in channel.calls if call[0] == "/api/v1/query/stream"]
    assert len(queries) == 1
    assert queries[0]["options"]["news_mode"] == "live"
    expected_subject = "FPT" if subject == "F P T" else subject
    assert queries[0]["question"] == f"Tìm trên web giúp tôi các tin tức mới nhất về {expected_subject}."


@pytest.mark.asyncio
async def test_news_menu_still_accepts_natural_questions(bot):
    channel = Channel()
    question = "Trong tin đã lưu, FPT có thông báo cổ tức mới không?"
    async with httpx.AsyncClient(transport=httpx.MockTransport(channel.handle)) as client:
        await bot.handle_update(client, bot._safe_update(callback("astro:news")))
        await bot.handle_update(client, update(question, update_id=501))
    assert channel.questions == [question]
    query = next(call[2] for call in channel.calls if call[0] == "/api/v1/query/stream")
    assert "news_mode" not in query["options"]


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
