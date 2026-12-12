"""Bounded search expressions derived only from the current News request."""

from __future__ import annotations

import re

from app.contexts.news.application.planner import news_search_focus, resolve_tickers
from app.contexts.news.application.search_focus import SearchFocus, fold_text
from app.contexts.news.infrastructure.sources import NEWS_SOURCES

_SENSITIVE = re.compile(
    r"https?://|www\.|@|(?:\d[ .-]?){9,}|[A-Za-z0-9_-]{26,}|"
    r"\b(?:bearer|secret|password|api[ _-]?key|token|session|authorization|cookie|"
    r"mật khẩu|tài khoản|số điện thoại|địa chỉ|cccd|cmnd|mã otp|email|sđt|"
    r"mat khau|tai khoan|so dien thoai|dia chi|sdt|account|phone|otp|pin|access_token|"
    r"refresh_token|session_id|client_secret|private_key|apikey)\b",
    re.I,
)
_REQUEST = re.compile(
    r"\b(?:xin chào|bạn ơi|vui lòng|làm ơn|giúp (?:tôi|mình|tớ)|cho (?:tôi|mình|tớ)(?: biết)?|"
    r"(?:tra cứu|tìm(?: kiếm)?|tổng hợp|cập nhật)(?: trên (?:web|internet|mạng))?|"
    r"tin(?: tức)?(?: mới(?: nhất)?)?|thông tin|bài (?:báo|viết)|mới nhất|hôm nay|"
    r"(?:trong )?\d+ (?:giờ|ngày|tuần|tháng) (?:vừa )?(?:qua|gần đây)|"
    r"(?:có )?kế hoạch gì|liên quan (?:đến|tới)|bao nhiêu(?: phần trăm)?|"
    r"như thế nào|thế nào|ra sao|là gì|có gì mới|khi nào|"
    r"theo|trên|trong|về|của|giúp|có|và|đã|là|nào|gì|không|nhỉ|vậy)\b",
    re.I,
)
_PRESENTATION = re.compile(
    r"\b(?:(?:dẫn|kèm|trích dẫn|đưa|cung cấp|cho|gửi)(?: (?:mình|tôi))? "
    r"(?:link|nguồn|đường dẫn|bài gốc)|trình bày|định dạng)\b.*",
    re.I,
)
_TOKEN = re.compile(r"\d+(?:[.,/-]\d+)*%?|[\w]+(?:[-&][\w]+)*", re.UNICODE)
_MEDIA = re.compile(
    r"\b(?:"
    + "|".join(re.escape(s.name) for s in NEWS_SOURCES if s.source_type == "media")
    + r")\b",
    re.I,
)


def safe_expression(value: str) -> str:
    """Never forward a credential-shaped query to a search service or trace."""
    if _SENSITIVE.search(value):
        return ""
    return " ".join(value.split()[:16])[:160].strip()


def _remove_aliases(words: list[str], aliases: list[str]) -> tuple[list[str], str]:
    """Preserve original accents and capitalization for the issuer as written."""
    display = ""
    for alias in sorted(aliases, key=len, reverse=True):
        name = fold_text(alias).split()
        if not name:
            continue
        i = 0
        while i <= len(words) - len(name):
            span = words[i : i + len(name)]
            if fold_text(" ".join(span)).split() == name:
                display = display or " ".join(span)
                del words[i : i + len(name)]
            else:
                i += 1
    return words, display


def compact_queries(query, question: str, focus: SearchFocus) -> list[str]:
    """Keep task entities separate. Ignore historic articles and guessed answer terms."""
    text = getattr(query, "question", question)
    if _SENSITIVE.search(text):
        return []
    body = _REQUEST.sub(" ", _MEDIA.sub(" ", _PRESENTATION.sub("", text)))
    words = _TOKEN.findall(body)
    tickers = list(getattr(query, "tickers", ()))
    groups = focus.subject_groups
    if tickers:
        # A multi-issuer task can be narrowed to the issuers missing evidence.
        # Remove all originally named issuers before adding each missing one.
        all_tickers = list(dict.fromkeys([*tickers, *resolve_tickers(text, user_query=True)]))
        groups = news_search_focus(text, all_tickers).subject_groups
    subjects = []
    for group in groups:
        words, display = _remove_aliases(words, list(group))
        if not tickers or group[0].upper() in tickers:
            subjects.append((group[0], display or group[0]))
    if tickers and not subjects:
        subjects = [(ticker, ticker) for ticker in tickers]
    # Prefer literal multi-word topics from the plan over a long prose question.
    terms = " ".join(words)
    hints = []
    for phrase in [*getattr(query, "topics", ()), *getattr(query, "keywords", ())]:
        key = fold_text(phrase)
        if (
            2 <= len(key.split()) <= 7
            and f" {key} " in f" {fold_text(terms)} "
            and key not in {fold_text(hint) for hint in hints}
        ):
            hints.append(phrase)

    def shortened(limit: int) -> str:
        short = words[:limit]
        while short and short[-1].casefold() in {"tại", "ở", "với", "tháng", "quý", "ngày", "năm"}:
            short.pop()
        return " ".join(short)

    if not subjects:
        # Topic-only searches may concern an organization outside the ticker registry.
        variants = [shortened(12), *hints[:2]]
        if len(words) > 7:
            variants.append(shortened(7))
    else:
        variants = [f"{display} {shortened(10)}" for _, display in subjects]
        if len(subjects) == 1:
            symbol, display = subjects[0]
            variants.extend(f"{symbol} {hint}" for hint in hints[:2])
            if len(words) > 6:
                variants.append(f"{symbol} {shortened(6)}")
            if display.casefold() != symbol.casefold():
                variants.append(f"{symbol} {shortened(10)}")
            elif not words:
                variants.append(f"{symbol} tin mới")
    return list(dict.fromkeys(expr for v in variants if (expr := safe_expression(v))))[:4]


def verification_queries(text: str, focus: SearchFocus) -> list[str]:
    """For a rumor, keep the literal direction and try with and without the hint."""
    directions = [
        alias
        for group in focus.event_groups
        for alias in group
        if re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", text, re.I)
    ]
    action = max(directions, key=len, default="")
    amount = " ".join(focus.amount_literals[:1])
    variants = []
    for group in focus.subject_groups:
        stem = f"{group[0]} {action}".strip()
        variants.extend((f"{stem} {amount}".strip(), stem))
    return list(dict.fromkeys(expr for v in variants if (expr := safe_expression(v))))[:4]


def relevant_hit(queries: list[str], focus: SearchFocus, candidate: str) -> bool:
    """A matching ticker alone must not suppress a fallback for a specific event."""
    if focus.event_anchors or focus.required_topic_groups or focus.verification:
        return True  # Caller has already applied the stricter typed focus check.
    excluded = {"tin", "moi", "nhat", "tai", "ngay", "thang", "nam"}
    for group in focus.subject_groups:
        for alias in group:
            excluded.update(fold_text(alias).split())
    words = set(fold_text(candidate).split())
    terms = set(fold_text(queries[0]).split()) - excluded
    return len(terms & words) >= min(2, len(terms))
