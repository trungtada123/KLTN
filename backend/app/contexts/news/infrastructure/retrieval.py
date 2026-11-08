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

from app.contexts.news.application.planner import (
    _SECTOR_ALIASES,
    _STOP_WORDS,
    _TOPIC_ALIASES,
    _search_intent_text,
    resolve_tickers,
)
from app.contexts.news.application.ports import NewsRanker
from app.contexts.news.domain.models import NewsDocument, NewsQuery
from app.contexts.news.infrastructure.sources import is_article_url

_MAX_EVENT_DOCUMENTS = 2
_EXPANDED_DAYS = 30
_RELATED_DATE = re.compile(r"(?:^|\s)-\s*\d{2}-\d{2}-\d{4}")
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
    resolved = set(resolve_tickers(primary_search_text(document)))
    normalized_ticker = ticker.upper()
    if normalized_ticker not in resolved:
        return False

    # A strongly identified headline issuer is the primary subject. A stray
    # historical mention in the body must not turn a subsidiary profile into
    # parent-company news. Permit secondary issuers only for an explicit
    # multi-issuer request and only when the retained article text names them.
    headline_issuers = set(resolve_tickers(document.title))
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
    query_text = unicodedata.normalize("NFD", query.question.casefold())
    document_text = unicodedata.normalize("NFD", primary_search_text(document).casefold())
    if re.search(r"\bfpt\s+telecom\b", query_text):
        if not re.search(r"\bfpt\s+telecom\b", document_text):
            return False
    if not _country_is_linked(document, query):
        return False
    ticker_linked = any(_ticker_match(document, ticker, query.question) for ticker in query.tickers)
    macro_context = _has_explicit_macro_context_link(document, query)
    if query.tickers and not ticker_linked and not macro_context:
        return False
    document_terms = set(_tokens(f"{primary_search_text(document)} {' '.join(document.topics)}"))
    keyword_terms = _query_terms(query)
    matches_keyword = _keyword_match(keyword_terms, document_terms)
    matches_topic = _topic_terms_match(document, set(query.topics))
    if query.topics:
        return matches_topic and (matches_keyword or not keyword_terms)
    if keyword_terms:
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


def retrieve_news(
    query: NewsQuery,
    documents: Sequence[NewsDocument],
    ranker: NewsRanker | None = None,
) -> NewsRetrievalResult:
    """Filter as-of candidates, rank them, then enforce event/source limits."""
    active_ranker = ranker or BM25Retriever()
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
