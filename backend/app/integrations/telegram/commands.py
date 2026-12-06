"""Typed, side-effect-free parsing for the public Telegram adapter."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

CommandKind = Literal[
    "query",
    "menu",
    "prompt",
    "financial_catalog",
    "saved_news",
    "portfolio_news",
    "portfolio_agent",
    "status",
    "source",
    "chart",
    "watch",
    "cancel",
    "new",
    "reset",
    "error",
]
WatchAction = Literal["list", "add", "remove", "clear"]
MenuSection = Literal["ask", "financial", "market", "news", "watch", "help", "more", "portfolio"]
CallbackAction = Literal[
    "menu", "new_question", "ask", "financial", "market", "news", "watch", "help",
    "price", "chart", "compare", "more", "news_saved", "news_live", "reports", "portfolio", "portfolio_link",
]

_TICKER = re.compile(r"^[A-Za-z]{2,5}$")
_PERIOD = re.compile(r"^(?:1d|5d|7d|1w|2w|1m|3m|6m|1y|2y|5y)$", re.IGNORECASE)
_CHART_RANGES = {"1m", "3m", "1y", "all"}
_MAX_QUERY_LENGTH = 4000
_CALLBACKS: dict[str, CallbackAction] = {
    "astro:menu": "menu",
    "astro:new_question": "new_question",
    "astro:ask": "ask",
    "astro:financial": "financial",
    "astro:reports": "reports",
    "astro:market": "market",
    "astro:news": "news",
    "astro:news_saved": "news_saved",
    "astro:news_live": "news_live",
    "astro:watch": "watch",
    "astro:help": "help",
    "astro:price": "price",
    "astro:chart": "chart",
    "astro:compare": "compare",
    "astro:more": "more",
    "astro:portfolio": "portfolio",
    "astro:portfolio_link": "portfolio_link",
}

_GUIDED_PROMPTS = {
    "/reports": "Nhập mã hoặc tên công ty để xem kỳ báo cáo đang có.",
    "/price": "Bạn muốn xem giá mã nào? Gửi mã, ví dụ FPT.",
    "/quote": "Bạn muốn xem giá mã nào? Gửi mã, ví dụ FPT.",
    "/chart": "Bạn muốn xem biểu đồ mã nào? Gửi FPT hoặc FPT 3m.",
    "/news": "Bạn muốn xem tin về mã nào? Gửi mã, ví dụ FPT, hoặc gõ câu hỏi đầy đủ.",
    "/news saved": "Bạn muốn xem tin đã lưu về mã nào? Gửi mã, ví dụ FPT.",
    "/news live": "Bạn muốn tìm tin trên web về mã nào? Gửi mã, ví dụ FPT.",
    "/history": "Bạn muốn xem lịch sử giá mã nào? Gửi FPT hoặc FPT 1y.",
    "/compare": "Bạn muốn so sánh những mã nào? Gửi ít nhất hai mã, ví dụ FPT VCB.",
    "/technical": "Bạn muốn xem chỉ báo của mã nào? Gửi mã, ví dụ FPT.",
    "/refresh": "Bạn muốn cập nhật giá mã nào? Gửi mã, ví dụ FPT.",
    "/filings": "Bạn muốn xem công bố của mã nào? Gửi mã, ví dụ FPT.",
}


@dataclass(frozen=True, slots=True)
class CommandResult:
    """A parsed request the adapter can execute without interpreting raw text."""

    kind: CommandKind
    command: str
    query: str | None = None
    force_refresh: bool = False
    reply: str | None = None
    route: str | None = None
    ticker: str | None = None
    watch_action: WatchAction | None = None
    menu_section: MenuSection | None = None
    pending_command: str | None = None
    news_mode: Literal["live"] | None = None
    news_days: int | None = None


def _error(command: str, usage: str) -> CommandResult:
    return CommandResult(kind="error", command=command, reply=usage)


def _ticker(argument: str) -> str | None:
    """Accept one ordinary or space-separated ASCII ticker, never prose."""
    compact = re.sub(r"\s+", "", argument.strip())
    return compact.upper() if _TICKER.fullmatch(compact) else None


def standalone_quote(text: str) -> CommandResult | None:
    """Treat a single stock code outside a guided interaction as a saved-price request."""
    code = text.strip()
    if _TICKER.fullmatch(code) and code.casefold() not in {"hi", "hello", "hey", "alo", "ok"}:
        return parse_command(f"/quote {code}")
    return None


def _query(
    command: str, text: str, *, force_refresh: bool = False,
    news_mode: Literal["live"] | None = None,
) -> CommandResult:
    normalized = text.strip()
    if not normalized:
        return _error(command, f"Hãy nhập nội dung sau {command}.")
    if len(normalized) > _MAX_QUERY_LENGTH:
        return _error(command, "Câu hỏi quá dài. Vui lòng rút gọn dưới 4.000 ký tự.")
    return CommandResult(
        kind="query", command=command, query=normalized, force_refresh=force_refresh,
        news_mode=news_mode,
    )


def parse_command(text: str) -> CommandResult:
    """Parse a Telegram message into a typed action or shared-pipeline query.

    Plain text is preserved as a natural-language query. Slash commands have
    strict argument shapes so arbitrary uppercase words are never reinterpreted
    as a ticker.
    """
    raw = text.strip()
    if not raw.startswith("/"):
        return _query("message", raw)

    head, _, argument = raw.partition(" ")
    command = head.split("@", 1)[0].lower()
    argument = argument.strip()

    if not argument and command in _GUIDED_PROMPTS:
        return CommandResult(
            kind="prompt", command=command, pending_command=command,
            reply=_GUIDED_PROMPTS[command],
        )

    if command in {"/start", "/menu"}:
        return CommandResult(kind="menu", command=command)
    if command == "/help":
        return CommandResult(kind="menu", command=command, menu_section="help")
    if command == "/bctc":
        if not argument:
            return CommandResult(kind="menu", command=command, menu_section="financial")
        return _query(command, f"Theo báo cáo tài chính, {argument}")
    if command == "/reports" and len(argument) <= 120:
        return CommandResult(kind="financial_catalog", command=command, query=argument)
    if command in {"/status", "/source"}:
        if argument:
            return _error(command, f"{command} không nhận tham số.")
        return CommandResult(kind="status" if command == "/status" else "source", command=command)
    if command == "/portfolio":
        if argument:
            return CommandResult(kind="portfolio_agent", command=command, query=argument)
        return CommandResult(kind="menu", command=command, menu_section="portfolio")
    if command == "/portfolio_news":
        if argument and (not re.fullmatch(r"[1-9]\d?", argument) or int(argument) > 30):
            return _error(
                command, "Dùng /portfolio_news hoặc /portfolio_news 14 để xem tin theo số ngày.",
            )
        return CommandResult(kind="portfolio_news", command=command, news_days=int(argument or "7"))
    if command == "/portfolio_agent":
        return CommandResult(kind="portfolio_agent", command=command)
    if command == "/cancel":
        if argument:
            return _error(command, "Dùng /cancel để dừng câu hỏi đang chạy.")
        return CommandResult(kind="cancel", command=command)
    if command == "/new":
        if argument:
            return _error(command, "Dùng /new để bắt đầu cuộc trò chuyện mới.")
        return CommandResult(kind="new", command=command)
    if command == "/reset":
        if argument:
            return _error(command, "Dùng /reset để bắt đầu cuộc trò chuyện mới.")
        return CommandResult(kind="reset", command=command)
    if command == "/watch":
        if not argument:
            return CommandResult(kind="watch", command=command, watch_action="list")
        lowered = argument.casefold()
        if lowered == "clear":
            return CommandResult(kind="watch", command=command, watch_action="clear")
        action, separator, remainder = argument.partition(" ")
        if action.casefold() in {"remove", "del", "xoa", "xoá"}:
            symbol = _ticker(remainder) if separator else None
            if symbol:
                return CommandResult(
                    kind="watch", command=command, ticker=symbol, watch_action="remove"
                )
            return _error(command, "Dùng /watch FPT, /watch remove FPT hoặc /watch clear.")
        symbol = _ticker(argument)
        if symbol:
            return CommandResult(kind="watch", command=command, ticker=symbol, watch_action="add")
        return _error(command, "Dùng /watch FPT, /watch remove FPT hoặc /watch clear.")

    if command in {"/price", "/quote", "/technical", "/refresh"}:
        symbol = _ticker(argument)
        if not symbol:
            usage = {
                "/price": "Dùng /price FPT (cũng có thể dùng /quote FPT).",
                "/quote": "Dùng /quote FPT để hỏi giá gần nhất.",
                "/technical": "Dùng /technical FPT để hỏi các chỉ báo có sẵn.",
                "/refresh": "Dùng /refresh FPT để đọc lại dữ liệu qua query pipeline.",
            }[command]
            return _error(command, usage)
        if command == "/technical":
            return _query(command, f"Phân tích kỹ thuật của {symbol}")
        refresh = command != "/quote"
        prompt = (
            f"Cập nhật giá đóng cửa phiên gần nhất của {symbol}" if refresh
            else f"Giá gần nhất của {symbol}"
        )
        return CommandResult(kind="query", command=command, query=prompt, ticker=symbol, force_refresh=refresh)

    if command == "/history":
        tokens = argument.split()
        if not tokens:
            return _error(command, "Dùng /history FPT hoặc /history FPT 1y.")
        has_period = len(tokens) >= 2 and bool(_PERIOD.fullmatch(tokens[-1]))
        symbol_text = " ".join(tokens[:-1]) if has_period else argument
        period = tokens[-1].lower() if has_period else None
        symbol = _ticker(symbol_text)
        if not symbol or (len(tokens) > 1 and not has_period):
            return _error(command, "Dùng /history FPT hoặc /history FPT với kỳ như 1m, 6m, 1y.")
        suffix = f" trong {period}" if period else ""
        return _query(command, f"Lịch sử giá đóng cửa của {symbol}{suffix}")

    if command == "/chart":
        tokens = argument.lower().split()
        chart_range = tokens.pop() if len(tokens) > 1 and tokens[-1] in _CHART_RANGES else None
        symbol = (
            _ticker(" ".join(tokens))
            if len(tokens) == 1 or all(len(part) == 1 for part in tokens)
            else None
        )
        if not symbol:
            return _error(
                command, "Dùng /chart FPT hoặc /chart FPT 1m. Các kỳ hỗ trợ gồm 1m, 3m, 1y và all."
            )
        route = f"/asset/{symbol}"
        if chart_range:
            route += f"?range={chart_range}"
        return CommandResult(
            kind="chart",
            command=command,
            route=route,
            ticker=symbol,
            reply=(
                f"Mở biểu đồ giá và khối lượng của {symbol} trên Astro Fi. "
                "Trang mã hiển thị nguồn và phiên dữ liệu."
            ),
        )

    if command == "/compare":
        if "," in argument:
            parsed_tokens = [_ticker(part) for part in argument.split(",")]
        else:
            parsed_tokens = [part.upper() for part in argument.split()]
        if not 2 <= len(parsed_tokens) <= 5 or any(
            part is None or not _TICKER.fullmatch(part) for part in parsed_tokens
        ):
            return _error(
                command, "Dùng /compare FPT VCB (từ 2 đến 5 mã, cách nhau bằng dấu cách)."
            )
        tokens = [str(part) for part in parsed_tokens]
        if len(set(tokens)) != len(tokens):
            return _error(command, "Mỗi mã trong /compare chỉ nhập một lần.")
        return _query(command, "So sánh " + ", ".join(tokens))

    if command == "/news":
        parts = argument.split(maxsplit=1)
        mode = parts[0] if parts else ""
        value = parts[1] if len(parts) > 1 else ""
        mode = mode.casefold()
        if mode in {"saved", "live"}:
            if not value.strip():
                guided = f"{command} {mode}"
                return CommandResult(
                    kind="prompt", command=command, pending_command=guided,
                    reply=_GUIDED_PROMPTS[guided],
                )
            symbol = _ticker(value)
            if mode == "saved":
                if not symbol:
                    return _error(command, "Dùng /news saved FPT để xem tin đã lưu của một mã.")
                return CommandResult(kind="saved_news", command=command, ticker=symbol)
            return _query(
                command, f"Tìm trên web giúp tôi các tin tức mới nhất về {symbol or value}.",
                news_mode="live",
            )
        question = argument or "Tin tức thị trường chứng khoán Việt Nam mới nhất"
        if not re.search(r"\b(?:news|tin|tức|tuc|báo|bao)\b", question, re.IGNORECASE):
            question = f"Tin tức mới nhất về {question}"
        return _query(command, question)

    if command == "/filings":
        symbol = _ticker(argument)
        if not symbol:
            return _error(command, "Dùng /filings FPT để hỏi query pipeline về công bố của mã.")
        return _query(command, f"Tìm công bố chính thức gần đây về {symbol}")

    if command == "/market":
        if argument:
            return _error(command, "Dùng /market để hỏi về dữ liệu thị trường đang có.")
        return _query(command, "Tóm tắt thị trường theo dữ liệu hiện có")

    if command == "/top":
        direction = argument.casefold()
        prompts = {
            "": "Tìm các mã có biến động nổi bật trong dữ liệu thị trường hiện có",
            "tăng": "Tìm các mã tăng nổi bật trong dữ liệu thị trường hiện có",
            "up": "Tìm các mã tăng nổi bật trong dữ liệu thị trường hiện có",
            "gainers": "Tìm các mã tăng nổi bật trong dữ liệu thị trường hiện có",
            "giảm": "Tìm các mã giảm nổi bật trong dữ liệu thị trường hiện có",
            "down": "Tìm các mã giảm nổi bật trong dữ liệu thị trường hiện có",
            "losers": "Tìm các mã giảm nổi bật trong dữ liệu thị trường hiện có",
        }
        if direction not in prompts:
            return _error(command, "Dùng /top, /top tăng hoặc /top giảm.")
        return _query(command, prompts[direction])

    if command == "/ask":
        return _query(command, argument)

    return _error(command, "Lệnh chưa được hỗ trợ. Dùng /help để xem các lệnh khả dụng.")


def parse_callback_data(data: str) -> CallbackAction | None:
    """Resolve only fixed callback values; payloads cannot smuggle URLs/actions."""
    return _CALLBACKS.get(data)
