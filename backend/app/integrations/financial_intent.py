"""Choose the source family without rewriting the user's question."""

import re
from typing import Literal

from app.contexts.news.application.disclosure_intent import corporate_disclosure_requested
from app.contexts.news.application.planner import requires_market, resolve_tickers
from app.integrations.financial_report_selection import fold

_STATEMENT = re.compile(
    r"\b(?:bctc|bao cao (?:tinh hinh )?tai chinh|bao cao ket qua (?:hoat dong |kinh doanh)|"
    r"bao cao (?:rieng|hop nhat|cong ty me)|"
    r"bang can doi(?: ke toan)?|bang luu chuyen tien te|luu chuyen tien (?:te|thuan)|"
    r"bang rui ro tien te|thuyet minh|chinh sach ke toan|co so lap bao cao|"
    r"financial statements?|balance sheet|"
    r"income statement|cash flow statement)\b"
)
_ACCOUNTING = re.compile(
    r"\b(?:tong (?:cong )?tai san|tai san (?:ngan|dai) han|tai san co dinh|no phai tra|"
    r"no (?:ngan|dai) han|von chu so huu|phai thu|phai tra|hang ton kho|"
    r"tien gui (?:khach hang|cua khach hang|tai)|"
    r"loi nhuan(?: gop| (?:truoc|sau) thue)?|lai (?:gop|rong)|doanh thu thuan|"
    r"chi phi (?:lai|thue)|thu nhap lai|gia tri hop ly|tien va cac khoan tuong duong tien|"
    r"phat hanh giay to co gia|chung khoan kinh doanh|total assets|net income)\b"
)
_NEWS = re.compile(
    r"\b(?:(?<!thong )tin (?:tuc|ve)|news|su kien|bao chi|ban tin|co gi moi)\b"
    r"|(?:^|[;?]|\b(?:xem|tim|doc|cap nhat|cho minh)\s+)\s*tin\b"
    r"|\b(?:khi nao|ngay nao|lich)\b[^?.!]*\b(?:cong bo|phat hanh)\b"
)
_MARKET = re.compile(
    r"\b(?:gia (?:co phieu|dong cua|mo cua|giao dich|cao nhat|thap nhat)|"
    r"gia (?:thi truong|hien tai)|khoi luong giao dich|von hoa|"
    r"chi so (?:rsi|macd)|rsi|macd|ohlc|vn index|stock price|trading volume)\b"
)
_PRICE = re.compile(r"\bgia\s+(?:cua\s+)?(?!tri\b|von\b|goc\b|dinh\b|han\b)([a-z0-9]{2,6})\b")
_JOIN = re.compile(r"[;?\n]|\b(?:va|dong thoi|kem theo|cung voi)\b")


def _normalized(question: str) -> str:
    return " ".join(fold(question).split())


def _market(question: str) -> bool:
    if _MARKET.search(question):
        return True
    return any(resolve_tickers(match[1].upper()) for match in _PRICE.finditer(question))


def classify_financial_intent(question: str) -> Literal["financial", "ordinary", "mixed"]:
    text = _normalized(question)
    report = bool(_STATEMENT.search(text) or _ACCOUNTING.search(text))
    if not report:
        return "ordinary"
    if (
        not _STATEMENT.search(text) and corporate_disclosure_requested(question)
        and not _market(text)
    ):
        return "ordinary"

    news = bool(_NEWS.search(text))
    market = _market(text)
    if news or market:
        parts = [part.strip() for part in _JOIN.split(text)]
        ordinary_parts = [part for part in parts if _NEWS.search(part) or _market(part)]
        if ordinary_parts and any(
            (_STATEMENT.search(part) or _ACCOUNTING.search(part)) and part not in ordinary_parts
            for part in parts
        ):
            return "mixed"
        # E.g. "Tin về báo cáo tài chính HPG" asks for news about a document.
        if news:
            return "ordinary"
        return "mixed"
    return "financial"


def is_new_ordinary_request(question: str) -> bool:
    """A new price/news request interrupts a pending report clarification."""
    text = _normalized(question)
    return bool(
        _market(text) or _NEWS.search(text) or requires_market(question)
        or corporate_disclosure_requested(question)
    )
