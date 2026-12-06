"""Durable private-message channel for Astro Fi's shared query pipeline."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
import sqlite3
import time
import unicodedata
from collections import deque
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import NAMESPACE_URL, uuid5

import httpx
from sqlalchemy.exc import SQLAlchemyError

from app.contexts.identity.application.telegram_link import TelegramAlreadyLinked
from app.contexts.market.application.price_request import fold_price_text
from app.core.config import Settings
from app.integrations.telegram.backend_client import (
    BackendQueryError,
    cached_price_backend,
    create_backend_conversation,
    delete_backend_conversation,
    financial_catalog_backend,
    list_backend_conversations,
    query_backend,
    saved_news_backend,
)
from app.integrations.telegram.commands import parse_callback_data, parse_command, standalone_quote
from app.integrations.telegram.financial_sources import (
    fetch_pdf,
    fetch_preview,
    source_groups,
    upgrade_legacy_source,
)
from app.integrations.telegram.interaction import begin_guided, cancel_guided, resolve_interaction
from app.integrations.telegram.menu import COMMANDS, menu_content
from app.integrations.telegram.portfolio import (
    cash_message,
    create_portfolio_link,
    portfolio_agent_message,
    portfolio_link_available,
    read_linked_cash,
)
from app.integrations.telegram.presentation import (
    format_query_response as format_query_response,
)
from app.integrations.telegram.presentation import (
    render_answer,
    safe_public_source_url,
    safe_web_base_url,
    source_date_label,
    split_telegram_text,
)
from app.integrations.telegram.report_catalog import (
    REPORT_CHOICE,
    REPORT_PAGE,
    matching_report_tickers,
    ready_reports,
    report_choice_key,
    report_label,
    report_sort_key,
)
from app.integrations.telegram.security import (
    contains_credentials,
    portfolio_service_key,
    protect_telegram_logs,
    valid_bot_token,
)
from app.integrations.telegram.source_preview import render_source_image
from app.integrations.telegram.state import (
    PollingLock,
    QueueFull,
    SQLiteTelegramState,
    TelegramStateError,
    WatchlistResult,
)
from app.integrations.telegram.transport import (
    TelegramConflict,
    TelegramDeliveryUnknown,
    TelegramError,
    TelegramTransport,
    TelegramUnauthorized,
)

logger = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[3]
_CASH_EQUIVALENTS = r"tien (?:mat )?va (?:cac khoan )?tuong duong tien"
_PRIVATE_ACCOUNT_QUESTION = re.compile(
    r"\b(?:portfolio|otp|mat khau|my (?:balance|holdings|portfolio|account)|"
    rf"(?:danh muc(?: dau tu)?|tai khoan|tieu khoan|vi the|"
    rf"so du(?: (?:tien(?: mat)?|{_CASH_EQUIVALENTS}))?"
    r"(?: hien tai| hom nay| con lai)?) "
    r"(?:cua )?(?:toi|minh|tui|em|ca nhan)|"
    r"(?:tai khoan|tieu khoan) (?:ssi|ca nhan|giao dich|chung khoan)|"
    r"so du (?:tien(?: mat)? )?(?:(?:cua|trong|tren|o) )?(?:tai khoan|tieu khoan|vi))\b"
)
_PUBLIC_REPORT_BALANCE = re.compile(
    rf"\b(?:bctc|bao cao (?:tai chinh|tinh hinh tai chinh)|bang can doi ke toan|"
    rf"{_CASH_EQUIVALENTS})\b"
)


def format_ssc_filings(reports: list[dict[str, Any]], ticker: str) -> str:
    """Compatibility formatter; discovery belongs to the shared backend."""
    lines = [f"Công bố chính thức SSC của {ticker}:"]
    for item in reports[:5]:
        lines.append(
            f"- {item.get('title', 'Chưa có tiêu đề')} | "
            f"{item.get('published_at') or 'chưa rõ ngày'}"
        )
        url = item.get("source_page_url") or item.get("attachment_url")
        if isinstance(url, str) and url.startswith("https://"):
            lines.append(url)
    lines.append("Nguồn: SSC; chỉ hiển thị metadata, chưa tải PDF.")
    return "\n".join(lines)


class RequestLimiter:
    """Bounded in-memory request budgets; rejected requests consume no query."""

    def __init__(self, per_minute: int, per_day: int, per_chat: int = 5) -> None:
        self.per_minute, self.per_day, self.per_chat = per_minute, per_day, per_chat
        self._minute: deque[float] = deque()
        self._day: deque[float] = deque()
        self._chats: dict[str, deque[float]] = {}

    @staticmethod
    def _expire(values: deque[float], now: float, window: float) -> None:
        while values and now - values[0] >= window:
            values.popleft()

    def allow(self, chat_id: str) -> bool:
        now = time.monotonic()
        self._expire(self._minute, now, 60)
        self._expire(self._day, now, 86400)
        if chat_id not in self._chats:
            self._chats = {
                key: values
                for key, values in self._chats.items()
                if values and now - values[-1] < 60
            }
            if len(self._chats) >= 4096:
                return False
        values = self._chats.setdefault(chat_id, deque())
        self._expire(values, now, 60)
        if (
            len(self._minute) >= self.per_minute
            or len(self._day) >= self.per_day
            or len(values) >= self.per_chat
        ):
            return False
        for budget in (self._minute, self._day, values):
            budget.append(now)
        return True


def _private_question(text: str) -> bool:
    """Keep account data out of the public research pipeline."""
    normalized = text.casefold().replace("đ", "d").replace("&", " va ")
    unaccented = "".join(
        c for c in unicodedata.normalize("NFD", normalized) if not unicodedata.combining(c)
    )
    folded = " ".join(re.findall(r"[a-z0-9]+", unaccented))
    if _PRIVATE_ACCOUNT_QUESTION.search(folded):
        return True
    return bool(
        re.search(r"\bso du\b", folded) and not _PUBLIC_REPORT_BALANCE.search(folded)
    )


def _portfolio_agent_question(text: str) -> bool:
    """Separate the private channel without picking any tools for the model."""
    folded = fold_price_text(text)
    return bool(re.search(
        r"\b(?:danh muc(?: dau tu)?(?: hien tai)?(?: cua)? (?:toi|minh|tui|em)|"
        r"(?:toi|minh|tui|em) dang (?:nam|giu)|"
        r"(?:dang (?:nam|giu)|co) trong danh muc|"
        r"tai can bang (?:lai )?danh muc|"
        r"vi the(?: cua)? (?:toi|minh|tui|em))\b",
        folded,
    ))


class TelegramBot:
    def __init__(
        self,
        settings: Settings,
        *,
        state: SQLiteTelegramState | None = None,
        pace_outbound: bool = True,
    ) -> None:
        self.settings = settings
        self.token = settings.telegram_bot_token.strip()
        self._bot_id = self.token.partition(":")[0]
        self._api_root = (
            settings.telegram_api_base_url.strip().rstrip("/")
            or f"http://127.0.0.1:{settings.api_port}"
        )
        self.api_url = f"{self._api_root}/api/v1/query"
        self.web_url = safe_web_base_url(settings.telegram_web_url)
        if not self.web_url:
            raise ValueError("Invalid Telegram web URL")
        allowed = [v.strip() for v in settings.telegram_allowed_chat_ids.split(",") if v.strip()]
        if any(not v.isascii() or not v.isdigit() or int(v) <= 0 for v in allowed):
            raise ValueError("Telegram allowlist requires numeric user IDs")
        self._allowed = {int(v) for v in allowed}
        self.limiter = RequestLimiter(
            settings.telegram_requests_per_minute,
            settings.telegram_requests_per_day,
            settings.telegram_per_chat_per_minute,
        )
        self._state = state
        if not settings.telegram_state_path.strip():
            raise ValueError("Telegram state path is empty")
        state_path = Path(settings.telegram_state_path)
        if not state_path.is_absolute():
            state_path = _ROOT / state_path
        bot_id = self.token.partition(":")[0]
        suffix = f"-{bot_id}" if bot_id.isdigit() else ""
        self.state_path = state_path.with_name(state_path.stem + suffix + state_path.suffix)
        self._status_snapshot: dict[str, object] | None = None
        self._transport: TelegramTransport | None = None
        self._slots = asyncio.Semaphore(settings.telegram_concurrency)
        self._busy: set[int] = set()
        self._private_questions: dict[tuple[int, int], str] = {}
        self._active: dict[int, tuple[asyncio.Task, str]] = {}
        self._cancelled: set[str] = set()
        self._progress_messages: dict[str, int] = {}
        self._rate_notices: dict[int, float] = {}
        self._outbound_at: dict[int, float] = {}
        self._global_outbound: deque[float] = deque()
        self._send_lock = asyncio.Lock()
        self._pace_outbound = pace_outbound
        protect_telegram_logs(self.token)

    @property
    def state(self) -> SQLiteTelegramState:
        if self._state is None:
            self._state = SQLiteTelegramState(
                self.state_path,
                max_queue_size=self.settings.telegram_queue_size,
                context_ttl_seconds=self.settings.telegram_context_ttl_seconds,
            )
        return self._state

    def _identity(self, update: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        callback = update.get("callback_query")
        message = callback.get("message") if isinstance(callback, dict) else update.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("chat"), dict):
            return None
        chat = message["chat"]
        sender = callback.get("from") if isinstance(callback, dict) else message.get("from")
        if not isinstance(sender, dict) or sender.get("is_bot"):
            return None
        chat_id = chat.get("id")
        if (
            chat.get("type") != "private"
            or type(chat_id) is not int
            or chat_id <= 0
            or sender.get("id") != chat_id
            or (self._allowed and chat_id not in self._allowed)
        ):
            return None
        return chat_id, message

    async def _telegram_call(
        self, client: httpx.AsyncClient, method: str, payload: dict[str, Any], *,
        files: dict[str, tuple[str, bytes, str]] | None = None,
    ) -> Any:
        if self._pace_outbound and method in {
            "sendMessage", "editMessageText", "sendPhoto", "sendDocument",
        }:
            chat_id = payload["chat_id"]
            async with self._send_lock:
                now = time.monotonic()
                RequestLimiter._expire(self._global_outbound, now, 1)
                delay = max(0, self._outbound_at.get(chat_id, 0) + 1.05 - now)
                if len(self._global_outbound) >= 25:
                    delay = max(delay, self._global_outbound[0] + 1.05 - now)
                if delay:
                    await asyncio.sleep(delay)
                now = time.monotonic()
                self._outbound_at = {
                    key: value for key, value in self._outbound_at.items() if now - value < 10
                }
                self._outbound_at[chat_id] = now
                self._global_outbound.append(now)
        transport = self._transport or TelegramTransport(self.token, client=client)
        if files:
            return await transport.call(method, payload, files=files)
        return await transport.call(method, payload)

    async def _send(
        self, client: httpx.AsyncClient, chat_id: int, text: str, *, markup: dict | None = None,
        protect: bool = False,
    ) -> None:
        parts = split_telegram_text(text)
        for index, part in enumerate(parts):
            payload: dict[str, Any] = {
                "chat_id": chat_id,
                "text": part,
                "link_preview_options": {"is_disabled": True},
            }
            if markup and index == len(parts) - 1:
                payload["reply_markup"] = markup
            if protect:
                payload["protect_content"] = True
            await self._telegram_call(client, "sendMessage", payload)

    async def _menu(
        self, client: httpx.AsyncClient, chat_id: int, section: str | None = None,
        *, offer_portfolio_link: bool = False,
    ) -> None:
        cancel_guided(self.state, chat_id)
        text, markup = menu_content(self.web_url, section, offer_portfolio_link=offer_portfolio_link)
        await self._send(
            client,
            chat_id,
            text,
            markup=markup,
        )

    async def _show_portfolio(self, client: httpx.AsyncClient, chat_id: int) -> None:
        if not portfolio_link_available(self.settings):
            await self._menu(client, chat_id, "portfolio")
            return
        cancel_guided(self.state, chat_id)
        _, buttons = menu_content(self.web_url, "portfolio")
        try:
            summary = await asyncio.to_thread(read_linked_cash, self.settings, self._bot_id, chat_id)
        except (SQLAlchemyError, ValueError, TimeoutError) as exc:
            logger.warning("Telegram Cash read failed: %s", type(exc).__name__)
            await self._send(client, chat_id, "Chưa đọc được Danh mục. Bạn có thể mở Danh mục trên web.",
                             markup=buttons)
            return
        if summary is None:
            await self._menu(client, chat_id, "portfolio", offer_portfolio_link=True)
            return
        await self._send(client, chat_id, cash_message(summary), markup=buttons, protect=summary.status == "ok")

    async def _ask_portfolio_agent(
        self, client: httpx.AsyncClient, chat_id: int, question: str | None,
    ) -> None:
        if not portfolio_link_available(self.settings):
            await self._menu(client, chat_id, "portfolio")
            return
        cancel_guided(self.state, chat_id)
        if not question:
            await self._send(client, chat_id, "Bạn gửi lại câu hỏi về danh mục để mình xử lý nhé.")
            return
        if len(question) > 1000:
            await self._send(client, chat_id, "Bạn rút gọn câu hỏi dưới 1.000 ký tự nhé.")
            return
        try:
            response = await client.post(
                f"{self._api_root}/api/v1/integrations/telegram/portfolio-agent",
                headers={"X-Astrofi-Telegram-Key": portfolio_service_key(self.token)},
                json={"chat_id": chat_id, "question": question},
                timeout=self.settings.telegram_query_timeout_seconds,
                follow_redirects=False,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError, TimeoutError) as exc:
            logger.warning("Telegram portfolio agent failed: %s", type(exc).__name__)
            await self._send(client, chat_id, "Chưa xử lý được câu hỏi danh mục. Bạn thử lại sau.")
            return
        if payload.get("status") == "unlinked":
            await self._menu(client, chat_id, "portfolio", offer_portfolio_link=True)
            return
        if payload.get("status") == "consent_required":
            await self._send(
                client, chat_id,
                "Để Gemini phân tích danh mục, bạn mở Chat Astro Fi, bật "
                "“Dùng danh mục của tôi” và xác nhận cho phép gửi mã, tỷ trọng khi cần. "
                "Lựa chọn áp dụng cho cả Web và chat riêng này.",
                markup={"inline_keyboard": [[{
                    "text": "Mở Chat Astro Fi", "url": self.web_url + "/chat",
                }]]},
            )
            return
        _, buttons = menu_content(self.web_url, "portfolio")
        if payload.get("status") == "account_required":
            await self._send(
                client, chat_id, "Telegram cần một tiểu khoản Cash hoặc một bản lưu SSI duy nhất. "
                "Bạn có thể chọn tiểu khoản trên Web.", markup=buttons,
            )
            return
        text = portfolio_agent_message(payload["result"])
        await self._send(client, chat_id, text, markup=buttons, protect=True)

    async def _link_portfolio(self, client: httpx.AsyncClient, chat_id: int) -> None:
        if not portfolio_link_available(self.settings):
            await self._menu(client, chat_id, "portfolio")
            return
        cancel_guided(self.state, chat_id)
        try:
            challenge, code = await asyncio.to_thread(create_portfolio_link, self.settings, self._bot_id, chat_id)
        except TelegramAlreadyLinked:
            await self._send(client, chat_id, "Đã liên kết tài khoản Astro Fi. Gõ /portfolio để xem Danh mục.",
                             markup={"inline_keyboard": [[{"text": "Quản lý liên kết", "url": self.web_url + "/account"}]]})
            return
        except (SQLAlchemyError, ValueError) as exc:
            logger.warning("Telegram account link failed: %s", type(exc).__name__)
            await self._send(client, chat_id, "Chưa tạo được liên kết Astro Fi. Bạn có thể thử lại sau.")
            return
        await self._send(
            client, chat_id,
            "Liên kết tài khoản Astro Fi\n\n"
            f"Mã xác nhận: {code}\n"
            "Mở trang Astro Fi bên dưới, đăng nhập đúng tài khoản và nhập mã này để xác nhận. "
            "Mã dùng một lần trong 10 phút.",
            markup={"inline_keyboard": [[{
                "text": "Xác nhận trên Astro Fi", "url": self.web_url + "/account?telegram_link=" + challenge,
            }]]},
            protect=True,
        )

    async def _prompt_for_ticker(
        self, client: httpx.AsyncClient, chat_id: int, command: str,
    ) -> None:
        prompt = begin_guided(self.state, chat_id, command)
        parent_menu = (
            {"text": "Quay lại Tin tức", "callback_data": "astro:news"}
            if command in {"/news saved", "/news live"}
            else {"text": "Quay lại menu", "callback_data": "astro:menu"}
        )
        await self._send(
            client, chat_id, prompt.reply or "Bạn muốn xem mã nào?",
            markup={"inline_keyboard": [[parent_menu]]},
        )

    async def _read_report_catalog(
        self, client: httpx.AsyncClient, chat_id: int,
    ) -> list[dict] | None:
        try:
            binding = self.state.ensure_backend_conversation(
                str(chat_id), secrets.token_urlsafe(32),
            )
            return ready_reports(await financial_catalog_backend(
                client, self._api_root, capability=binding.capability,
            ))
        except (httpx.HTTPError, BackendQueryError, TelegramStateError):
            await self._send(
                client, chat_id, "Danh mục báo cáo tạm thời chưa đọc được. Bạn có thể thử lại.",
            )
            return None

    async def _show_report_catalog(
        self, client: httpx.AsyncClient, chat_id: int, search: str = "", offset: int = 0,
    ) -> None:
        reports = await self._read_report_catalog(client, chat_id)
        if reports is None:
            return
        tickers = (matching_report_tickers(reports, search) if search
                   else sorted({report["ticker"] for report in reports}))
        if search and len(tickers) == 1:
            cancel_guided(self.state, chat_id)
            ticker = tickers[0]
            matching = sorted(
                (report for report in reports if report["ticker"] == ticker),
                key=report_sort_key, reverse=True,
            )
            page_size = 6
            offset = min(offset // page_size, (len(matching) - 1) // page_size) * page_size
            keyboard = [[{
                "text": report_label(report)[:100],
                "callback_data": f"astro:report:{report_choice_key(report)}",
            }] for report in matching[offset:offset + page_size]]
            rows = self._report_pages(ticker, len(matching), offset, page_size)
            prompt = f"Báo cáo đang có của {ticker}. Chọn bản bạn muốn hỏi."
        else:
            begin_guided(self.state, chat_id, "/reports")
            page_size = 12
            offset = min(offset // page_size, max(0, (len(tickers) - 1) // page_size)) * page_size
            choices = [{
                "text": ticker, "callback_data": f"astro:reports:{ticker}:0",
            } for ticker in tickers[offset:offset + page_size]]
            keyboard = [choices[index:index + 3] for index in range(0, len(choices), 3)]
            # Ambiguous company names can be narrowed by entering the exact ticker.
            rows = self._report_pages("all", len(tickers), offset, page_size) if not search else []
            prompt = (
                "Chọn mã bên dưới hoặc nhập mã hoặc tên công ty."
                if tickers else
                "Chưa tìm thấy mã có báo cáo phù hợp. Bạn có thể nhập mã khác."
                if search else "Kho hiện chưa có báo cáo sẵn sàng."
            )
        await self._send(client, chat_id, prompt, markup={"inline_keyboard": [
            *keyboard, *rows,
            [{"text": "Quay lại kho báo cáo" if search else "Quay lại Báo cáo tài chính",
              "callback_data": "astro:reports" if search else "astro:financial"}],
        ]})

    @staticmethod
    def _report_pages(subject: str, total: int, offset: int, size: int) -> list[list[dict]]:
        navigation = []
        if offset:
            navigation.append({
                "text": "Trang trước", "callback_data": f"astro:reports:{subject}:{offset - size}",
            })
        if offset + size < total:
            navigation.append({
                "text": "Trang sau", "callback_data": f"astro:reports:{subject}:{offset + size}",
            })
        return [navigation] if navigation else []

    async def _select_catalog_report(
        self, client: httpx.AsyncClient, chat_id: int, key: str,
    ) -> None:
        reports = await self._read_report_catalog(client, chat_id)
        if reports is None:
            return
        selected = next((report for report in reports if report_choice_key(report) == key), None)
        if selected is None:
            cancel_guided(self.state, chat_id)
            await self._send(client, chat_id, "Báo cáo này không còn trong danh mục hiện tại.",
                             markup={"inline_keyboard": [[{
                                 "text": "Xem báo cáo đang có", "callback_data": "astro:reports",
                             }]]})
            return
        self.state.set_pending_report(chat_id, selected["document_id"])
        ticker = selected["ticker"]
        await self._send(
            client, chat_id,
            f"Đã chọn {ticker} · {report_label(selected)}. Bạn muốn hỏi gì về báo cáo này?",
            markup={"inline_keyboard": [[{
                "text": "Chọn báo cáo khác", "callback_data": f"astro:reports:{ticker}:0",
            }]]},
        )

    async def _show_source(
        self, client: httpx.AsyncClient, chat_id: int, key: str, *, download: bool = False,
    ) -> None:
        source = self.state.pdf_source(chat_id, key)
        if source is None:
            await self._send(
                client, chat_id, "Nguồn này đã hết hạn hoặc thuộc cuộc trò chuyện khác."
            )
            return
        save_pdf = {"inline_keyboard": [[
            {"text": "Tải PDF gốc", "callback_data": "astro:document:" + key},
        ]]}
        try:
            if download:
                data = await fetch_pdf(client, self._api_root, source)
                await self._telegram_call(
                    client, "sendDocument",
                    {"chat_id": chat_id, "caption": source["description"][:850]},
                    files={"document": ("bao-cao-tai-chinh.pdf", data, "application/pdf")},
                )
                return
            source = await upgrade_legacy_source(client, self._api_root, source)
            previews = await asyncio.gather(*(
                fetch_preview(client, self._api_root, source, ref)
                for ref in source["references"]
            ))
            image = await asyncio.to_thread(render_source_image, previews)
            caption = source["description"][:850]
            if source["related"]:
                caption += "\nĐoạn tham khảo · chưa đủ căn cứ xác nhận đáp án."
            if not image.highlighted:
                caption += "\nĐã xác định trang. Chưa có vị trí để khoanh vùng."
            await self._telegram_call(
                client, "sendPhoto", {"chat_id": chat_id, "caption": caption,
                                      "reply_markup": save_pdf},
                files={"photo": (f"nguon-trang-{image.page}.png", image.png, "image/png")},
            )
        except (httpx.HTTPError, BackendQueryError):
            await self._send(
                client, chat_id,
                "Chưa tải được PDF gốc. Bạn có thể hỏi lại để lấy nguồn mới."
                if download else "Chưa xem được ảnh trang nguồn. Bạn vẫn có thể mở PDF gốc.",
                markup=None if download else save_pdf,
            )

    def _source_buttons(self, chat_id: int, result: dict, capability: str) -> list[list[dict]]:
        rows = []
        groups = source_groups(result)
        for group in groups:
            key = secrets.token_hex(6)
            self.state.save_pdf_source(chat_id, key, {
                **group,
                "conversation_id": result["conversation_id"], "capability": capability,
            })
            label = "Xem bằng chứng"
            if group["related"]:
                label = "Xem đoạn tham khảo"
            if len(groups) > 1:
                label += f" · Trang {group['page']} · {group['title'][:30]}"
            rows.append([{
                "text": label, "callback_data": "astro:pdf:" + key,
            }])
        return rows

    async def _backend_status(self, client: httpx.AsyncClient) -> str:
        try:
            health, ready = await asyncio.gather(
                *(
                    client.get(self._api_root + path, timeout=3)
                    for path in ("/api/v1/health", "/api/v1/ready")
                )
            )
            health.raise_for_status()
            if ready.status_code != 200:
                return (
                    "Backend đang chạy; nguồn thị trường chưa sẵn sàng. Xem Connections trên web."
                )
            mode = ready.json().get("mode")
            label = (
                "SSI live"
                if mode == "live"
                else "snapshot"
                if mode == "database"
                else "dữ liệu mẫu"
            )
            return (
                f"Backend đang chạy · Chế độ: {label}.\n"
                "Thời điểm dữ liệu được ghi ở từng câu trả lời."
            )
        except (httpx.HTTPError, ValueError, AttributeError):
            return "Chưa kết nối được backend. Bạn thử lại sau."

    async def _cancel(
        self,
        client: httpx.AsyncClient,
        chat_id: int,
        nonce: str | None = None,
        *,
        before_update_id: int | None = None,
        silent_if_idle: bool = False,
        wait_for_stop: bool = False,
    ) -> None:
        guided = cancel_guided(self.state, chat_id) if nonce is None else False
        active = self._active.get(chat_id)
        if before_update_id is not None and (
            type(before_update_id) is not int or before_update_id < 0
        ):
            before_update_id = None
        if nonce and (not active or nonce != active[1]):
            await self._send(client, chat_id, "Không có câu hỏi tương ứng đang chạy.")
            return
        queued = 0
        if nonce is None:
            # Direct handler use is supported in tests and local adapters. Only
            # use the update cutoff when this control update was durably claimed.
            if before_update_id is not None:
                control = self.state.get_update(before_update_id)
                if control is None or control.status != "running":
                    before_update_id = None
            queued = self.state.cancel_pending_queries(
                chat_id, before_update_id=before_update_id
            )
        if not active:
            if queued:
                await self._send(client, chat_id, "Đã hủy câu hỏi đang chờ xử lý.")
            elif guided and not silent_if_idle:
                await self._send(client, chat_id, "Đã hủy bước nhập mã.")
            elif not silent_if_idle:
                await self._send(client, chat_id, "Không có câu hỏi tương ứng đang chạy.")
            return
        self._cancelled.add(active[1])
        active[0].cancel()
        if wait_for_stop:
            await asyncio.gather(active[0], return_exceptions=True)

    async def _new_conversation(self, client: httpx.AsyncClient, chat_id: int) -> bool:
        """Delete the old API history, then forget the private capability."""
        binding = self.state.get_backend_conversation(str(chat_id))
        try:
            if binding is not None:
                conversations = (
                    [{"id": binding.conversation_id}]
                    if binding.conversation_id
                    else await list_backend_conversations(
                        client, self._api_root, capability=binding.capability
                    )
                )
                for conversation in conversations:
                    identifier = conversation.get("id")
                    if not isinstance(identifier, str):
                        continue
                    for attempt in range(3):
                        try:
                            await delete_backend_conversation(
                                client,
                                self._api_root,
                                conversation_id=identifier,
                                capability=binding.capability,
                            )
                            break
                        except httpx.HTTPStatusError as exc:
                            if exc.response.status_code != 409 or attempt == 2:
                                raise
                            await asyncio.sleep(0.1 * (attempt + 1))
                self.state.clear_backend_conversation(str(chat_id))
            self.state.clear_context(str(chat_id))
            await self._send(
                client,
                chat_id,
                "Đã xóa ngữ cảnh cũ. Câu hỏi tiếp theo sẽ bắt đầu một phiên riêng mới.",
            )
            return True
        except (httpx.HTTPError, BackendQueryError, TelegramStateError, ValueError):
            logger.warning("Telegram conversation reset failed")
            await self._send(
                client,
                chat_id,
                "Chưa xóa được phiên cũ. Thử lại /new sau khi backend hoạt động.",
            )
            return False

    async def _conversation_for_chat(
        self, client: httpx.AsyncClient, chat_id: int
    ) -> tuple[str, str]:
        """Return (conversation id, capability), recovering interrupted creation."""
        binding = self.state.ensure_backend_conversation(
            str(chat_id), secrets.token_urlsafe(32)
        )
        if binding.conversation_id:
            return binding.conversation_id, binding.capability

        conversations = await list_backend_conversations(
            client, self._api_root, capability=binding.capability
        )
        if conversations:
            # The API returns these in most-recently-updated order. A null local
            # id only occurs while recovering a create whose response was lost.
            conversation_id = conversations[0]["id"]
        else:
            conversation_id = await create_backend_conversation(
                client, self._api_root, capability=binding.capability
            )
        self.state.set_backend_conversation_id(
            str(chat_id), conversation_id, binding.capability
        )
        return conversation_id, binding.capability

    async def handle_update(self, client: httpx.AsyncClient, update: dict[str, Any]) -> None:
        identity = self._identity(update)
        if identity is None:
            return
        chat_id, message = identity
        callback = update.get("callback_query")
        if isinstance(callback, dict):
            callback_id = callback.get("id")
            if not isinstance(callback_id, str):
                return
            with contextlib.suppress(TelegramError):
                await self._telegram_call(
                    client, "answerCallbackQuery", {"callback_query_id": callback_id}
                )
            data = str(callback.get("data") or "")
            if source_action := re.fullmatch(r"astro:(pdf|document):([a-f0-9]{12})", data):
                if self.limiter.allow(str(chat_id)):
                    await self._show_source(
                        client, chat_id, source_action[2], download=source_action[1] == "document",
                    )
                else:
                    await self._send(client, chat_id, "Bạn đã xem nhiều nguồn. Chờ một chút nhé.")
                return
            if re.fullmatch(r"astro:cancel:[a-f0-9]{12}", data):
                await self._cancel(client, chat_id, data.rsplit(":", 1)[1])
                return
            if report_page := REPORT_PAGE.fullmatch(data):
                subject, offset = report_page.groups()
                await self._show_report_catalog(
                    client, chat_id, "" if subject == "all" else subject, int(offset),
                )
                return
            if report_choice := REPORT_CHOICE.fullmatch(data):
                await self._select_catalog_report(client, chat_id, report_choice[1])
                return
            action = parse_callback_data(data)
            if action == "new_question":
                if not self.limiter.allow(str(chat_id)):
                    await self._send(
                        client,
                        chat_id,
                        "Đã đạt giới hạn lượt hỏi. Chờ khoảng một phút rồi thử lại.",
                    )
                    return
                await self._cancel(
                    client,
                    chat_id,
                    before_update_id=update.get("update_id"),
                    silent_if_idle=True,
                    wait_for_stop=True,
                )
                await self._new_conversation(client, chat_id)
                return
            if action == "reports":
                await self._show_report_catalog(client, chat_id)
            elif action in {"portfolio", "portfolio_link"}:
                if not self.limiter.allow(str(chat_id)):
                    await self._send(client, chat_id, "Đã đạt giới hạn lượt hỏi. Chờ khoảng một phút rồi thử lại.")
                    return
                if action == "portfolio_link":
                    await self._link_portfolio(client, chat_id)
                else:
                    await self._show_portfolio(client, chat_id)
            elif action in {"news_saved", "news_live"}:
                command = "/news saved" if action == "news_saved" else "/news live"
                await self._prompt_for_ticker(client, chat_id, command)
            elif action in {"price", "chart", "compare"}:
                await self._prompt_for_ticker(client, chat_id, f"/{action}")
            elif action:
                await self._menu(client, chat_id, None if action == "menu" else action)
            return
        else:
            text = message.get("text")
            if not isinstance(text, str) or not text.strip():
                await self._send(
                    client,
                    chat_id,
                    "Hiện bot nhận câu hỏi dạng văn bản. Dùng /help để xem hướng dẫn.",
                )
                return
        if contains_credentials(text):
            await self._send(
                client,
                chat_id,
                "Hãy nhập khóa API và OTP tại trang Kết nối SSI. Nếu bạn vừa gửi khóa vào chat, "
                "hãy thu hồi khóa ở nơi đã cấp.",
                markup={"inline_keyboard": [[{
                    "text": "Kết nối SSI", "url": self.web_url + "/connections",
                }]]},
            )
            return
        command = parse_command(text)
        if command.kind == "query" and _portfolio_agent_question(text):
            command = parse_command("/portfolio " + text)
        document_id = None
        if command.kind not in {"cancel", "new", "reset", "portfolio_news", "portfolio_agent"}:
            expanded, document_id = resolve_interaction(self.state, chat_id, text)
            if expanded:
                command = parse_command(expanded)
            elif document_id is None and command.command == "message":
                command = standalone_quote(text) or command
        if command.kind == "cancel":
            await self._cancel(client, chat_id, before_update_id=update.get("update_id"))
            return
        if command.kind == "reset":
            if not self.limiter.allow(str(chat_id)):
                await self._send(
                    client, chat_id, "Đã đạt giới hạn lượt hỏi. Chờ khoảng một phút rồi thử lại."
                )
                return
            await self._cancel(
                client,
                chat_id,
                before_update_id=update.get("update_id"),
                silent_if_idle=True,
                wait_for_stop=True,
            )
            await self._new_conversation(client, chat_id)
            return
        if command.kind == "new":
            if not self.limiter.allow(str(chat_id)):
                await self._send(
                    client, chat_id, "Đã đạt giới hạn lượt hỏi. Chờ khoảng một phút rồi thử lại."
                )
                return
            await self._cancel(
                client,
                chat_id,
                before_update_id=update.get("update_id"),
                silent_if_idle=True,
                wait_for_stop=True,
            )
            await self._new_conversation(client, chat_id)
            return
        if not self.limiter.allow(str(chat_id)):
            now = time.monotonic()
            if now - self._rate_notices.get(chat_id, 0) > 60:
                self._rate_notices = {
                    key: value for key, value in self._rate_notices.items() if now - value < 60
                }
                self._rate_notices[chat_id] = now
                await self._send(
                    client, chat_id, "Đã đạt giới hạn lượt hỏi. Chờ khoảng một phút rồi thử lại."
                )
            return
        if command.kind == "prompt" and command.pending_command:
            await self._prompt_for_ticker(client, chat_id, command.pending_command)
        elif command.kind == "menu":
            if command.menu_section == "portfolio":
                await self._show_portfolio(client, chat_id)
            else:
                await self._menu(client, chat_id, command.menu_section)
        elif command.kind == "financial_catalog":
            await self._show_report_catalog(client, chat_id, command.query or "")
        elif command.kind == "portfolio_news":
            days = command.news_days or 7
            await self._ask_portfolio_agent(
                client, chat_id, f"Phân tích danh mục của tôi và tìm tin liên quan trong {days} ngày qua",
            )
        elif command.kind == "portfolio_agent":
            await self._ask_portfolio_agent(
                client, chat_id, command.query or self._private_questions.pop(
                    (chat_id, update.get("update_id")), None,
                ),
            )
        elif command.kind == "chart":
            await self._send(
                client, chat_id, command.reply or "Mở biểu đồ trên Astro Fi.",
                markup={"inline_keyboard": [[{
                    "text": f"Mở biểu đồ {command.ticker}",
                    "url": self.web_url + command.route,
                }]]},
            )
        elif command.kind == "saved_news":
            try:
                rows = await saved_news_backend(client, self._api_root, ticker=command.ticker)
            except (httpx.HTTPError, BackendQueryError):
                await self._send(client, chat_id, "Chưa đọc được kho tin. Bạn có thể thử lại.")
                return
            lines = [f"Tin đã lưu về {command.ticker}"]
            if not rows:
                await self._send(
                    client, chat_id, f"{lines[0]}\nKho hiện chưa có bài phù hợp với mã này.",
                    markup={"inline_keyboard": [[
                        {"text": "Tìm trên web", "callback_data": "astro:news_live"},
                    ]]},
                )
                return
            if latest_date := source_date_label(rows[0].get("published_at")):
                lines.append(f"Bài mới nhất trong kho đăng lúc {latest_date}.")
            for row in rows:
                published = source_date_label(row.get("published_at")) or "Chưa rõ ngày đăng"
                lines.append(f"\n{row['title']}\n{row['source']} · {published}")
                if url := safe_public_source_url(row["url"]):
                    lines.append(url)
            await self._send(client, chat_id, "\n".join(lines))
        elif command.kind in {"status", "source"}:
            status = await self._backend_status(client)
            if command.kind == "source":
                status += (
                    "\n\nTin tức giữ nguồn và mức xác minh riêng, không mặc định là SSI. "
                    "Bạn có thể xem Danh mục Cash chỉ đọc trong chat riêng sau khi liên kết tài khoản Astro Fi."
                )
            await self._send(client, chat_id, status)
        elif command.kind == "error":
            await self._send(client, chat_id, command.reply or "Dùng /help để xem hướng dẫn.")
        elif command.kind == "watch":
            key = str(chat_id)
            if command.watch_action == "clear":
                self.state.clear_watchlist(key)
            elif command.watch_action == "remove" and command.ticker:
                self.state.remove_watchlist_ticker(key, command.ticker)
            elif command.watch_action == "add" and command.ticker:
                if (
                    self.state.add_watchlist_ticker(key, command.ticker)
                    == WatchlistResult.LIMIT_REACHED
                ):
                    await self._send(client, chat_id, "Danh sách theo dõi tối đa 20 mã.")
                    return
            symbols = self.state.list_watchlist(key)
            await self._send(
                client,
                chat_id,
                "Danh sách theo dõi: "
                + (", ".join(symbols) if symbols else "chưa có mã nào")
                + ".\nĐược lưu cho riêng bạn; chưa có cảnh báo tự động.",
            )
        elif command.kind == "query" and command.query:
            if _private_question(command.query):
                await self._show_portfolio(client, chat_id)
                return
            if chat_id in self._busy:
                await self._send(
                    client,
                    chat_id,
                    "Câu hỏi trước đang chạy. Dùng /cancel để dừng trước khi hỏi tiếp.",
                )
                return
            update_id = update.get("update_id")
            if type(update_id) is not int or update_id < 0:
                await self._send(client, chat_id, "Không xác định được mã update để lưu lượt hỏi.")
                return
            self._busy.add(chat_id)
            try:
                nonce = secrets.token_hex(6)
                task = asyncio.create_task(
                    self._run_query(
                        client,
                        chat_id,
                        command.query,
                        command.force_refresh,
                        nonce,
                        update_id=update_id,
                        price_ticker=command.ticker if command.command in {"/quote", "/price", "/refresh"} else None,
                        news_mode=command.news_mode,
                        document_id=document_id,
                    )
                )
                self._active[chat_id] = (task, nonce)
                try:
                    await task
                except asyncio.CancelledError:
                    if nonce not in self._cancelled:
                        raise
                    await self._finish_error(
                        client,
                        chat_id,
                        self._progress_messages.get(nonce),
                        "Đã hủy câu hỏi. Bạn có thể gửi câu hỏi mới.",
                    )
                finally:
                    self._cancelled.discard(nonce)
                    self._progress_messages.pop(nonce, None)
                    self._active.pop(chat_id, None)
            finally:
                self._busy.discard(chat_id)

    async def _run_query(
        self,
        client: httpx.AsyncClient,
        chat_id: int,
        question: str,
        force_refresh: bool,
        nonce: str,
        *,
        update_id: int,
        price_ticker: str | None,
        news_mode: Literal["live"] | None = None,
        document_id: str | None = None,
    ) -> None:
        if self._slots.locked():
            await self._send(
                client, chat_id, "Đang chờ lượt phân tích. Bạn vẫn có thể dùng /cancel."
            )
        async with self._slots:
            await self._answer(
                client,
                chat_id,
                question,
                force_refresh,
                nonce,
                update_id=update_id,
                price_ticker=price_ticker,
                news_mode=news_mode,
                document_id=document_id,
            )

    async def _answer(
        self,
        client: httpx.AsyncClient,
        chat_id: int,
        question: str,
        force_refresh: bool,
        nonce: str,
        *,
        update_id: int,
        price_ticker: str | None = None,
        news_mode: Literal["live"] | None = None,
        document_id: str | None = None,
    ) -> None:
        cached_only = bool(price_ticker and not force_refresh)
        result_message = await self._telegram_call(
            client,
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": (
                    "✦ Đang đọc báo giá SSI đã lưu…"
                    if cached_only
                    else "✦ Đã nhận câu hỏi · Đang chuyển tới bộ phân tích…"
                ),
                "reply_markup": {
                    "inline_keyboard": [
                        [{"text": "Hủy câu hỏi", "callback_data": f"astro:cancel:{nonce}"}]
                    ]
                },
            },
        )
        message_id = result_message.get("message_id") if isinstance(result_message, dict) else None
        if isinstance(message_id, int):
            self._progress_messages[nonce] = message_id
        last_progress = 0.0
        agents: list[str] = []

        async def progress(event: dict[str, Any]) -> None:
            nonlocal last_progress, agents
            if isinstance(event.get("agents"), list):
                agents = [
                    str(item)
                    for item in event["agents"]
                    if isinstance(item, str)
                    and item in {"news", "market", "synthesis", "financial"}
                ]
            routed = event.get("stage") == "routing" and event.get("state") == "completed"
            if not isinstance(message_id, int) or (
                not routed and time.monotonic() - last_progress < 1.2
            ):
                return
            label = str(event.get("label") or "Đang xử lý dữ liệu")[:250]
            names = {
                "news": "News",
                "market": "Market",
                "synthesis": "Tổng hợp",
                "financial": "Financial",
            }
            detail = "\nAgent: " + " → ".join(names[item] for item in agents) if agents else ""
            with contextlib.suppress(TelegramError):
                await self._telegram_call(
                    client,
                    "editMessageText",
                    {
                        "chat_id": chat_id,
                        "message_id": message_id,
                        "text": f"✦ {label}{detail}",
                        "reply_markup": {
                            "inline_keyboard": [
                                [{"text": "Hủy câu hỏi", "callback_data": f"astro:cancel:{nonce}"}]
                            ]
                        },
                    },
                )
            last_progress = time.monotonic()

        try:
            if price_ticker and cached_only:
                result = await cached_price_backend(
                    client, self._api_root, ticker=price_ticker, user_id=f"telegram:{chat_id}"
                )
            else:
                conversation_id, conversation_capability = await self._conversation_for_chat(
                    client, chat_id
                )
                turn_id = uuid5(
                    NAMESPACE_URL,
                    f"telegram:{self._bot_id}:{chat_id}:{conversation_id}:{update_id}",
                )
                result = await asyncio.wait_for(
                    query_backend(
                        client,
                        self._api_root,
                        question=question,
                        user_id=f"telegram:{chat_id}",
                        force_refresh=force_refresh,
                        news_mode=news_mode,
                        document_id=document_id,
                        progress=progress,
                        timeout_seconds=self.settings.telegram_query_timeout_seconds,
                        conversation_id=conversation_id,
                        client_turn_id=str(turn_id),
                        conversation_capability=conversation_capability,
                    ),
                    timeout=self.settings.telegram_query_timeout_seconds,
                )
                result["conversation_id"] = conversation_id
                if (price_ticker and result["status"] in {"partial", "insufficient_evidence"}
                        and not result.get("claims") and not result.get("clarification")):
                    with contextlib.suppress(httpx.HTTPError, BackendQueryError):
                        saved = await cached_price_backend(
                            client, self._api_root, ticker=price_ticker, user_id=f"telegram:{chat_id}"
                        )
                        if saved["status"] == "success" and saved.get("claims"):
                            result = {**saved, "status": "partial",
                                      "answer": "Chưa cập nhật được giá. " + saved["answer"]}
            rendered = render_answer(result, web_base_url=self.web_url, max_messages=4)
            if not cached_only:
                source_buttons = self._source_buttons(chat_id, result, conversation_capability)
                if source_buttons:
                    markup = rendered.reply_markup or {"inline_keyboard": []}
                    markup["inline_keyboard"] = source_buttons + markup.get("inline_keyboard", [])
                    rendered = replace(rendered, reply_markup=markup)
            for index, part in enumerate(rendered.parts):
                markup = rendered.reply_markup if index == len(rendered.parts) - 1 else None
                if index == 0 and isinstance(message_id, int):
                    await self._telegram_call(
                        client,
                        "editMessageText",
                        {
                            "chat_id": chat_id,
                            "message_id": message_id,
                            "text": part,
                            "link_preview_options": {"is_disabled": True},
                            "reply_markup": markup or {"inline_keyboard": []},
                        },
                    )
                else:
                    await self._send(client, chat_id, part, markup=markup)
        except (TimeoutError, httpx.HTTPError, BackendQueryError) as exc:
            category = exc.category if isinstance(exc, BackendQueryError) else type(exc).__name__
            logger.warning("Telegram backend query failed: %s", category)
            await self._finish_error(
                client,
                chat_id,
                message_id,
                self._query_failure_notice(exc),
            )

    @staticmethod
    def _query_failure_notice(exc: Exception) -> str:
        """Describe the failure without echoing provider or request diagnostics."""
        if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
            return (
                "Hết thời gian chờ trước khi backend trả câu trả lời cuối. "
                "Lượt này chưa có kết quả hoàn chỉnh; bạn có thể thử lại."
            )
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            if status == 409:
                return (
                    "Backend vẫn đang xử lý lượt trước nên chưa nhận câu hỏi này. "
                    "Chờ lượt đó xong hoặc dùng /cancel."
                )
            if status == 429:
                return "Backend đang giới hạn tốc độ. Chờ một chút rồi thử lại."
            if status >= 500:
                return (
                    "Chưa hoàn tất phân tích: backend đang gặp sự cố; lượt này chưa có "
                    "câu trả lời cuối. Thử lại sau."
                )
        if isinstance(exc, BackendQueryError):
            if exc.category == "frame_too_large":
                return (
                    "Kết quả vượt dung lượng nhận của bot. Bạn có thể rút ngắn khoảng thời gian "
                    "hoặc dùng /chart cùng mã cổ phiếu để xem biểu đồ."
                )
            if exc.category == "query_failed":
                return "Backend chưa hoàn tất phân tích; lượt này không có câu trả lời cuối."
            if exc.category in {"incomplete_stream", "invalid_stream", "invalid_frame"}:
                return "Luồng phân tích bị gián đoạn trước kết quả cuối. Bạn có thể thử lại."
        return (
            "Chưa hoàn tất phân tích. Không có câu trả lời thay thế khi thiếu dữ liệu. "
            "Bạn có thể hỏi lại hoặc mở Astro Fi trên web."
        )

    async def _finish_error(
        self, client: httpx.AsyncClient, chat_id: int, message_id: object, text: str
    ) -> None:
        if isinstance(message_id, int):
            await self._telegram_call(
                client,
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "text": text,
                    "reply_markup": {"inline_keyboard": []},
                },
            )
        else:
            await self._send(client, chat_id, text)

    def _status(self, state: str, **extra: object) -> None:
        self._status_snapshot = {"state": state, "updated_at": datetime.now(UTC).isoformat(), **extra}
        self._publish_status()

    def _publish_status(self) -> None:
        if self._status_snapshot is None:
            return
        try:
            failed_updates = self.state.failed_count()
        except sqlite3.Error:
            failed_updates = None
        path = self.state_path.with_suffix(".status.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({**self._status_snapshot, "failed_updates": failed_updates}),
            encoding="utf-8",
        )
        tmp.replace(path)

    def _safe_update(self, update: dict[str, Any]) -> dict[str, Any]:
        identity = self._identity(update)
        if not identity:
            return {"update_id": update["update_id"]}
        chat_id, message = identity
        callback = update.get("callback_query")
        if isinstance(callback, dict):
            data = str(callback.get("data") or "")
            if (
                parse_callback_data(data) is None
                and not re.fullmatch(r"astro:(?:cancel|pdf|document):[a-f0-9]{12}", data)
                and not REPORT_CHOICE.fullmatch(data)
                and not REPORT_PAGE.fullmatch(data)
            ):
                data = ""
            return {
                "update_id": update["update_id"],
                "callback_query": {
                    "id": callback.get("id"),
                    "from": {"id": chat_id},
                    "data": data,
                    "message": {"chat": {"id": chat_id, "type": "private"}},
                },
            }
        text = message.get("text")
        if isinstance(text, str) and contains_credentials(text):
            text = "OTP: 000000"  # Marker only; original secret is never persisted.
        elif isinstance(text, str):
            command = parse_command(text)
            if command.kind == "portfolio_news" or command.command == "/portfolio_news":
                days = command.news_days
                text = f"/portfolio_news {days or 0}"
            elif command.kind == "portfolio_agent" or _portfolio_agent_question(text):
                # Durable intake contains only a marker. After restart the user can resend.
                if len(self._private_questions) >= self.settings.telegram_queue_size:
                    self._private_questions.pop(next(iter(self._private_questions)))
                self._private_questions[(chat_id, update["update_id"])] = (
                    command.query or text
                )[:1001]
                text = "/portfolio_agent"
            elif _private_question(text):
                text = "/portfolio"  # Personal-account prose is not stored in the intake queue.
        return {
            "update_id": update["update_id"],
            "message": {
                "from": {"id": chat_id},
                "chat": {"id": chat_id, "type": "private"},
                "text": text if isinstance(text, str) else None,
            },
        }

    def _record_failed_update(self, update_id: int, code: str) -> None:
        self.state.fail_update(update_id, code)
        # A handler outcome does not advance the polling heartbeat.
        with contextlib.suppress(OSError):
            self._publish_status()

    async def _dispatch(self, client: httpx.AsyncClient, record: Any) -> None:
        try:
            await self.handle_update(client, record.payload)
        except asyncio.CancelledError:
            self._record_failed_update(record.update_id, "interrupted")
            raise
        except TelegramDeliveryUnknown:
            self._record_failed_update(record.update_id, "delivery_unknown")
            logger.warning("Telegram delivery uncertain; update will not be replayed")
        except Exception as exc:
            self._record_failed_update(record.update_id, type(exc).__name__)
            logger.warning("Telegram handler failed: %s", type(exc).__name__)
        else:
            self.state.complete_update(record.update_id)

    async def poll(self) -> None:
        lock = PollingLock(self.state_path.with_suffix(".lock"))
        if not lock.acquire():
            logger.warning("Telegram poller already running on this host; duplicate skipped")
            return
        tasks: set[asyncio.Task] = set()

        def finished(task: asyncio.Task) -> None:
            tasks.discard(task)
            if not task.cancelled() and task.exception() is not None:
                logger.warning("Telegram dispatch ended with a state failure")

        try:
            self.state.recover_interrupted()
            self.state.prune()
            async with (
                TelegramTransport(self.token) as transport,
                httpx.AsyncClient(follow_redirects=False) as client,
            ):
                self._transport = transport
                await transport.call("getMe", {})
                webhook = await transport.call("getWebhookInfo", {})
                if isinstance(webhook, dict) and webhook.get("url"):
                    self._status("webhook_conflict")
                    logger.warning(
                        "Existing Telegram webhook must be managed explicitly; polling not started"
                    )
                    return
                with contextlib.suppress(TelegramError):
                    await transport.call(
                        "setMyCommands",
                        {
                            "commands": [
                                {"command": command, "description": description}
                                for command, description in COMMANDS
                            ]
                        },
                    )
                backoff = 1
                last_prune = time.monotonic()
                while True:
                    if time.monotonic() - last_prune > 3600:
                        self.state.prune()
                        last_prune = time.monotonic()
                    while (control := self.state.claim_control_next()) is not None:
                        await self._dispatch(client, control)
                    while len(tasks) < self.settings.telegram_concurrency:
                        record = self.state.claim_next()
                        if record is None:
                            break
                        task = asyncio.create_task(self._dispatch(client, record))
                        tasks.add(task)
                        task.add_done_callback(finished)
                    try:
                        updates = await transport.get_updates(
                            offset=self.state.next_offset,
                            timeout_seconds=(
                                1
                                if self.state.pending_count() > len(tasks)
                                else self.settings.telegram_poll_timeout_seconds
                            ),
                            limit=min(100, self.settings.telegram_queue_size),
                            allowed_updates=["message", "callback_query"],
                        )
                        for update in updates:
                            update_id = update.get("update_id")
                            if type(update_id) is not int or update_id < 0:
                                continue
                            try:
                                self.state.enqueue_update(update_id, self._safe_update(update))
                            except QueueFull:
                                if tasks:
                                    await asyncio.wait(
                                        tasks, timeout=1, return_when=asyncio.FIRST_COMPLETED
                                    )
                                else:
                                    await asyncio.sleep(1)
                                break
                        self._status("polling", active_updates=len(tasks))
                        backoff = 1
                    except (TelegramUnauthorized, TelegramConflict) as exc:
                        self._status(exc.category)
                        logger.warning("Telegram polling stopped: %s", exc.category)
                        return
                    except TelegramError as exc:
                        self._status("reconnecting", error=exc.category)
                        await asyncio.sleep(min(60, max(backoff, exc.retry_after or 0)))
                        backoff = min(30, backoff * 2)
        except TelegramUnauthorized:
            self._status("unauthorized")
            logger.warning("Telegram token rejected; update local configuration")
        except asyncio.CancelledError:
            self._status("stopped")
            raise
        except Exception as exc:
            self._status("failed", error=type(exc).__name__)
            logger.warning("Telegram worker stopped: %s", type(exc).__name__)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._transport = None
            lock.release()


async def run_telegram_bot(settings: Settings) -> None:
    if not settings.telegram_enabled or not settings.telegram_bot_token.strip():
        return
    if not valid_bot_token(settings.telegram_bot_token):
        logger.warning("Telegram token format invalid; configure a local BotFather token")
        return
    await TelegramBot(settings).poll()
