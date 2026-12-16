"""Separate an explicitly named public topic from an issuer with the same symbol."""
import re
from dataclasses import asdict

from app.contexts.news.application.planner import news_search_focus
from app.contexts.news.application.search_focus import fold_text
from app.contexts.news.domain.models import NewsQuery, NewsQueryFocus

_EVENT = r"(?:hoi nghi|thuong dinh|dien dan|hoi thao|to chuc quoc te|hiep dinh|cong nghe|tri tue nhan tao|mo hinh|tieu chuan|giai dau)"
_ISSUER = r"(?:ma|co phieu|chung khoan|doanh nghiep|cong ty|tap doan|co tuc|doanh thu|loi nhuan)"
_PUBLIC = re.compile(
    rf"(?:tin(?: tuc)?|thong tin)(?: moi(?: nhat)?)? (?:ve |cua )?"
    rf"(?:{_EVENT} )?([a-z]{{1,4}}\d{{1,2}})(?: hom nay)?"
)


def public_symbol_news(question: str) -> bool:
    """Only standalone public headlines. Never strip numbers from account questions."""
    return bool(
        re.fullmatch(r"[\w\s?!.,]+", question)
        and _PUBLIC.fullmatch(fold_text(question))
    )


def ambiguous_symbol(query: NewsQuery, literal: str) -> bool:
    match = _PUBLIC.fullmatch(fold_text(literal))
    return bool(
        match and query.tickers == [match[1].upper()]
        and query.request_operation in (None, "latest") and not query.unverified_hints
        and not re.search(rf"\b{_ISSUER}\b", fold_text(query.question))
    )


def topic_scope(query: NewsQuery, literal: str, *, empty_issuer=False) -> NewsQuery:
    if not query.tickers:
        return query
    original = fold_text(literal)
    text = fold_text(query.question)
    topics = []
    for ticker in query.tickers:
        symbol = re.escape(ticker.lower())
        if not re.search(rf"\b{symbol}\b", original):
            continue
        if re.search(rf"\b{_ISSUER} {symbol}\b|\b{symbol} (?:bao lai|bao lo|chia co tuc|phat hanh)\b", original):
            continue
        event = rf"\b{_EVENT}(?: cap cao| quoc te)? {symbol}\b"
        technology = rf"\b{symbol} (?:tao sinh|va tu dong hoa|(?:dang )?(?:anh huong|tac dong) (?:the nao )?(?:den|toi) (?:thi truong lao dong|viec lam|xa hoi))\b"
        if (re.search(event, original) or re.search(event, text)
                or re.search(technology, original)
                or (empty_issuer and ambiguous_symbol(query, literal))):
            topics.append(ticker)
    if not topics:
        return query
    remaining = [t for t in query.tickers if t not in topics]
    focus = NewsQueryFocus(**asdict(news_search_focus(query.question, remaining)))
    previous = query.search_focus or focus
    # Keep unrelated evidence constraints. Recompute issuer aliases and discovery queries.
    focus = previous.model_copy(update={
        "subject_groups": focus.subject_groups,
        "search_queries": focus.search_queries or (query.question,),
        "fallback_search_query": focus.fallback_search_query,
        "required_topic_groups": tuple(dict.fromkeys(
            [*previous.required_topic_groups, *((t,) for t in topics)]
        )),
        "require_topic_passage": True,
    })
    return query.model_copy(update={
        "tickers": remaining, "search_focus": focus,
        "literal_symbols": tuple(t for t in topics if any(c.isdigit() for c in t)),
        "topics": list(dict.fromkeys([*query.topics, *(t.lower() for t in topics)])),
    })
