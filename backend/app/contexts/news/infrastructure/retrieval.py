"""Lexical retrieval with point-in-time filters and source/event caps."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from zoneinfo import ZoneInfo

from app.contexts.news.application.focus_matching import (
    article_sentence_breaks,
    focus_match,
    phrase_in,
    scoped_topic_passages,
)
from app.contexts.news.application.planner import (
    _SECTOR_ALIASES,
    _STOP_WORDS,
    _TOPIC_ALIASES,
    _keywords,
    _search_intent_text,
    query_news_focus,
    resolve_tickers,
)
from app.contexts.news.application.ports import NewsRanker
from app.contexts.news.application.research_intent import query_news_intent
from app.contexts.news.application.search_focus import fold_text
from app.contexts.news.domain.models import NewsDocument, NewsQuery
from app.contexts.news.infrastructure.sources import is_article_url

_MAX_EVENT_DOCUMENTS = 2
_EXPANDED_DAYS = 30
_RELATED_DATE = re.compile(r"(?:^|\s)-\s*\d{2}-\d{2}-\d{4}")
_SCHOOL = re.compile(r"\b(?:thpt|thcs|truong hoc|truong pho thong|hoc sinh|schools?|under \d+)\b")
_EDUCATION_HEADLINE = re.compile(r"\b(?:dai hoc|sinh vien|universit(?:y|ies)|students?)\b")
_SPORT = re.compile(r"\b(?:bong ro|bong da|the thao|basketball|football|soccer|sports)\b")
_SPORT_COMPANY_EVENT = re.compile(
    r"\b(?:tai tro|doi tac|hop dong|dau tu|doanh thu|loi nhuan|co dong|"
    r"sponsor(?:ship)?|partnership|contract|investment|revenue|profit)\b"
)
_CORPORATE_HEADLINE = re.compile(
    r"\b(?:doanh thu|loi nhuan|kinh doanh|co dong(?! gop)|co tuc|tai chinh|niem yet|"
    r"von dieu le|phat hanh|chao ban|dau tu|hop dong|thau tom|sap nhap|"
    r"mo rong thi truong|ra mat (?:san pham|dich vu)|"
    r"earnings|revenue|profit|shareholders?|dividends?|invest(?:ment|s)|"
    r"contracts?|acquisitions?|mergers?)\b"
)
_BROAD_NEWS_WORDS = {"ban", "cap", "cho", "di", "minh", "nao", "nhat", "nhe", "oi", "toi", "tui"}
_GENERIC_QUERY_TERMS = {
    "about",
    "announcement",
    "announcements",
    "announced",
    "affect",
    "affects",
    "business",
    "businesses",
    "company",
    "companies",
    "corporate",
    "day",
    "days",
    "doanh",
    "enterprise",
    "enterprises",
    "expect",
    "expects",
    "expected",
    "forecast",
    "forecasts",
    "forecasting",
    "gan",
    "hieu",
    "impact",
    "impacts",
    "luc",
    "market",
    "markets",
    "nam",
    "near",
    "news",
    "nghiep",
    "recent",
    "sau",
    "stock",
    "stocks",
    "thang",
    "today",
    "truoc",
    "tuc",
    "viet",
    "week",
    "ngay",
    "from",
    "last",
    "past",
    "month",
    "months",
    "year",
    "years",
    "luu",
    "watch",
    "note",
    "notes",
    "caution",
    "chinh",
    "sach",
}
_MACRO_CONTEXT_TOPICS = {
    "interest rates",
    "fed policy",
    "inflation",
    "exchange rates",
    "oil",
    "commodities",
    "trade and tariffs",
    "china",
    "global growth",
    "geopolitics",
    "supply chains",
}
_MACRO_EXPOSURE_TERMS = {
    "bank",
    "banks",
    "borrow",
    "borrowing",
    "capital",
    "cost",
    "costs",
    "credit",
    "currency",
    "debt",
    "demand",
    "exchange",
    "export",
    "exports",
    "flow",
    "flows",
    "funding",
    "import",
    "imports",
    "inflation",
    "interest",
    "lending",
    "loan",
    "loans",
    "rate",
    "rates",
    "yield",
    "yields",
    "vnd",
    "von",
    "vay",
    "no",
    "ty",
    "gia",
    "xuat",
    "khau",
    "nhap",
    "chi",
    "phi",
    "lai",
    "suat",
}
_MACRO_LINK_TERMS = {
    "affect",
    "affects",
    "affected",
    "impact",
    "impacts",
    "transmit",
    "transmission",
    "through",
    "because",
    "due",
    "raise",
    "raises",
    "raised",
    "increase",
    "increases",
    "increased",
    "lower",
    "lowers",
    "lowered",
    "weigh",
    "weighs",
    "pressure",
    "anh",
    "huong",
    "tac",
    "dong",
    "truyen",
    "dan",
}
_QUERY_STOP_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "but",
    "by",
    "co",
    "cua",
    "cho",
    "dang",
    "de",
    "den",
    "duoc",
    "gi",
    "hay",
    "how",
    "in",
    "is",
    "it",
    "la",
    "lieu",
    "mai",
    "mot",
    "nao",
    "news",
    "of",
    "on",
    "or",
    "qua",
    "se",
    "the",
    "thi",
    "this",
    "tin",
    "to",
    "trong",
    "tu",
    "ve",
    "voi",
    "what",
    "when",
    "which",
    "who",
    "why",
    "will",
    "with",
    "xem",
    "y",
    "hom",
    "tuan",
    "today",
    "week",
    "latest",
    "moi",
    "nhat",
    "anh",
    "huong",
    "hien",
    "nay",
    "tuc",
    "gan",
    "day",
    "nhung",
    "thong",
    "happened",
    "happen",
    "affect",
    "affects",
    "impact",
    "impacts",
    "about",
    "show",
    "tell",
    "find",
    "recent",
    "current",
    "old",
    "event",
    "events",
    "still",
    "ongoing",
    "continue",
    "continues",
    "continued",
    "su",
    "kien",
    "cu",
    "con",
    "va",
    "gia",
    "phieu",
    "chung",
    "khoan",
    "ngan",
    "hang",
}


def _tokens(value: str) -> list[str]:
    folded = unicodedata.normalize("NFD", value.casefold())
    ascii_like = "".join(char for char in folded if unicodedata.category(char) != "Mn").replace(
        "đ", "d"
    )
    return re.findall(r"[a-z0-9]+", ascii_like)


def primary_search_text(document: NewsDocument) -> str:
    """Return the headline and lead, excluding a clearly embedded related-story list.

    Some retained publisher extracts put multiple date-prefixed recommendation
    links between the lead and the real article body. Those links are not evidence
    that the article is about the companies/topics they mention. The original
    text stays untouched; this view is only used to decide retrieval eligibility.
    """
    markers = list(_RELATED_DATE.finditer(document.text))
    body = document.text[: markers[0].start()] if len(markers) >= 2 else document.text
    return f"{document.title} {body}".strip()


def is_related_story_span(text: str) -> bool:
    """Whether an exact quote span starts or contains a publisher link-list date."""
    return bool(_RELATED_DATE.search(text))


def status_quote_span(text: str, quote: str | None) -> tuple[int, int] | None:
    """Find a retained status quote that does not cut through a grouped number.

    Frozen annotations can be stale or clipped while still being exact substrings
    of the retained article. Reject a quote whose first or last digit is separated
    from adjacent digits only by a thousands/decimal separator.
    """
    if not quote:
        return None
    for match in re.finditer(re.escape(quote), text):
        start, end = match.span()
        starts_inside_number = bool(quote[0].isdecimal() and re.search(r"\d[.,]\s*$", text[:start]))
        ends_inside_number = bool(quote[-1].isdecimal() and re.match(r"\s*[.,]\s*\d", text[end:]))
        if not starts_inside_number and not ends_inside_number:
            return start, end
    return None


def _title_key(title: str) -> str:
    ignored = {"tin", "news", "update", "latest", "moi", "nhat", "bao", "the", "a", "an"}
    terms = sorted({token for token in _tokens(title) if token not in ignored and len(token) > 1})
    return " ".join(terms) or "untitled"


def _event_group(document: NewsDocument) -> str:
    if document.event_id:
        return f"event:{document.event_id}"
    return f"headline:{_title_key(document.title)}"


def _window_anchor(document: NewsDocument):
    if (
        document.updated_at
        and document.published_at
        and document.updated_at > document.published_at
    ):
        return document.updated_at
    return document.published_at or document.updated_at


def _knowledge_time(document: NewsDocument):
    values = [
        value
        for value in (
            document.published_at,
            document.updated_at,
            document.first_seen_at,
            document.ingested_at,
            document.available_at,
        )
        if value is not None
    ]
    return max(values)


def _version_key(document: NewsDocument) -> tuple[str, str]:
    return document.source_id, document.canonical_url.casefold().rstrip("/")


def _deduplicate_versions(documents: Sequence[NewsDocument]) -> list[NewsDocument]:
    latest: dict[tuple[str, str], NewsDocument] = {}
    for document in documents:
        key = _version_key(document)
        existing = latest.get(key)
        if existing is None or _knowledge_time(document) > _knowledge_time(existing):
            latest[key] = document
    return list(latest.values())


def _ticker_match(
    document: NewsDocument,
    ticker: str,
    question: str | None = None,
) -> bool:
    return article_matches_ticker(document.title, document.text, ticker, question)


def article_matches_ticker(
    title: str, text: str, ticker: str, question: str | None = None,
) -> bool:
    """Apply the same issuer relevance rule to stored rows and research documents."""
    markers = list(_RELATED_DATE.finditer(text))
    body = text[:markers[0].start()] if len(markers) >= 2 else text
    resolved = set(resolve_tickers(f"{title} {body}"))
    normalized_ticker = ticker.upper()
    if normalized_ticker not in resolved:
        return False
    if (
        question is None
        and _SCHOOL.search(fold_text(body))
        and (_SPORT.search(fold_text(f"{title} {body}"))
             or re.search(r"\b(?:tu ket|ban ket|chung ket)\b", fold_text(title)))
        and not _SPORT_COMPANY_EVENT.search(fold_text(title))
    ):
        return False

    # A strongly identified headline issuer is the primary subject. A stray
    # historical mention in the body must not turn a subsidiary profile into
    # parent-company news. Permit secondary issuers only for an explicit
    # multi-issuer request and only when the retained article text names them.
    headline_issuers = set(resolve_tickers(title))
    if headline_issuers and normalized_ticker not in headline_issuers:
        requested_issuers = set(resolve_tickers(question or "", user_query=True))
        if len(requested_issuers) < 2:
            return False
    return True


def document_matches_ticker(
    document: NewsDocument,
    ticker: str,
    question: str | None = None,
) -> bool:
    """Whether article text identifies an issuer relevant to this request."""
    return _ticker_match(document, ticker, question)


def _topic_terms_match(document: NewsDocument, topics: set[str]) -> bool:
    if not topics:
        return False
    haystack = set(_tokens(f"{primary_search_text(document)} {' '.join(document.topics)}"))
    for topic in topics:
        aliases = (*_SECTOR_ALIASES.get(topic, ()), *_TOPIC_ALIASES.get(topic, ()))
        variants = [set(_tokens(alias)) for alias in (topic, *aliases)]
        if not any(terms and terms.issubset(haystack) for terms in variants):
            return False
    return True


def _query_terms(query: NewsQuery) -> set[str]:
    term_source = query.keywords if query.keywords else [_search_intent_text(query.question)]
    terms = set(_tokens(" ".join(term_source)))
    terms = {term for term in terms if not term.isdigit()}
    terms -= _STOP_WORDS | _QUERY_STOP_WORDS | _GENERIC_QUERY_TERMS
    terms -= {ticker.casefold() for ticker in query.tickers}
    if re.search(r"\bbạn[?.!\s]*$", query.question, re.IGNORECASE):
        terms.discard("ban")
    topic_aliases = [
        alias
        for topic in query.topics
        for alias in (
            topic,
            *_SECTOR_ALIASES.get(topic, ()),
            *_TOPIC_ALIASES.get(topic, ()),
        )
    ]
    topic_words = set(_tokens(" ".join(topic_aliases)))
    # "tức" is generic in "tin tức" but substantive in "cổ tức". Source/
    # presentation cleanup must not erase a requested dividend topic.
    if re.search(r"\bco tuc\b", _search_intent_text(query.question)):
        terms.add("tuc")
    return terms - topic_words


def _keyword_match(query_terms: set[str], document_terms: set[str]) -> bool:
    if not query_terms:
        return False
    overlap = len(query_terms & document_terms)
    # A single specific term remains useful for a short topic request. Longer
    # requests need at least two specific terms so shared words such as “business”
    # or “Vietnam” cannot fill a topical search with unrelated articles.
    return overlap >= min(2, len(query_terms))


def _country_is_linked(document: NewsDocument, query: NewsQuery) -> bool:
    country = document.country.strip().casefold()
    if country in {"vn", "vietnam", "viet nam", "vietnamese"}:
        return True
    text = primary_search_text(document)
    if any(
        re.search(pattern, text, re.IGNORECASE)
        for pattern in (r"\bvietnam\b", r"\bviet nam\b", r"\bvietnamese\b")
    ):
        return True
    resolved = set(resolve_tickers(text))
    return bool(resolved & set(query.tickers))


def _has_explicit_macro_context_link(document: NewsDocument, query: NewsQuery) -> bool:
    """Allow macro background only when the article itself links it to Vietnam.

    This lane is limited to mixed company-plus-macro questions. It does not
    turn a generic foreign macro headline into company news: the retained
    article must identify Vietnam and contain transmission/exposure language.
    """
    if not query.tickers or not (set(query.topics) & _MACRO_CONTEXT_TOPICS):
        return False
    text = f"{primary_search_text(document)} {' '.join(document.topics)}"
    folded_text = unicodedata.normalize("NFD", text.casefold())
    vietnam_in_text = bool(
        re.search(r"\b(?:vietnam|vietnamese|viet\s+nam|vietnams)\b", folded_text)
    )
    vietnam_source = document.country.strip().casefold() in {
        "vn",
        "vietnam",
        "viet nam",
        "vietnamese",
    }
    vietnam_linked = vietnam_in_text or vietnam_source
    if not vietnam_linked:
        return False
    tokens = set(_tokens(text))
    has_exposure = bool(tokens & _MACRO_EXPOSURE_TERMS)
    if not has_exposure:
        return False
    # Foreign reports must spell out both the Vietnam link and the causal or
    # transmission relationship. A domestic source can establish the Vietnam
    # context from its country metadata, but it still needs a concrete exposure.
    return vietnam_source or bool(tokens & _MACRO_LINK_TERMS)


def _matches_query(document: NewsDocument, query: NewsQuery) -> bool:
    focus = query_news_focus(query)
    if focus.required_phrases:
        return (not query.tickers or _country_is_linked(document, query)) and any(
            not is_related_story_span(span) and focus_match(focus, span)
            for span in re.split(r"(?<=[.!?])\s+|\n+", document.text)
        )
    if focus.require_topic_passage:
        if query.tickers and not _country_is_linked(document, query):
            return False
        start = 0
        passages = []
        for boundary in article_sentence_breaks(document.text):
            passages.append(document.text[start:boundary.start()])
            start = boundary.end()
        passages.append(document.text[start:])
        return bool(scoped_topic_passages(
            focus, document.title,
            ["" if is_related_story_span(span) else span for span in passages],
        ))
    if focus.event_anchors or focus.required_topic_groups:
        article = primary_search_text(document)
        if len(list(_RELATED_DATE.finditer(document.text))) >= 2:
            # The real body can resume after the publisher's recommendation list.
            article = f"{article}\n" + "\n".join(
                span for span in re.split(r"(?<=[.!?])\s+|\n+", document.text)
                if not is_related_story_span(span)
            )
        return (not query.tickers or _country_is_linked(document, query)) and focus_match(
            focus, article, event_required=False,
        )
    macro_context = _has_explicit_macro_context_link(document, query)
    focused_body = focus.verification and focus.subject_groups and any(
        focus_match(focus, span) and not is_related_story_span(span)
        for span in re.split(r"(?<=[.!?])\s+|\n+", document.text)
    )
    if focus.subject_groups and not focus_match(
        focus, primary_search_text(document), event_required=focus.verification,
    ) and not focused_body and not macro_context:
        return False
    query_text = unicodedata.normalize("NFD", query.question.casefold())
    document_text = unicodedata.normalize("NFD", primary_search_text(document).casefold())
    if re.search(r"\bfpt\s+telecom\b", query_text):
        if not re.search(r"\bfpt\s+telecom\b", document_text):
            return False
    keyword_terms = _query_terms(query)
    # A direct subject outside the domestic symbol/topic universe (e.g. a
    # named foreign company) is allowed to match its own retained evidence.
    # Broad date-only/macro requests and domestic issuer queries keep the
    # original Vietnam linkage guard; lexical relevance remains mandatory.
    direct_subject = not query.tickers and not query.topics and bool(keyword_terms)
    if not direct_subject and not _country_is_linked(document, query):
        return False
    ticker_linked = any(_ticker_match(document, ticker, query.question) for ticker in query.tickers)
    if query.tickers and not ticker_linked and not macro_context and not focused_body:
        return False
    if (
        ticker_linked and not _SPORT.search(fold_text(query.question))
        and _SPORT.search(fold_text(document.title))
        and _SCHOOL.search(fold_text(primary_search_text(document)))
        and not _SPORT_COMPANY_EVENT.search(fold_text(document.title))
    ):
        return False
    document_terms = set(_tokens(f"{primary_search_text(document)} {' '.join(document.topics)}"))
    matches_keyword = _keyword_match(keyword_terms, document_terms)
    matches_topic = _topic_terms_match(document, set(query.topics))
    if query.topics:
        return matches_topic and (matches_keyword or not keyword_terms)
    if keyword_terms:
        if focus.verification and focus.subject_groups and focus.event_groups:
            return True  # passed the stronger entity/event contract above
        return matches_keyword
    # Broad questions such as "what happened today?" intentionally use the
    # date lane as their topic. Entity-specific requests remain hard-filtered.
    return bool(query.tickers) or not query.topics


def _bm25_scores(query: NewsQuery, documents: Sequence[NewsDocument]) -> dict[str, float]:
    term_source = query.keywords if query.keywords else [query.question]
    raw_terms = _tokens(" ".join([*term_source, *query.tickers, *query.topics]))
    query_terms = [term for term in raw_terms if term not in _QUERY_STOP_WORDS]
    if not query_terms or not documents:
        return {document.id: 0.0 for document in documents}
    token_rows: list[list[str]] = []
    document_frequencies: Counter[str] = Counter()
    for document in documents:
        terms = _tokens(f"{primary_search_text(document)} {' '.join(document.topics)}")
        token_rows.append(terms)
        document_frequencies.update(set(terms))
    count = len(documents)
    average_length = sum(map(len, token_rows)) / max(count, 1)
    scores: dict[str, float] = {}
    for document, terms in zip(documents, token_rows, strict=True):
        frequencies = Counter(terms)
        score = 0.0
        for term in query_terms:
            frequency = frequencies.get(term, 0)
            if not frequency:
                continue
            df = document_frequencies[term]
            inverse = math.log(1 + (count - df + 0.5) / (df + 0.5))
            denominator = frequency + 1.5 * (1 - 0.75 + 0.75 * len(terms) / max(average_length, 1))
            score += inverse * (frequency * 2.5 / denominator)
        if query.tickers:
            score += 4.0 * sum(
                _ticker_match(document, ticker, query.question) for ticker in query.tickers
            )
        if query.topics and _topic_terms_match(document, set(query.topics)):
            score += 1.5
        anchor = _window_anchor(document)
        age_days = max((query.as_of - anchor).total_seconds() / 86400, 0) if anchor else 3650
        score += 0.15 / (1 + age_days / 7)
        scores[document.id] = score
    return scores


class BM25Retriever:
    """BM25 ranker for an already eligible candidate sequence."""

    def rank(self, query: NewsQuery, documents: Sequence[NewsDocument]) -> list[NewsDocument]:
        scores = _bm25_scores(query, documents)
        return sorted(
            documents,
            key=lambda document: (
                scores.get(document.id, 0.0),
                _window_anchor(document),
                document.id,
            ),
            reverse=True,
        )


def _date_is_quoted(value, quote: str) -> bool:
    local_day = value.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    forms = (
        local_day.strftime("%d/%m/%Y"),
        local_day.strftime("%d-%m-%Y"),
        local_day.strftime("%Y-%m-%d"),
        local_day.strftime("%d.%m.%Y"),
    )
    # Match complete date strings after punctuation normalization, while still
    # requiring the exact quote to be retained on the document.
    compact_quote = re.sub(r"\s+", "", quote.casefold())
    return any(re.sub(r"\s+", "", form.casefold()) in compact_quote for form in forms)


def _is_effective_background(document: NewsDocument, query: NewsQuery) -> bool:
    if (
        query.explicit_window and not _is_historical_current_status_query(query)
    ) or not query.include_background:
        return False
    if document.event_status not in {"announced", "active"}:
        return False
    if document.effective_from is None or document.effective_to is None:
        return False
    if not document.effective_from <= query.as_of <= document.effective_to:
        return False
    if not _exact_status_quote(document):
        return False
    quote = document.event_status_quote or ""
    return _date_is_quoted(document.effective_from, quote) and _date_is_quoted(
        document.effective_to, quote
    )


def _is_historical_current_status_query(query: NewsQuery) -> bool:
    """Whether an old publication is the anchor for a question about status now."""
    text = " ".join(_tokens(query.question))
    historical = bool(
        re.search(
            r"\b(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|"
            r"mot|hai|ba|bon|nam|sau|bay|tam|chin|muoi)\s+months?\s+ago\b|"
            r"\b(?:\d{1,2}|mot|hai|ba|bon|nam|sau|bay|tam|chin|muoi)\s+thang\s+truoc\b|"
            r"\bhalf (?:a )?year ago\b|\bnua nam truoc\b",
            text,
        )
    )
    status_now = any(
        phrase in text
        for phrase in (
            "con hieu luc",
            "con hieu qua",
            "still effective",
            "still in force",
            "still active",
            "still applies",
            "remain effective",
            "remains effective",
        )
    )
    return query.explicit_window and historical and status_now


def _exact_status_quote(document: NewsDocument) -> bool:
    return bool(
        status_quote_span(document.text, document.event_status_quote) is not None
        and not is_related_story_span(document.event_status_quote)
    )


def _historical_status_documents(
    query: NewsQuery,
    documents: Sequence[NewsDocument],
    *,
    start,
    end,
) -> tuple[list[NewsDocument], bool, bool]:
    """Return old query-matching anchors only when the linked event is active now.

    A point-in-time publication request for "six months ago" remains a publication
    window. When the user also asks whether the item still applies, however, keep
    that old publication window as the historical anchor and check linked exact
    status evidence through ``as_of``. No unlinked current article can fill the
    answer, and old uncorroborated announcements do not imply current effect.
    """
    components = _event_components(documents)
    selected: list[NewsDocument] = []
    saw_historical_anchor = False
    saw_terminal = False
    cutoff = query.as_of - timedelta(days=30)
    for component in components:
        anchors = [
            document
            for document in component
            if document.published_at is not None
            and start <= document.published_at < end
            and _matches_query(document, query)
        ]
        if not anchors:
            continue
        saw_historical_anchor = True
        assertions = [
            document
            for document in component
            if document.event_status != "unknown" and _exact_status_quote(document)
        ]
        if not assertions:
            continue
        latest_time = max(_assertion_time(document) for document in assertions)
        latest = [document for document in assertions if _assertion_time(document) == latest_time]
        latest_states = {document.event_status for document in latest}
        if latest_states & {"cancelled", "retracted", "completed"} or len(latest_states) != 1:
            saw_terminal = saw_terminal or bool(
                latest_states & {"cancelled", "retracted", "completed"}
            )
            continue
        if next(iter(latest_states)) not in {"announced", "active"}:
            continue

        current_proofs = [
            document
            for document in latest
            if (
                _assertion_time(document) >= cutoff
                or (
                    document.effective_from is not None
                    and document.effective_to is not None
                    and document.effective_from <= query.as_of <= document.effective_to
                    and _date_is_quoted(document.effective_from, document.event_status_quote or "")
                    and _date_is_quoted(document.effective_to, document.event_status_quote or "")
                )
            )
        ]
        if not current_proofs:
            continue
        # Include the queried historical story plus only the latest exact,
        # linked status proof(s); two-source cap is still enforced afterwards.
        for document in (*anchors, *current_proofs):
            if all(existing.id != document.id for existing in selected):
                selected.append(document)
    return selected, saw_historical_anchor, saw_terminal


def _as_of_documents(query: NewsQuery, documents: Sequence[NewsDocument]) -> list[NewsDocument]:
    eligible: list[NewsDocument] = []
    focus = query_news_focus(query)
    for document in documents:
        if (
            document.published_at is None
            or _knowledge_time(document) > query.as_of
            or not is_article_url(document.canonical_url)
        ):
            continue
        if document.annotation_known_at and document.annotation_known_at > query.as_of:
            document = document.model_copy(
                update={
                    "event_id": None,
                    "event_type": None,
                    "event_at": None,
                    "effective_from": None,
                    "effective_to": None,
                    "event_status": "unknown",
                    "event_status_quote": None,
                    "supersedes": [],
                    "related_document_ids": [],
                }
            )
        if (
            focus.require_topic_passage and document.event_status_quote
            and not scoped_topic_passages(focus, document.title, [document.event_status_quote])
        ):
            document = document.model_copy(update={
                "event_status": "unknown",
                "event_status_quote": None,
                "effective_from": None,
                "effective_to": None,
            })
        eligible.append(document)
    return eligible


def _apply_supersession(documents: Sequence[NewsDocument]) -> list[NewsDocument]:
    superseded = {item for document in documents for item in document.supersedes}
    return [document for document in documents if document.id not in superseded]


def _assertion_time(document: NewsDocument):
    """Publisher chronology orders assertions; crawl and annotation times do not."""
    if (
        document.updated_at
        and document.published_at
        and document.updated_at > document.published_at
    ):
        return document.updated_at
    return document.published_at


def _event_components(documents: Sequence[NewsDocument]) -> list[list[NewsDocument]]:
    parent = {document.id: document.id for document in documents}

    def find(item: str) -> str:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def union(left: str, right: str) -> None:
        if left in parent and right in parent:
            root_left, root_right = find(left), find(right)
            if root_left != root_right:
                parent[root_right] = root_left

    event_ids: dict[str, str] = {}
    for document in documents:
        if document.event_id:
            existing = event_ids.setdefault(document.event_id, document.id)
            union(existing, document.id)
        for related_id in (*document.related_document_ids, *document.supersedes):
            union(document.id, related_id)
    groups: dict[str, list[NewsDocument]] = defaultdict(list)
    for document in documents:
        groups[find(document.id)].append(document)
    return list(groups.values())


def _event_status_resolution(
    documents: Sequence[NewsDocument],
) -> tuple[set[str], set[str], set[str]]:
    """Return obsolete event-version IDs, tied-conflict IDs, and terminal IDs."""
    suppressed: set[str] = set()
    conflicted: set[str] = set()
    terminal: set[str] = set()
    for component in _event_components(documents):
        assertions = [
            document
            for document in component
            if document.event_status != "unknown" and _exact_status_quote(document)
        ]
        if not assertions:
            continue
        latest_day = max(_assertion_time(document).date() for document in assertions)
        latest = [
            document for document in assertions if _assertion_time(document).date() == latest_day
        ]
        states = {document.event_status for document in latest}
        if len(states) > 1:
            conflicted.update(document.id for document in latest)
        else:
            current_state = next(iter(states))
            if current_state in {"cancelled", "retracted", "completed"}:
                terminal.update(document.id for document in latest)
        # Once a source has a dated status assertion, older linked articles are
        # historical versions and cannot re-establish the prior state.
        suppressed.update(
            document.id
            for document in component
            if document not in latest and _assertion_time(document).date() < latest_day
        )
    return suppressed, conflicted, terminal


def _window_contains(query: NewsQuery, anchor, start, end) -> bool:
    if query.explicit_window:
        return start <= anchor < end
    return start <= anchor <= end


def _linked_recent_followups(
    query: NewsQuery,
    as_of_docs: Sequence[NewsDocument],
    relevant_context: Sequence[NewsDocument],
    *,
    start,
    end,
) -> list[NewsDocument]:
    event_ids = {document.event_id for document in relevant_context if document.event_id}
    relevant_ids = {document.id for document in relevant_context}
    linked_ids = {item for document in relevant_context for item in document.related_document_ids}
    linked_ids.update(
        item
        for document in as_of_docs
        for item in document.related_document_ids
        if document.id in relevant_ids
    )
    output: list[NewsDocument] = []
    for document in as_of_docs:
        anchor = _window_anchor(document)
        if (
            anchor is None
            or not _window_contains(query, anchor, start, end)
            or not _exact_status_quote(document)
        ):
            continue
        if query.tickers and not any(
            _ticker_match(document, ticker, query.question) for ticker in query.tickers
        ):
            continue
        linked = (
            bool(document.event_id and document.event_id in event_ids) or document.id in linked_ids
        )
        linked = linked or bool(set(document.related_document_ids) & relevant_ids)
        if linked:
            output.append(document)
    return output


def eligible_documents(
    query: NewsQuery,
    documents: Sequence[NewsDocument],
    *,
    window_start=None,
    window_end=None,
) -> tuple[list[NewsDocument], list[str]]:
    """Apply temporal/version/date/ticker/relevance rules before ranking."""
    warnings: list[str] = []
    query_folded = unicodedata.normalize("NFD", query.question.casefold())
    if not query.tickers and re.search(r"\bfpt\s+telecom\b", query_folded):
        warnings.append("news_instrument_unresolved")
    if any(document.published_at is None for document in documents):
        warnings.append("publication_time_unknown_excluded")
    if any(
        document.annotation_known_at is not None
        and document.annotation_known_at > query.as_of
        and (document.event_id or document.event_status != "unknown")
        for document in documents
    ):
        warnings.append("event_annotation_not_known_as_of_ignored")
    as_of_docs = _as_of_documents(query, documents)
    latest = _deduplicate_versions(as_of_docs)
    unsuperseded = _apply_supersession(latest)
    obsolete_assertions, conflicted_assertions, terminal_assertions = _event_status_resolution(
        latest
    )
    survivors = [document for document in unsuperseded if document.id not in obsolete_assertions]

    # The context set identifies recent follow-ups. Older entries in this set
    # never appear as current evidence unless they carry explicit effectiveness.
    relevant_context = [document for document in latest if _matches_query(document, query)]
    context_event_ids = {document.event_id for document in relevant_context if document.event_id}
    survivors = [
        document
        for document in survivors
        if _matches_query(document, query)
        or (
            document.event_id
            and document.event_id in context_event_ids
            and _exact_status_quote(document)
        )
    ]

    start = window_start or query.window_start
    end = window_end or query.window_end
    if _is_historical_current_status_query(query):
        historical, saw_anchor, saw_terminal = _historical_status_documents(
            query,
            latest,
            start=start,
            end=end,
        )
        if historical:
            warnings.append("historical_publication_window_with_current_status_check")
        elif saw_anchor:
            warnings.append("historical_status_without_current_proof_excluded")
        if saw_terminal:
            warnings.append("event_cancellation_or_retraction_applied_as_of")
        return historical, warnings

    recent: list[NewsDocument] = []
    for document in survivors:
        anchor = _window_anchor(document)
        if anchor is None or not _window_contains(query, anchor, start, end):
            continue
        # An old page updated recently is a follow-up only when an exact status
        # passage was retained. Its publication and update dates stay separate.
        if document.published_at and document.published_at < start:
            if (
                document.updated_at is None
                or document.updated_at < start
                or not _exact_status_quote(document)
            ):
                continue
            warnings.append("updated_old_item_included_with_update_time")
        recent.append(document)

    followups = _linked_recent_followups(
        query,
        survivors,
        relevant_context,
        start=start,
        end=end,
    )
    recent_ids = {document.id for document in recent}
    recent.extend(document for document in followups if document.id not in recent_ids)

    background = [
        document
        for document in survivors
        if document not in recent
        and _matches_query(document, query)
        and document.id not in conflicted_assertions
        and _is_effective_background(document, query)
    ]
    if any(
        document.event_status in {"announced", "active"}
        and document.effective_from is not None
        and document.effective_from <= query.as_of
        and not _is_effective_background(document, query)
        and (document.updated_at or document.published_at or query.as_of) < start
        for document in survivors
    ):
        warnings.append("ongoing_item_without_exact_effectiveness_quote_excluded")
    selected = [*recent, *background]
    if any(document.id in terminal_assertions for document in selected):
        warnings.append("event_cancellation_or_retraction_applied_as_of")
    if any(document.id in conflicted_assertions for document in selected):
        warnings.append("event_status_conflict_as_of")
    return selected, warnings


def _cap_by_event(
    query: NewsQuery,
    documents: Sequence[NewsDocument],
    ranked: Sequence[NewsDocument],
) -> list[NewsDocument]:
    by_id = {document.id: document for document in documents}
    ordered: list[NewsDocument] = []
    seen_ids: set[str] = set()
    for ranked_document in ranked:
        document = by_id.get(ranked_document.id)
        if document is None or document.id in seen_ids:
            continue
        seen_ids.add(document.id)
        ordered.append(document)

    selected: list[NewsDocument] = []
    group_counts: Counter[str] = Counter()
    origins: dict[str, set[str]] = defaultdict(set)

    def add_if_allowed(document: NewsDocument, *, first_per_event: bool) -> None:
        if len(selected) >= query.top_k:
            return
        group = _event_group(document)
        if first_per_event and group_counts[group] > 0:
            return
        if group_counts[group] >= _MAX_EVENT_DOCUMENTS:
            return
        if document.origin_group in origins[group]:
            return
        selected.append(document)
        group_counts[group] += 1
        origins[group].add(document.origin_group)

    focus = query_news_focus(query)
    if not focus.verification and query_news_intent(query).mode == "latest":
        # Apply issuer priority only to company-wide news. Read the user's
        # topic as well as typed keywords so an explicit school or other unit
        # request keeps its own subject even if the planner dropped a keyword.
        company_terms = set(_keywords(query.question, query.tickers, []))
        broad_issuer = (
            len(query.tickers) == 1
            and not (query.topics or focus.required_topic_groups or focus.event_anchors
                     or focus.required_phrases)
            and not (company_terms - _BROAD_NEWS_WORDS - _GENERIC_QUERY_TERMS - _QUERY_STOP_WORDS)
            and not (_query_terms(query) - _BROAD_NEWS_WORDS)
        )
        explicit_latest = re.search(
            r"\b(?:moi nhat|latest|most recent)\b", fold_text(query.question),
        )
        if broad_issuer or explicit_latest:
            def recency_key(document: NewsDocument):
                tier = 0
                if broad_issuer:
                    headline = fold_text(document.title)
                    headline_issuers = resolve_tickers(document.title)
                    if headline_issuers == query.tickers and _CORPORATE_HEADLINE.search(headline):
                        tier = 3
                    elif not (_SCHOOL.search(headline) or _EDUCATION_HEADLINE.search(headline)):
                        tier = 2 if headline_issuers == query.tickers else 1
                return tier, _window_anchor(document)

            # A freshly downloaded older article is still an older article.
            ordered.sort(key=recency_key, reverse=True)
            for document in ordered:
                add_if_allowed(document, first_per_event=True)
            for document in ordered:
                add_if_allowed(document, first_per_event=False)
            return sorted(selected, key=recency_key, reverse=True)

    # First pass prefers new events and, among them, origins not already
    # represented. This makes the limited result set cover distinct reporting
    # and independent publishers before using an event's second evidence slot.
    represented_origins: set[str] = set()
    for document in ordered:
        if len(selected) >= query.top_k:
            break
        if document.origin_group in represented_origins:
            continue
        before = len(selected)
        add_if_allowed(document, first_per_event=True)
        if len(selected) > before:
            represented_origins.add(document.origin_group)

    # If some events had only already-represented publishers, still include
    # their best document before considering a second report on another event.
    for document in ordered:
        if len(selected) >= query.top_k:
            break
        add_if_allowed(document, first_per_event=True)

    # Fill remaining capacity with at most one additional, independently
    # sourced report per event, retaining rank order within each pass.
    for document in ordered:
        if len(selected) >= query.top_k:
            break
        add_if_allowed(document, first_per_event=False)
    return selected


@dataclass(frozen=True, slots=True)
class NewsRetrievalResult:
    documents: list[NewsDocument]
    warnings: list[str]
    scores: dict[str, float]
    research_context: dict | None = None


def _source_reference(document: NewsDocument) -> tuple[str, str] | None:
    """Find one explicit program/project/contract identifier in retained text.

    These identities are derived for this request, never persisted as source
    annotations. An article naming several references is not a bridge that can
    silently merge those events. Common issuer/topic/month words are not keys.
    """
    text = unicodedata.normalize("NFD", primary_search_text(document).casefold())
    folded = "".join(c for c in text if unicodedata.category(c) != "Mn").replace("đ", "d")
    references = {
        (match.group(1), " ".join(match.group(2).split()))
        for match in re.finditer(
            r"\b(chuong trinh|du an|hop dong|goi thau|dot giao dich)\s+"
            r"(?:(?:so|ma|mang ten|ten)\s+)?"
            r"([a-z][a-z0-9]*(?:\s+[a-z]+){0,2}(?:[-/][a-z0-9]+)+)\b",
            folded,
        )
    }
    issuers = resolve_tickers(primary_search_text(document))
    if len(references) != 1 or len(issuers) != 1:
        return None
    kind, identifier = next(iter(references))
    actors = set()
    for match in re.finditer(
        r"\b(?i:ông|bà|mr\.?|ms\.?)\s+"
        r"([^\W\d_]+(?:\s+[^\W\d_]+){0,5})",
        primary_search_text(document),
    ):
        name_parts = []
        for word in match.group(1).split():
            if not word[0].isupper():
                break
            name_parts.append(word)
        if name_parts:
            name = unicodedata.normalize("NFD", " ".join(name_parts).casefold())
            actors.add("".join(c for c in name if unicodedata.category(c) != "Mn"))
    if len(actors) > 1:
        return None
    actor = f":actor:{next(iter(actors))}" if actors else ""
    return (
        f"reference:{issuers[0]}:{kind}:{identifier}{actor}",
        f"{kind} {identifier} / {issuers[0]}{actor}",
    )


def _history_components(
    documents: Sequence[NewsDocument],
) -> list[tuple[list[NewsDocument], list[str]]]:
    """Unite explicit known lineage and unambiguous source reference identities."""
    by_id = {document.id: document for document in documents}
    parent = {identity: identity for identity in by_id}
    reasons: dict[str, set[str]] = defaultdict(set)

    def find(identity: str) -> str:
        while parent[identity] != identity:
            parent[identity] = parent[parent[identity]]
            identity = parent[identity]
        return identity

    def union(left: str, right: str, reason: str) -> None:
        if left not in parent or right not in parent:
            return
        parent[find(right)] = find(left)
        reasons[left].add(reason)
        reasons[right].add(reason)

    event_roots: dict[str, str] = {}
    revision_roots: dict[tuple[str, str], str] = {}
    reference_roots: dict[str, str] = {}
    for document in documents:
        if document.event_id:
            prior = event_roots.setdefault(document.event_id, document.id)
            union(prior, document.id, f"event_id:{document.event_id}")
        for related_id in document.related_document_ids:
            union(document.id, related_id, "explicit_source_reference")
        for prior_id in document.supersedes:
            union(document.id, prior_id, "source_revision_supersedes")
        revision_key = _version_key(document)
        prior_revision = revision_roots.setdefault(revision_key, document.id)
        union(prior_revision, document.id, "same_canonical_source_revision")
        reference = _source_reference(document)
        if reference is not None:
            key, label = reference
            prior_reference = reference_roots.setdefault(key, document.id)
            union(prior_reference, document.id, f"retained_source_identifier:{label}")
    grouped: dict[str, list[NewsDocument]] = defaultdict(list)
    for document in documents:
        grouped[find(document.id)].append(document)
    return [
        (group, sorted({reason for doc in group for reason in reasons[doc.id]}))
        for group in grouped.values()
    ]


def _evolution_retrieval(
    query: NewsQuery, documents: Sequence[NewsDocument], ranker: NewsRanker,
) -> NewsRetrievalResult:
    """Retain linked historical sources instead of presenting only their successor.

    Source/date/knowledge-time guards run first and remain identical to the
    normal lane. A prior source outside the requested publication window can
    explain a matching recent source, but is labelled historical context.
    """
    intent = query_news_intent(query)
    warnings = []
    if any(document.published_at is None for document in documents):
        warnings.append("publication_time_unknown_excluded")
    if any(
        doc.annotation_known_at and doc.annotation_known_at > query.as_of
        and (doc.event_id or doc.event_status != "unknown") for doc in documents
    ):
        warnings.append("event_annotation_not_known_as_of_ignored")
    known = _as_of_documents(query, documents)
    matching = [doc for doc in known if _matches_query(doc, query)]
    seeds = [
        doc for doc in matching
        if _window_contains(query, _window_anchor(doc), query.window_start, query.window_end)
    ]
    no_recent_update = False
    # A status by a cutoff differs from a publication-day-only request.
    as_of_text = unicodedata.normalize("NFD", query.question.casefold())
    as_of_text = "".join(c for c in as_of_text if unicodedata.category(c) != "Mn").replace("đ", "d")
    as_of_status = bool(re.search(r"\b(?:den ngay|as of)\b", as_of_text))
    if not seeds and as_of_status:
        prior_known = [doc for doc in matching if _assertion_time(doc) < query.window_end]
        if prior_known:
            seeds = [max(prior_known, key=lambda doc: (_assertion_time(doc), doc.id))]
            no_recent_update = True
    if not seeds and not query.explicit_window:
        seeds = [
            doc for doc in matching
            if query.as_of - timedelta(days=_EXPANDED_DAYS) <= _window_anchor(doc) <= query.as_of
        ]
        if seeds:
            warnings.append("news_window_expanded_to_30_days")
        elif matching:
            # Retain a known old plan as old evidence, not proof that it is
            # still active or that the absent implementation never happened.
            seeds = [max(matching, key=lambda doc: (_assertion_time(doc), doc.id))]
            no_recent_update = True
            warnings.append("news_evolution_no_recent_update")
    if not query.explicit_window:
        # Explicitly named projects each need a source even when only another
        # project has a recent update. This does not join unrelated histories.
        requested_ids = set(re.findall(r"\b[a-z][a-z0-9]*(?:[-/][a-z0-9]+)+\b", as_of_text))
        anchors: dict[str, list[NewsDocument]] = defaultdict(list)
        for doc in matching:
            reference = _source_reference(doc)
            if reference and (identifier := reference[0].split(":")[3]) in requested_ids:
                anchors[identifier].append(doc)
        seeded_ids = {doc.id for doc in seeds}
        for group in anchors.values():
            if not any(doc.id in seeded_ids for doc in group):
                doc = max(group, key=lambda item: (_assertion_time(item), item.id))
                seeds.append(doc)
                seeded_ids.add(doc.id)
    if not query.explicit_window and not intent.compare_previous and _query_terms(query):
        # An explicit request for event history is not a latest-news request.
        # A coarse matching recent article must not suppress an older, genuinely
        # linked chronology for the requested topic. Keep existing PIT guards,
        # ranker and document cap; only admit a matching endpoint for each known
        # multi-stage event, then let normal ranking and grouping decide.
        matching_ids = {doc.id for doc in matching}
        seeded_ids = {doc.id for doc in seeds}
        historical_scores = _bm25_scores(query, known)
        for component, _basis in _history_components(known):
            if len({_assertion_time(doc) for doc in component}) < 2:
                continue
            relevant = [doc for doc in component if doc.id in matching_ids]
            if not relevant or any(doc.id in seeded_ids for doc in component):
                continue
            endpoint = max(relevant, key=lambda doc: (historical_scores.get(doc.id, 0),
                                                       _assertion_time(doc), doc.id))
            seeds.append(endpoint)
            seeded_ids.add(endpoint.id)
    ranked = ranker.rank(query, seeds)
    seed_order = {doc.id: index for index, doc in enumerate(ranked) if doc in seeds}
    scores = _bm25_scores(query, known)
    groups = []
    for component, basis in _history_components(known):
        relevant_seeds = [doc for doc in component if doc.id in seed_order]
        if not relevant_seeds:
            continue
        # Do not cross an explicit publication end when adding related context.
        focus = query_news_focus(query)
        component = [
            doc for doc in component
            if not query.explicit_window or _assertion_time(doc) < query.window_end
        ]
        if focus.event_anchors or focus.required_topic_groups:
            # Named events and fiscal programs should not borrow stages from
            # another scope, even when a source has linked annotations.
            component = [
                doc for doc in component if doc in matching and (
                    not query.explicit_window
                    or _window_contains(
                        query, _window_anchor(doc), query.window_start, query.window_end,
                    )
                )
            ]
        if not component:
            continue
        # Reprints of identical retained text from one origin are not new
        # historical stages. Distinct revisions/stages from that origin remain.
        unique: dict[tuple[str, str], NewsDocument] = {}
        for doc in sorted(component, key=lambda item: (_assertion_time(item), item.id)):
            unique.setdefault((doc.origin_group, doc.content_hash), doc)
        ordered = sorted(unique.values(), key=lambda doc: (_assertion_time(doc), doc.id))
        groups.append({
            "documents": ordered, "link_basis": basis,
            "priority": min(seed_order[doc.id] for doc in relevant_seeds),
        })
    focus = query_news_focus(query)
    related_updates = []
    if (focus.event_anchors or focus.required_topic_groups) and not intent.compare_previous:
        # A matching name alone does not make an article another stage of a
        # verified chronology. Prefer linked, on-topic stages where available.
        linked = [
            group for group in groups
            if len({_assertion_time(doc) for doc in group["documents"]}) > 1
        ]
        if linked:
            if len(focus.event_anchors) >= 2:
                # A separately published project update can be relevant without
                # supplying an explicit link to the earlier source series.
                related_updates = sorted(
                    (group for group in groups if group not in linked),
                    key=lambda group: (
                        sum(phrase_in(fold_text(group["documents"][-1].title), anchor)
                            for anchor in focus.event_anchors),
                        _assertion_time(group["documents"][-1]),
                    ),
                    reverse=True,
                )[:1]
            groups = linked
    groups.sort(key=lambda group: group["priority"])
    selected: list[NewsDocument] = []

    def add(doc: NewsDocument) -> None:
        if len(selected) < query.top_k and all(item.id != doc.id for item in selected):
            selected.append(doc)

    # Keep both ends of a chronology before its intermediate stages. A strict
    # overall document budget still applies; truncation is exposed below.
    for group in groups:
        ordered = group["documents"]
        add(ordered[0])
        add(ordered[-1])
    for group in related_updates:
        add(group["documents"][-1])
    groups.extend(related_updates)
    for group in groups:
        for doc in group["documents"]:
            add(doc)
    selected_ids = {doc.id for doc in selected}
    context_groups = []
    for group in groups:
        all_docs = group["documents"]
        visible = [doc for doc in all_docs if doc.id in selected_ids]
        if not visible:
            continue
        latest_time = max(_assertion_time(doc) for doc in visible)
        current_assertions = [
            doc for doc in visible
            if _assertion_time(doc).date() == latest_time.date() and _exact_status_quote(doc)
        ]
        statuses = {doc.event_status for doc in current_assertions}
        conflict_ids = {
            doc.id for doc in current_assertions
            if len(statuses - {"unknown"}) > 1
            and any(other.origin_group != doc.origin_group for other in current_assertions)
        }
        if conflict_ids:
            warnings.append("event_status_conflict_as_of")
        timeline = []
        for doc in visible:
            historical = (
                _assertion_time(doc) < latest_time or no_recent_update
                or _assertion_time(doc) < query.window_start
            )
            timeline.append({
                "source_document_id": doc.id,
                "published_at": doc.published_at.isoformat(),
                "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
                "available_at": doc.available_at.isoformat(),
                "role": "conflicting" if doc.id in conflict_ids else (
                    "historical" if historical else "latest"
                ),
                "event_status": doc.event_status if _exact_status_quote(doc) else "unknown",
                "event_status_quote": doc.event_status_quote if _exact_status_quote(doc) else None,
            })
        event_ids = {doc.event_id for doc in visible if doc.event_id}
        group_id = (
            f"event:{next(iter(event_ids))}" if len(event_ids) == 1
            else f"history:{all_docs[0].id}"
        )
        linked_history = len({_assertion_time(doc) for doc in visible}) > 1
        context_groups.append({
            "group_id": group_id,
            "source_document_ids": [doc.id for doc in visible],
            "link_basis": group["link_basis"], "timeline": timeline,
            "has_linked_history": linked_history,
            "history_truncated": len(visible) < len(all_docs),
            "conflicting_source_ids": sorted(conflict_ids),
        })
    # Return documents in the same order as their explicit grouped timeline.
    by_id = {doc.id: doc for doc in selected}
    selected = [by_id[item["source_document_id"]] for group in context_groups
                for item in group["timeline"]]
    missing = not any(group["has_linked_history"] for group in context_groups)
    if missing:
        warnings.append("news_evolution_linked_history_missing")
    research_context = {
        "mode": "evolution", "compare_previous": intent.compare_previous,
        "include_impact": intent.include_impact,
        "comparison_baseline_required": intent.compare_previous,
        "groups": context_groups, "missing_linked_history": missing,
        "no_recent_update": no_recent_update,
        "unlinked_document_ids": [group["source_document_ids"][0] for group in context_groups
                                  if len(group["source_document_ids"]) == 1],
        "warnings": list(dict.fromkeys(warnings)),
    }
    return NewsRetrievalResult(
        selected, list(dict.fromkeys(warnings)),
        {doc.id: scores.get(doc.id, 0.0) for doc in selected}, research_context,
    )


def retrieve_news(
    query: NewsQuery,
    documents: Sequence[NewsDocument],
    ranker: NewsRanker | None = None,
) -> NewsRetrievalResult:
    """Filter as-of candidates, rank them, then enforce event/source limits."""
    active_ranker = ranker or BM25Retriever()
    if (
        query_news_intent(query).mode == "evolution"
        and not _is_historical_current_status_query(query)
    ):
        return _evolution_retrieval(query, documents, active_ranker)
    candidates, warnings = eligible_documents(query, documents)
    ranked = active_ranker.rank(query, candidates)
    selected = _cap_by_event(query, candidates, ranked)
    scores = _bm25_scores(query, candidates)

    if not query.explicit_window and len(selected) < min(query.top_k, 3):
        expanded_start = query.as_of - timedelta(days=_EXPANDED_DAYS)
        expanded, expanded_warnings = eligible_documents(
            query,
            documents,
            window_start=expanded_start,
            window_end=query.window_end,
        )
        initial_ids = {document.id for document in candidates}
        if any(document.id not in initial_ids for document in expanded):
            candidates = expanded
            ranked = active_ranker.rank(query, candidates)
            selected = _cap_by_event(query, candidates, ranked)
            scores = _bm25_scores(query, candidates)
            warnings.append("news_window_expanded_to_30_days")
        warnings.extend(expanded_warnings)

    if any(
        _is_effective_background(document, query)
        and (document.updated_at or document.published_at) < query.window_start
        for document in selected
    ):
        warnings.append("ongoing_background_has_explicit_effectiveness")
    return NewsRetrievalResult(
        documents=selected,
        warnings=list(dict.fromkeys(warnings)),
        scores={document.id: scores.get(document.id, 0.0) for document in selected},
    )
