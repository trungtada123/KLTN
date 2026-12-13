"""Bounded HTTP, RSS and self-hosted search ingestion for registered publishers."""

from __future__ import annotations

import asyncio
import hashlib
import html
import ipaddress
import json
import re
import socket
import sqlite3
import time
import unicodedata
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from itertools import zip_longest
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser
from weakref import WeakKeyDictionary
from zoneinfo import ZoneInfo

import httpx
from app.contexts.market.infrastructure.fixture_provider import UNIVERSE
from app.contexts.news.application.focus_matching import (
    event_anchors_match,
    event_match,
    focus_match,
    focus_score,
    phrase_in,
    subject_match,
)
from app.contexts.news.application.article_issuers import article_tickers
from app.contexts.news.application.planner import _STOP_WORDS, query_news_focus, resolve_tickers
from app.contexts.news.application.ports import SearchProvider
from app.contexts.news.application.search_focus import SearchFocus, fold_text
from app.contexts.news.domain.models import NewsDocument, NewsQuery, content_sha256
from app.contexts.news.infrastructure.archive_discovery import discover_archive
from app.contexts.news.infrastructure.artifacts import (
    EventAnnotations,
    NewsArtifactStore,
    extract_event_annotations,
)
from app.contexts.news.infrastructure.operations_observations import observe_rss, observe_web
from app.contexts.news.infrastructure.retrieval import (
    _exact_status_quote,
    _matches_query,
    _window_anchor,
    _window_contains,
    _window_timestamp,
)
from app.contexts.news.infrastructure.search_requests import (
    compact_queries,
    relevant_hit,
    safe_expression,
    verification_queries,
)
from app.contexts.news.infrastructure.search_trace import (
    record_queries,
    record_searx_response,
    trace_request,
    trace_search,
)
from app.contexts.news.infrastructure.sources import (
    NEWS_SOURCES,
    SOURCE_BY_ID,
    NewsSource,
    UnapprovedNewsSourceError,
    canonicalize_url,
    host_is_allowed,
    is_article_url,
    source_for_url,
)

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
MAX_RSS_BYTES = 1024 * 1024
MAX_ARTICLE_BYTES = 2 * 1024 * 1024
MAX_EXTRACTED_CHARS = 250_000
MAX_DISCOVERY_RESULTS_PER_SOURCE = 6
MAX_REFERENCE_URLS = 2
MAX_REFERENCE_DEPTH = 2
RSS_CACHE_SECONDS = 300
ARTICLE_CACHE_SECONDS = 300
MISSING_ARTICLE_CACHE_SECONDS = 6 * 3600
ARTICLE_INGESTION_RULES_VERSION = "news-v7-contextual-issuer-labels"
_USER_AGENT = "FinAgentNewsReader/1.0 (+https://finagent.local/news-ingestion)"
_SUPPORTED_TICKERS = frozenset(row[0] for row in UNIVERSE)
_PUBLISHER_REQUEST_INTERVAL = 0.25


class NewsProviderError(RuntimeError):
    """A source failed or violated the bounded fetch policy."""


class ArticleUnavailable(NewsProviderError):
    """Publisher returned 404 or 410 for an article URL."""


class PublisherCooldown(NewsProviderError):
    """A publisher has rate-limited this source and its wait is still active."""


@dataclass(slots=True)
class _PublisherPace:
    lock: asyncio.Lock
    next_start: float = 0.0


_PUBLISHER_PACES: WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[str, _PublisherPace]
] = WeakKeyDictionary()


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    source_id: str
    url: str
    title: str
    summary: str = ""
    published_at: datetime | None = None
    updated_at: datetime | None = None
    subject_requires_article_check: bool = False
    from_recent_publisher_index: bool = False


@dataclass(frozen=True, slots=True)
class _Fetched:
    url: str
    body: bytes
    headers: httpx.Headers
    status_code: int = 200


@dataclass(frozen=True, slots=True)
class _FetchCacheRecord:
    payload: dict[str, object]
    etag: str | None
    last_modified: str | None
    checked_at: datetime
    content_hash: str | None


class _PersistentNewsFetchCache:
    """Small cross-process cache for parsed feed metadata and HTTP validators.

    Article bodies are deliberately excluded. Approved article text remains in the
    immutable News repository/artifact store; this cache only records validators,
    timestamps, hashes, and compact parsed RSS discovery metadata.
    """

    def __init__(self, root: str | Path | None) -> None:
        self.path: Path | None = None
        if root is None:
            return
        candidate = Path(root) / "news-fetch-cache.sqlite3"
        try:
            candidate.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(candidate, timeout=5) as connection:
                connection.execute("PRAGMA busy_timeout = 5000")
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS news_fetch_cache (
                        kind TEXT NOT NULL,
                        key_hash TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        etag TEXT,
                        last_modified TEXT,
                        checked_at TEXT NOT NULL,
                        content_hash TEXT,
                        PRIMARY KEY (kind, key_hash)
                    )
                    """
                )
            self.path = candidate
        except (OSError, sqlite3.Error):
            # The cache is an optimization. A read-only or unavailable cache
            # must not prevent live ingestion from using the normal HTTP path.
            self.path = None

    @staticmethod
    def _key_hash(key: str) -> str:
        return hashlib.sha256(key.encode("utf-8")).hexdigest()

    def get(self, kind: str, key: str) -> _FetchCacheRecord | None:
        if self.path is None:
            return None
        try:
            with sqlite3.connect(self.path, timeout=5) as connection:
                connection.execute("PRAGMA busy_timeout = 5000")
                row = connection.execute(
                    """
                    SELECT payload, etag, last_modified, checked_at, content_hash
                    FROM news_fetch_cache WHERE kind = ? AND key_hash = ?
                    """,
                    (kind, self._key_hash(key)),
                ).fetchone()
            if row is None:
                return None
            payload = json.loads(row[0])
            checked_at = datetime.fromisoformat(row[3])
            if not isinstance(payload, dict) or checked_at.tzinfo is None:
                return None
            return _FetchCacheRecord(
                payload=payload,
                etag=row[1],
                last_modified=row[2],
                checked_at=checked_at.astimezone(UTC),
                content_hash=row[4],
            )
        except (OSError, sqlite3.Error, ValueError, TypeError):
            return None

    def put(
        self,
        kind: str,
        key: str,
        *,
        payload: dict[str, object],
        etag: str | None,
        last_modified: str | None,
        checked_at: datetime,
        content_hash: str | None = None,
    ) -> None:
        if self.path is None:
            return
        try:
            with sqlite3.connect(self.path, timeout=5) as connection:
                connection.execute("PRAGMA busy_timeout = 5000")
                connection.execute(
                    """
                    INSERT INTO news_fetch_cache
                        (kind, key_hash, payload, etag, last_modified, checked_at, content_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(kind, key_hash) DO UPDATE SET
                        payload = excluded.payload,
                        etag = excluded.etag,
                        last_modified = excluded.last_modified,
                        checked_at = excluded.checked_at,
                        content_hash = excluded.content_hash
                    """,
                    (
                        kind,
                        self._key_hash(key),
                        json.dumps(payload, ensure_ascii=False, sort_keys=True),
                        etag,
                        last_modified,
                        checked_at.astimezone(UTC).isoformat(),
                        content_hash,
                    ),
                )
        except (OSError, sqlite3.Error, ValueError, TypeError):
            # Cache writes must never make a successfully parsed article fail.
            return


_RSS_CACHE: dict[str, tuple[float, list[DiscoveryResult]]] = {}
_VN_STOPWORDS = frozenset(
    {
        "cua",
        "của",
        "cho",
        "trong",
        "ngoai",
        "ngoài",
        "ve",
        "về",
        "voi",
        "với",
        "theo",
        "nhu",
        "như",
        "cac",
        "các",
        "mot",
        "một",
        "nhung",
        "những",
        "dang",
        "đang",
        "nay",
        "này",
        "hom",
        "hôm",
        "qua",
        "sang",
        "sáng",
        "thi",
        "thì",
        "la",
        "là",
        "co",
        "có",
        "gi",
        "gì",
        "bao",
        "nhiêu",
        "tin",
        "tuc",
        "tức",
        "chung",
        "khoan",
        "chứng",
        "khoán",
        "phiếu",
        "cổ",
        "doanh",
        "nghiep",
        "nghiệp",
        "trường",
        "market",
        "stock",
        "stocks",
        "news",
        "about",
        "what",
        "happened",
        "with",
        "from",
        "the",
        "and",
        "for",
        "today",
        "latest",
    }
)
_COMMON_UPPERCASE = frozenset(
    {
        "VN",
        "VNINDEX",
        "HOSE",
        "HNX",
        "UPCOM",
        "SSI",
        "GDP",
        "CPI",
        "USD",
        "VND",
        "ETF",
        "CEO",
        "CFO",
        "AI",
        "IPO",
        "M&A",
    }
)
_BROAD_NEWS_TOPIC_TERMS = {
    "securities": (
        "chung khoan",
        "co phieu",
        "thi truong",
        "vnindex",
        "stock",
        "stocks",
        "equity",
        "equities",
        "investor",
    ),
    "economy": (
        "kinh te",
        "tai chinh",
        "ngan hang",
        "doanh nghiep",
        "economy",
        "finance",
        "banking",
        "business",
    ),
}
_BROAD_RESULT_TERMS = {
    "securities": (
        "chung khoan",
        "co phieu",
        "thi truong",
        "vnindex",
        "nha dau tu",
        "ma chung khoan",
        "stock",
        "equity",
    ),
    "economy": (
        "kinh te",
        "tai chinh",
        "ngan hang",
        "doanh nghiep",
        "economy",
        "finance",
        "bank",
        "business",
    ),
}


async def _assert_public_dns(
    host: str,
    resolver: Callable[[str], Sequence[str]] | None,
    timeout_seconds: float,
) -> None:
    try:
        literal = ipaddress.ip_address(host)
        addresses = [str(literal)]
    except ValueError:
        try:
            if resolver is None:
                results = await asyncio.wait_for(
                    asyncio.get_running_loop().getaddrinfo(
                        host,
                        None,
                        type=socket.SOCK_STREAM,
                    ),
                    timeout=timeout_seconds,
                )
                addresses = list(dict.fromkeys(item[4][0] for item in results))
            else:
                addresses = list(resolver(host))
        except TimeoutError as error:
            raise NewsProviderError(f"DNS lookup timed out for {host}") from error
        except OSError as error:
            raise NewsProviderError(f"DNS lookup failed for {host}") from error
    if not addresses:
        raise NewsProviderError(f"DNS returned no addresses for {host}")
    if any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise NewsProviderError(f"publisher host resolves to a non-public address: {host}")


def _parse_source_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = parsedate_to_datetime(text)
            except (TypeError, ValueError, OverflowError):
                return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        # A publisher date without an offset is kept as a Vietnam-local source date.
        parsed = parsed.replace(tzinfo=VN_TZ)
    return parsed.astimezone(UTC)


def _feed_datetime(entry: object, primary: str, parsed_key: str) -> datetime | None:
    # FeedParserDict aliases a missing 'updated' to 'published', even for
    # getattr/get. Only use real fields, and preserve publisher-local dates
    # before feedparser assumes that a timezone-less value is UTC.
    if isinstance(entry, dict) and primary not in entry.keys():
        return None
    if stamp := _parse_source_datetime(getattr(entry, primary, None)):
        return stamp
    source_time = getattr(entry, parsed_key, None)
    if source_time:
        try:
            return datetime(*source_time[:6], tzinfo=UTC)
        except (TypeError, ValueError):
            pass
    return None


def _clean_plain_text(text: str) -> str:
    text = html.unescape(text)
    text = text.replace("\x00", " ")
    return re.sub(r"\s+", " ", text).strip()


def _retained_excerpt(text: str, limit: int = 2000) -> str:
    """Retain exact whole-sentence spans from lead and conclusion, not only lead.

    This representation is deterministic and independent of the user query.
    Changing the ingestion version creates a new immutable capture; it never
    overwrites an earlier excerpt or implies that the publisher edited its story.
    """
    value = _clean_plain_text(text)
    if len(value) <= limit:
        return value
    marker = "\n[… Phần giữa bài đã được lược …]\n"
    room = (limit-len(marker))//2
    boundaries = [m.end() for m in re.finditer(r"(?<=[.!?])\s+", value)]
    head_end = max((end for end in boundaries if end <= room), default=room)
    tail_start = min((end for end in boundaries if end >= len(value)-room),
                     default=len(value)-room)
    return value[:head_end].strip() + marker + value[tail_start:].strip()


def _fold(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _query_tickers(query: str) -> list[str]:
    # Capitalized request framing is not an unknown stock symbol. Reuse the
    # same language stop words as planning instead of treating e.g. TIN/TUC/
    # MOI/NHAT as issuer requirements simply because a user typed all caps.
    # Unicode boundaries also avoid extracting ASCII suffixes from ĐANG, etc.
    candidates = re.findall(r"(?<!\w)[A-Z][A-Z0-9&]{1,5}(?!\w)", query)
    return list(
        dict.fromkeys(
            ticker for ticker in candidates
            if ticker not in _COMMON_UPPERCASE and len(ticker) <= 5
            and _fold(ticker) not in _VN_STOPWORDS | _STOP_WORDS
        )
    )


def _query_terms(query: str) -> set[str]:
    folded = _fold(query)
    return {token for token in re.findall(r"[a-z0-9]{3,}", folded) if token not in _VN_STOPWORDS}


def _relevance(result: DiscoveryResult, query: str) -> int:
    candidate = f"{result.title} {result.summary}"
    folded_candidate = f" {_fold(candidate)} "
    tickers = set(resolve_tickers(query))
    # Known issuers use the same aliases and ambiguity guards as retrieval.
    # Preserve the existing literal lane for symbols outside the local universe.
    unknown_tickers = set(_query_tickers(query)) - _SUPPORTED_TICKERS
    if tickers or unknown_tickers:
        matched = tickers & set(resolve_tickers(candidate))
        matched.update(
            ticker
            for ticker in unknown_tickers
            if re.search(
                rf"(?<![A-Z0-9]){re.escape(ticker)}(?![A-Z0-9])",
                candidate,
                re.IGNORECASE,
            )
        )
        return 10 + 3 * len(matched) if matched else 0
    terms = _query_terms(query)
    if terms:
        direct_score = sum(1 for term in terms if f" {term} " in folded_candidate)
        if direct_score:
            return direct_score
    # Broad beat queries such as "Tin tức chứng khoán hôm nay" consist almost
    # entirely of stopwords. Keep discovery bounded to matching finance titles
    # instead of rejecting everything or downloading unrelated search results.
    folded_query = _fold(query)
    for topic, query_terms in _BROAD_NEWS_TOPIC_TERMS.items():
        if any(term in folded_query for term in query_terms) and any(
            term in folded_candidate for term in _BROAD_RESULT_TERMS[topic]
        ):
            return 2
    return 0


def _scoped_discovery(focus: SearchFocus) -> bool:
    return bool(focus.event_anchors or focus.required_topic_groups)


def _focused_queries(focus: SearchFocus) -> tuple[str, ...]:
    if focus.required_phrases or _scoped_discovery(focus) or (
        focus.verification and focus.subject_groups
    ):
        return focus.search_queries
    return ()


_PUBLISHER_QUESTION_PREFIX = re.compile(
    r"^\s*(?:(?:tìm(?: kiếm)?|tra cứu)\s+)?(?:theo\s+)?"
    r"(?:bài(?: báo| viết)?|tin(?: tức)?)\b[^.!?]{0,120}?"
    r"(?:,\s*|\s+(?:về(?: (?:việc|chuyện))?|nói về)\s+)",
    re.IGNORECASE,
)
_PUBLISHER_SUBJECT_REQUEST = re.compile(
    r"^\s*(?:tìm(?: kiếm)?|tra cứu)\s+(?:tin(?: tức)?|bài(?: báo| viết)?)\s+"
    r"về(?: (?:việc|chuyện))?\s+",
    re.IGNORECASE,
)
_PUBLISHER_QUESTION_TAIL = re.compile(
    r"(?:[.,;]\s*|\s+(?:và\s+)?)(?:với giá bao nhiêu|"
    r"(?:cho|gửi|cung cấp)(?:\s+(?:tôi|mình))?\s+(?:link|đường dẫn))\b",
    re.IGNORECASE,
)
_PUBLISHER_TICKER_ALIAS = re.compile(r"\s*\(([A-Z0-9]{2,6})\)")


def _discovery_matches(focus: SearchFocus, item: DiscoveryResult) -> bool:
    text = f"{item.title} {item.summary}"
    return focus_match(focus, text, event_required=focus.verification)


def _needs_topic_body_check(focus: SearchFocus, item: DiscoveryResult) -> bool:
    """Reserve a small probe budget for snippets with only partial topic wording."""
    text = f"{item.title} {item.summary}"
    if not subject_match(focus, text):
        return False
    if focus.event_anchors and event_anchors_match(focus, text, excerpt=True):
        return True
    folded = fold_text(text)
    words = set(folded.split())
    terms = focus.event_anchors or (
        focus.required_topic_groups[0] if focus.required_topic_groups else ()
    )
    for term in terms:
        distinctive = {
            word for word in fold_text(term).split()
            if word not in _VN_STOPWORDS and len(word) >= 3 and not word.isdecimal()
        }
        if phrase_in(folded, term) or len(words & distinctive) >= 2:
            return True
    return False


def _matches_collection_window(query: NewsQuery, document: NewsDocument) -> bool:
    anchor = _window_anchor(document, query)
    if anchor is None or not _window_contains(
        query, anchor, query.window_start, query.window_end,
    ):
        return False
    # Match the answer path for old articles recently edited by the publisher.
    return document.published_at is None or (
        document.published_at >= query.window_start or _exact_status_quote(document)
    )


def _unscoped_candidate_with_topic(focus: SearchFocus, item: DiscoveryResult) -> bool:
    text = f"{item.title} {item.summary}"
    folded = fold_text(text)
    return subject_match(focus, text) and any(
        phrase_in(folded, alias) for group in focus.required_topic_groups for alias in group
    )


def _event_values(annotations: EventAnnotations) -> dict[str, object]:
    return {
        "event_type": annotations.event_type,
        "event_at": annotations.event_at,
        "effective_from": annotations.effective_from,
        "effective_to": annotations.effective_to,
        "event_status": annotations.status,
        "event_status_quote": annotations.status_quote,
    }


_POLICY_REFERENCE = re.compile(
    r"\b(?:thong tu|nghi dinh|quyet dinh|circular|decree|resolution)\s+"
    r"(?:so\s+|no[.\s]+)?(\d{1,4}/20\d{2}/[a-z0-9-]+)\b"
)


def _policy_reference(text: str) -> str | None:
    # A full number/year/issuer reference identifies a legal instrument.
    # Generic topics, sentiment and publication month never identify an event.
    references = set(_POLICY_REFERENCE.findall(_fold(text).replace("đ", "d")))
    return next(iter(references)) if len(references) == 1 else None


class _ArticleReferenceParser(HTMLParser):
    """Read explicit article-body references, excluding navigation/recommendations."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.body_depth = None
        self.anchor = None
        self.links = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag not in {"meta", "link", "img", "br", "hr", "input", "source", "wbr"}:
            self.depth += 1
        marker = attributes.get("class", "") + " " + attributes.get("id", "")
        if self.body_depth is None and (
            tag == "article"
            or any(value in marker for value in ("fck_detail", "detail-content", "article-content"))
        ):
            self.body_depth = self.depth
        if tag == "a" and self.body_depth is not None:
            self.anchor = [attributes.get("href", ""), []]

    def handle_data(self, data):
        if self.anchor is not None:
            self.anchor[1].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            self.links.append((self.anchor[0], " ".join(self.anchor[1])))
            self.anchor = None
        if self.body_depth == self.depth:
            self.body_depth = None
        if tag not in {"meta", "link", "img", "br", "hr", "input", "source", "wbr"}:
            self.depth = max(0, self.depth - 1)


def _article_reference_candidates(
    url: str,
    article_bytes: bytes,
    retained_text: str,
) -> list[tuple[str, str, str]]:
    """Return informative article-body links on registered publisher domains."""

    if article_bytes.startswith(b"%PDF-"):
        return []
    parser = _ArticleReferenceParser()
    parser.feed(article_bytes.decode("utf-8", errors="replace"))
    folded_text = _fold(retained_text)
    candidates: dict[str, tuple[str, str, str]] = {}
    for href, raw_anchor in parser.links:
        anchor = _clean_plain_text(raw_anchor)
        anchor_terms = _query_terms(anchor)
        if len(anchor_terms) < 4 or _fold(anchor) not in folded_text:
            continue
        try:
            target_source = source_for_url(urljoin(url, href))
            target = canonicalize_url(urljoin(url, href), source=target_source)
        except (UnapprovedNewsSourceError, ValueError):
            continue
        if target == url or not is_article_url(target):
            continue
        candidates.setdefault(target, (target, target_source.id, anchor))
    return list(candidates.values())


def _reference_title_matches(anchor: str, title: str) -> bool:
    anchor_terms = _query_terms(anchor)
    title_terms = _query_terms(title)
    return bool(
        len(anchor_terms) >= 4
        and title_terms
        and len(anchor_terms & title_terms) / len(title_terms) >= 0.8
    )


def _event_lineage(
    url: str,
    text: str,
    article_bytes: bytes,
    existing: Sequence[NewsDocument],
    previous: Sequence[NewsDocument],
):
    policy = _policy_reference(text)
    event_id = "evref_" + content_sha256(policy if policy else url)
    related = []
    if policy:
        candidate_ids = None
        for doc in existing:
            prefilter = getattr(doc, "policy_candidates", None)
            if prefilter is not None:
                if candidate_ids is None:
                    candidate_ids = prefilter(policy)
                if doc.id not in candidate_ids:
                    continue
            if _policy_reference(doc.text) == policy:
                related.append(doc)
    # URL references alone are insufficient: the retained body must reproduce
    # an informative original headline, while its article-body link targets
    # exactly a previously read canonical source.
    for target, _source_id, anchor in _article_reference_candidates(url, article_bytes, text):
        for doc in existing:
            if target == doc.canonical_url and _reference_title_matches(anchor, doc.title):
                related.append(doc)
    group_ids = {
        doc.event_id or "evref_" + content_sha256(_policy_reference(doc.text) or doc.canonical_url)
        for doc in related
    }
    if len(group_ids) == 1:
        event_id = next(iter(group_ids))
    elif len(group_ids) > 1:
        # A roundup mentioning multiple policies is not one event.
        related = []
    if previous:
        prior_ids = {doc.event_id for doc in previous if doc.event_id}
        if len(prior_ids) == 1:
            event_id = next(iter(prior_ids))
    return event_id, sorted({doc.id for doc in related if doc.canonical_url != url})


class _BoundedSourceFetcher:
    def __init__(
        self,
        *,
        timeout_seconds: float,
        max_concurrent: int,
        transport: httpx.AsyncBaseTransport | None = None,
        dns_resolver: Callable[[str], Sequence[str]] | None = None,
        max_body_bytes: int = MAX_ARTICLE_BYTES,
        fetch_cache: _PersistentNewsFetchCache | None = None,
    ) -> None:
        self.timeout = httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 4.0))
        self.transport = transport
        self.dns_resolver = dns_resolver
        self.dns_timeout_seconds = min(3.0, max(0.25, timeout_seconds))
        self.max_body_bytes = max_body_bytes
        self.semaphore = asyncio.Semaphore(max(1, min(max_concurrent, 8)))
        self._robots: dict[str, tuple[float, RobotFileParser | None, bool]] = {}
        self._robots_locks: dict[str, asyncio.Lock] = {}
        self.fetch_cache = fetch_cache
        self.request_interval = _PUBLISHER_REQUEST_INTERVAL
        self._cooldowns: dict[str, datetime] = {}
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> _BoundedSourceFetcher:
        self._client = httpx.AsyncClient(
            timeout=self.timeout,
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
            follow_redirects=False,
            trust_env=False,
            transport=self.transport,
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "text/html,application/rss+xml,application/xml",
            },
        )
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _client_required(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("source fetcher must be used as an async context manager")
        return self._client

    async def _validate_url(self, url: str, source: NewsSource) -> str:
        canonical = canonicalize_url(url, source=source)
        host = urlsplit(canonical).hostname or ""
        if not host_is_allowed(host, source):
            raise UnapprovedNewsSourceError(f"redirect host is outside source allowlist: {host}")
        await _assert_public_dns(host, self.dns_resolver, self.dns_timeout_seconds)
        # Canonical URLs identify stored articles, but are not necessarily the
        # publisher's transport URL. In particular, stripping a trailing slash
        # at every redirect turns a valid /article -> /article/ redirect into a
        # loop. Preserve the requested path only; scheme/host/query and every
        # redirect still pass the same source, HTTPS and public-DNS validation.
        parts = urlsplit(canonical)
        return urlunsplit((parts.scheme, parts.netloc, urlsplit(url).path or "/", parts.query, ""))

    async def _read_response(self, response: httpx.Response, max_bytes: int) -> bytes:
        declared_size = response.headers.get("content-length")
        if declared_size and declared_size.isdigit() and int(declared_size) > max_bytes:
            raise NewsProviderError("publisher response exceeded the byte limit")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > max_bytes:
                raise NewsProviderError("publisher response exceeded the byte limit")
        return bytes(body)

    def _publisher_retry_at(self, source_id: str) -> datetime | None:
        local = self._cooldowns.get(source_id)
        cached = self.fetch_cache.get("publisher_cooldown", source_id) if self.fetch_cache else None
        saved = _parse_source_datetime(cached.payload.get("retry_at")) if cached else None
        return max((value for value in (local, saved) if value is not None), default=None)

    def _pause_publisher(self, source_id: str, retry_after: str) -> None:
        now = datetime.now(UTC)
        if retry_after.isascii() and retry_after.isdigit() and len(retry_after) <= 9:
            retry_at = now + timedelta(seconds=int(retry_after))
        else:
            retry_at = _parse_source_datetime(retry_after) or now + timedelta(minutes=30)
        previous = self._publisher_retry_at(source_id)
        if previous:
            retry_at = max(previous, retry_at)
        self._cooldowns[source_id] = retry_at
        if self.fetch_cache:
            self.fetch_cache.put(
                "publisher_cooldown", source_id, payload={"retry_at": retry_at.isoformat()},
                etag=None, last_modified=None, checked_at=now,
            )

    @asynccontextmanager
    async def _publisher_slot(self, source_id: str) -> AsyncIterator[None]:
        # Independent collectors in one runtime share a source's request pace.
        # Keep other publishers concurrent and keep the persistent cooldown
        # shared with the worker after an actual rate-limit response.
        loop = asyncio.get_running_loop()
        paces = _PUBLISHER_PACES.setdefault(loop, {})
        if source_id not in paces:
            paces[source_id] = _PublisherPace(asyncio.Lock())
        pace = paces[source_id]
        async with pace.lock:
            await asyncio.sleep(max(0.0, pace.next_start - loop.time()))
            async with self.semaphore:
                retry_at = self._publisher_retry_at(source_id)
                if retry_at is not None and retry_at > datetime.now(UTC):
                    raise PublisherCooldown("publisher requested a pause")
                pace.next_start = loop.time() + self.request_interval
                yield

    async def _raw_get(
        self,
        url: str,
        source: NewsSource,
        *,
        max_bytes: int,
        robots_checked: bool,
        if_none_match: str | None = None,
        if_modified_since: str | None = None,
    ) -> _Fetched:
        client = self._client_required()
        current = url
        for redirect_number in range(4):
            current = await self._validate_url(current, source)
            if robots_checked and not await self.robots_allowed(current, source):
                raise NewsProviderError(f"robots.txt disallows fetch: {current}")
            conditional_headers = {}
            if redirect_number == 0:
                if if_none_match:
                    conditional_headers["If-None-Match"] = if_none_match
                if if_modified_since:
                    conditional_headers["If-Modified-Since"] = if_modified_since
            async with self._publisher_slot(source.id):
                async with client.stream(
                    "GET",
                    current,
                    follow_redirects=False,
                    headers=conditional_headers,
                ) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        if redirect_number == 3:
                            raise NewsProviderError("publisher redirect limit exceeded")
                        location = response.headers.get("location")
                        if not location:
                            raise NewsProviderError("publisher redirect omitted its location")
                        next_url = urljoin(current, location)
                        target_source = source_for_url(next_url)
                        if target_source.id != source.id:
                            raise NewsProviderError(
                                "publisher redirected to a different registered source"
                            )
                        current = next_url
                        continue
                    if response.status_code == 304:
                        return _Fetched(
                            url=current,
                            body=b"",
                            headers=response.headers,
                            status_code=304,
                        )
                    if not 200 <= response.status_code < 300:
                        retry_after = response.headers.get("retry-after", "").strip()
                        if response.status_code == 429 or (response.status_code == 503 and retry_after):
                            self._pause_publisher(source.id, retry_after)
                            raise PublisherCooldown(f"publisher returned HTTP {response.status_code}")
                        if response.status_code in (404, 410) and robots_checked:
                            raise ArticleUnavailable(f"publisher returned HTTP {response.status_code}")
                        raise NewsProviderError(f"publisher returned HTTP {response.status_code}")
                    body = await self._read_response(response, max_bytes)
                    return _Fetched(
                        url=current,
                        body=body,
                        headers=response.headers,
                        status_code=response.status_code,
                    )
        raise NewsProviderError("publisher redirect limit exceeded")

    async def robots_allowed(self, url: str, source: NewsSource) -> bool:
        parts = urlsplit(url)
        origin = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
        if origin not in self._robots_locks:
            self._robots_locks[origin] = asyncio.Lock()
        async with self._robots_locks[origin]:
            return await self._check_robots(url, source, origin)

    async def _check_robots(self, url: str, source: NewsSource, origin: str) -> bool:
        cached = self._robots.get(origin)
        if cached and time.monotonic() - cached[0] < 600:
            parser, reachable = cached[1], cached[2]
            return reachable and (parser is None or parser.can_fetch(_USER_AGENT, url))
        robots_url = f"{origin}/robots.txt"
        try:
            fetched = await self._raw_get(
                robots_url,
                source,
                max_bytes=64 * 1024,
                robots_checked=False,
            )
            parser = RobotFileParser()
            parser.set_url(robots_url)
            parser.parse(fetched.body.decode("utf-8", errors="replace").splitlines())
            allowed = parser.can_fetch(_USER_AGENT, url)
            self._robots[origin] = (time.monotonic(), parser, True)
            return allowed
        except PublisherCooldown:
            # The publisher's pause includes robots.txt. Do not turn a rate
            # limit into a cached robots denial that outlives Retry-After.
            raise
        except NewsProviderError as error:
            if "HTTP 404" in str(error):
                parser = RobotFileParser()
                parser.parse([])
                self._robots[origin] = (time.monotonic(), parser, True)
                return True
            self._robots[origin] = (time.monotonic(), None, False)
            return False

    async def get(
        self,
        url: str,
        source: NewsSource,
        *,
        max_bytes: int,
        if_none_match: str | None = None,
        if_modified_since: str | None = None,
    ) -> _Fetched:
        return await self._raw_get(
            url,
            source,
            max_bytes=max_bytes,
            robots_checked=True,
            if_none_match=if_none_match,
            if_modified_since=if_modified_since,
        )


_ARTICLE_REQUESTS: WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple, asyncio.Future[_Fetched | None]]
] = WeakKeyDictionary()


async def _fetch_article_once(
    fetcher: _BoundedSourceFetcher,
    url: str,
    source: NewsSource,
    validator: _FetchCacheRecord | None,
) -> _Fetched:
    """Coalesce simultaneous HTTP reads only. Keep no article bodies after the read."""
    loop = asyncio.get_running_loop()
    active = _ARTICLE_REQUESTS.setdefault(loop, {})
    etag = validator.etag if validator else None
    modified = validator.last_modified if validator else None
    key = (
        source.id, url, etag, modified, id(fetcher.transport), id(fetcher.dns_resolver),
        fetcher.fetch_cache.path if fetcher.fetch_cache else None,
    )
    while pending := active.get(key):
        # A short-budget caller may time out without cancelling the owner's
        # request. If the owner itself stops, a waiter can take over.
        fetched = await asyncio.shield(pending)
        if fetched is not None:
            _collection_stat("reused_inflight")
            return fetched
    pending = active[key] = loop.create_future()
    try:
        _collection_stat("article_requests")
        fetched = await fetcher.get(
            url, source, max_bytes=MAX_ARTICLE_BYTES,
            if_none_match=etag, if_modified_since=modified,
        )
        pending.set_result(fetched)
        return fetched
    except asyncio.CancelledError:
        pending.set_result(None)
        raise
    except Exception as error:
        pending.set_exception(error)
        pending.exception()  # Consume also when there were no waiters.
        raise
    finally:
        active.pop(key, None)


class SearxNGSearchProvider:
    """Optional self-hosted search discovery. Result snippets are never evidence."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
        max_results_per_source: int = MAX_DISCOVERY_RESULTS_PER_SOURCE,
    ) -> None:
        self.base_url = base_url.strip().rstrip("/")
        self.timeout = httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 2.0))
        self.transport = transport
        self.max_results_per_source = max(1, min(max_results_per_source, 10))
        self.semaphore = asyncio.Semaphore(3)

    async def search(
        self,
        query: str,
        sources: Sequence[NewsSource],
        query_variants: Sequence[str] = (),
    ) -> tuple[list[DiscoveryResult], list[str]]:
        if not self.base_url:
            return [], []
        parts = urlsplit(self.base_url)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.query
            or parts.fragment
        ):
            observe_web("searxng", "failed", "invalid_configuration")
            return [], ["SearxNG discovery configuration is invalid."]
        # This endpoint is operator-configured and may be a local Compose service.
        # Its returned article URLs still pass the strict publisher allowlist.
        timeout = self.timeout
        queries = list(dict.fromkeys(
            value for item in (query, *query_variants) if (value := safe_expression(item))
        ))[:4]
        source_groups = [
            [item for item in sources if item.source_type == "media" and item.search_enabled],
            [item for item in sources if item.source_type == "primary" and item.search_enabled],
        ]
        # Limit domain disjunctions, and retain a global request cap rather than
        # multiplying every variant by every publisher in the registry.
        source_groups = [
            group[i:i + 3] for group in source_groups for i in range(0, len(group), 3)
        ]
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                trust_env=False,
                transport=self.transport,
            ) as client:
                task_specs = [
                    (search_query, group) for search_query in queries for group in source_groups
                ][:8]
                tasks = [
                    asyncio.wait_for(
                        self._search_group(client, search_query, group), timeout=timeout.read,
                    )
                    for search_query, group in task_specs
                ]
                outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            observe_web("searxng", "timeout", "provider_timeout")
            raise
        except (httpx.TimeoutException, TimeoutError):
            observe_web("searxng", "timeout", "provider_timeout")
            return [], ["SearxNG discovery provider failed."]
        except (httpx.HTTPError, ValueError):
            observe_web("searxng", "failed", "provider_failed")
            return [], ["SearxNG discovery provider failed."]
        results: list[DiscoveryResult] = []
        warnings: list[str] = []
        for (_, group), outcome in zip(task_specs, outcomes, strict=True):
            group_name = "official sources" if group[0].source_type == "primary" else "publishers"
            if isinstance(outcome, BaseException):
                if isinstance(outcome, (httpx.TimeoutException, TimeoutError, asyncio.CancelledError)):
                    observe_web("searxng", "timeout", "provider_timeout")
                else:
                    observe_web("searxng", "failed", "provider_failed")
                warnings.append(f"SearxNG discovery failed for {group_name}.")
            else:
                results.extend(outcome)
                if getattr(outcome, "search_incomplete", False):
                    observe_web("searxng", "partial", "provider_incomplete")
                    warnings.append(f"SearxNG discovery incomplete for {group_name}.")
                else:
                    observe_web("searxng", "ok")
        return results, warnings

    async def _search_group(
        self,
        client: httpx.AsyncClient,
        query: str,
        sources: Sequence[NewsSource],
    ) -> list[DiscoveryResult]:
        domains = [domain for source in sources for domain in source.domains]
        with trace_request("searxng", query, domains) as entry:
            return await self._request(client, query, sources, domains, entry)

    async def _request(self, client, query, sources, domains, entry):
        domain_clause = " OR ".join(f"site:{domain}" for domain in domains)
        search_text = (
            f"({domain_clause}) ({query})" if len(domains) > 1 else f"{domain_clause} {query}"
        )
        params = urlencode(
            {
                "q": search_text,
                "format": "json",
                "categories": "general,news",
                "language": "vi-VN",
                "safesearch": "1",
            }
        )
        search_url = f"{self.base_url}/search?{params}"
        async with self.semaphore:
            async with client.stream(
                "GET",
                search_url,
                headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
            ) as response:
                entry["http_status"] = response.status_code
                if not 200 <= response.status_code < 300:
                    raise NewsProviderError(f"SearxNG returned HTTP {response.status_code}")
                body = await _bounded_response_body(response, 512 * 1024)
        payload = json.loads(body.decode("utf-8"))
        if not isinstance(payload, dict):
            raise NewsProviderError("SearxNG returned an invalid result envelope")
        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raise NewsProviderError("SearxNG returned an invalid result list")
        # SearxNG may return HTTP200 while every upstream engine is blocked.
        # An empty successful HTTP envelope is not proof that the search ran.
        # Never expose engine messages (which may contain arbitrary payloads).
        engine_failures = payload.get("unresponsive_engines", [])
        incomplete = not isinstance(engine_failures, list) or bool(engine_failures)
        results: list[DiscoveryResult] = []
        registered_ids = {source.id for source in sources}
        for item in raw_results[: self.max_results_per_source * 2]:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            try:
                resolved = source_for_url(url)
                if resolved.id not in registered_ids:
                    continue
                canonical = canonicalize_url(url, source=resolved)
                if not is_article_url(canonical):
                    continue
            except (UnapprovedNewsSourceError, ValueError):
                continue
            results.append(
                DiscoveryResult(
                    source_id=resolved.id,
                    url=canonical,
                    title=_clean_plain_text(str(item.get("title") or ""))[:1000],
                    summary=_clean_plain_text(str(item.get("content") or ""))[:4000],
                    # Search-engine dates are discovery metadata, not verified
                    # publisher timestamps. Article metadata/RSS may set dates.
                    published_at=None,
                )
            )
            if len(results) >= self.max_results_per_source:
                break
        record_searx_response(entry, raw_results, len(results), engine_failures)
        if incomplete:
            if not results:
                raise NewsProviderError("SearxNG search engines unavailable")

            class PartialSearchResults(list):
                # List-compatible metadata remains local to this result, so
                # concurrent searches cannot overwrite a provider-wide flag.
                search_incomplete = True

            return PartialSearchResults(results)
        return results


async def _bounded_response_body(response: httpx.Response, max_bytes: int) -> bytes:
    declared = response.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        raise NewsProviderError("search response exceeded the byte limit")
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > max_bytes:
            raise NewsProviderError("search response exceeded the byte limit")
    return bytes(body)


def _parse_rss_feed(body: bytes, source: NewsSource) -> list[DiscoveryResult]:
    try:
        import feedparser
    except ImportError as error:
        raise NewsProviderError("feedparser is required for live RSS ingestion") from error
    parsed = feedparser.parse(body)
    if getattr(parsed, "bozo", False) and not getattr(parsed, "entries", None):
        raise NewsProviderError("publisher RSS feed could not be parsed")
    results: list[DiscoveryResult] = []
    for entry in parsed.entries:
        url = str(getattr(entry, "link", "") or "").strip()
        try:
            canonical = canonicalize_url(url, source=source)
        except (UnapprovedNewsSourceError, ValueError):
            continue
        title = _clean_plain_text(str(getattr(entry, "title", "") or ""))[:1000]
        summary = _clean_plain_text(
            str(getattr(entry, "summary", "") or getattr(entry, "description", "") or "")
        )[:4000]
        if not title:
            continue
        results.append(
            DiscoveryResult(
                source_id=source.id,
                url=canonical,
                title=title,
                summary=summary,
                published_at=_feed_datetime(entry, "published", "published_parsed"),
                updated_at=_feed_datetime(entry, "updated", "updated_parsed"),
            )
        )
    return results


class _PublisherMetadataParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.dates = {}
        self.json_scripts = []
        self._json_buffer = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "meta":
            key = (attributes.get("property") or attributes.get("name") or "").casefold()
            if key in {"article:published_time", "pubdate", "publishdate", "datepublished"}:
                self.dates["published"] = attributes.get("content")
            if key in {"article:modified_time", "lastmod", "datemodified"}:
                self.dates["updated"] = attributes.get("content")
        if tag == "script" and (attributes.get("type") or "").casefold() == "application/ld+json":
            self._json_buffer = []

    def handle_data(self, data):
        if self._json_buffer is not None:
            self._json_buffer.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._json_buffer is not None:
            self.json_scripts.append("".join(self._json_buffer))
            self._json_buffer = None


def _article_header_time(raw_html: str, url: str) -> datetime | None:
    """Read the date and clock together, only in the publisher's article header."""
    host = (urlsplit(url).hostname or "").lower()
    if not (host == "hoaphat.com.vn" or host.endswith(".hoaphat.com.vn")):
        return None
    from lxml import etree
    from lxml.html import fromstring

    try:
        page = fromstring(raw_html)
        headers = page.xpath(
            "//div[@id='news-detail']//h1/following-sibling::*[1][self::p[@class='clear time']]"
            " | //h1[@class='article-content__post-title']/following-sibling::*[1]"
            "[self::div[@class='article-content__post-info']]"
        )
        if len(headers) != 1:
            return None
        header = headers[0]
        dates = header.xpath(".//i[@class='fa fa-calendar']")
        clocks = header.xpath(".//i[@class='fa fa-clock-o']")
        if len(dates) != 1 or len(clocks) != 1:
            return None
        day = (dates[0].tail or "").strip()
        clock = (clocks[0].tail or "").strip()
        local = datetime.strptime(f"{day} {clock}", "%d/%m/%Y %H:%M")
        return local.replace(tzinfo=VN_TZ).astimezone(UTC)
    except (etree.ParserError, ValueError):
        return None


def _publisher_dates(raw_html: str) -> tuple[datetime | None, datetime | None]:
    parser = _PublisherMetadataParser()
    parser.feed(raw_html)

    def visit(value):
        if isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            types = value.get("@type", [])
            if isinstance(types, str):
                types = [types]
            if set(types) & {"NewsArticle", "Article", "Report", "BlogPosting"}:
                for source_key, target_key in (
                    ("datePublished", "published"),
                    ("dateModified", "updated"),
                ):
                    if value.get(source_key) and not _parse_source_datetime(
                        parser.dates.get(target_key)
                    ):
                        parser.dates[target_key] = value[source_key]
            if value.get("@graph"):
                visit(value["@graph"])

    for script in parser.json_scripts:
        try:
            visit(json.loads(script))
        except (ValueError, TypeError):
            continue
    return (
        _parse_source_datetime(parser.dates.get("published")),
        _parse_source_datetime(parser.dates.get("updated")),
    )


def _extract_article(
    article_bytes: bytes,
    url: str,
    *,
    content_type: str = "",
    allow_pdf: bool = False,
) -> tuple[str, str, datetime | None, datetime | None, str | None]:
    if "application/pdf" in content_type.casefold() or article_bytes.startswith(b"%PDF-"):
        if not allow_pdf:
            raise NewsProviderError("PDF extraction is enabled only for registered primary sources")
        try:
            import pymupdf
        except ImportError as error:
            raise NewsProviderError(
                "PyMuPDF is required to extract registered official PDFs"
            ) from error
        try:
            pdf = pymupdf.open(stream=article_bytes, filetype="pdf")
            if pdf.page_count < 1 or pdf.page_count > 32:
                raise NewsProviderError("official PDF page count exceeded the extraction limit")
            paragraphs = [page.get_text("text") for page in pdf]
            full_text = _clean_plain_text("\n".join(paragraphs))
            if len(full_text) > MAX_EXTRACTED_CHARS:
                raise NewsProviderError("official PDF text exceeded the extraction limit")
            title = _clean_plain_text(str((pdf.metadata or {}).get("title") or ""))
            return full_text, title, None, None, None
        except NewsProviderError:
            raise
        except Exception as error:
            raise NewsProviderError("official PDF could not be extracted") from error
    try:
        import trafilatura
    except ImportError as error:
        raise NewsProviderError("trafilatura is required for live article ingestion") from error
    raw_html = article_bytes.decode("utf-8", errors="replace")
    # Trafilatura extracts visible article text and ignores scripts and style blocks.
    # The resulting page text remains untrusted source data and is never executed.
    extracted = trafilatura.extract(
        raw_html,
        url=url,
        include_comments=False,
        include_tables=False,
        include_images=False,
        include_links=False,
        include_formatting=False,
        favor_precision=True,
        output_format="txt",
    )
    metadata = trafilatura.extract_metadata(raw_html, default_url=url)
    text = _clean_plain_text(extracted or "")
    if len(text) > MAX_EXTRACTED_CHARS:
        raise NewsProviderError("article text exceeded the extraction limit")
    title = _clean_plain_text(str(getattr(metadata, "title", "") or ""))
    # Heuristic dates from URL/body/footer are not verified publication times.
    published, updated = _publisher_dates(raw_html)
    if published is None:
        published = _article_header_time(raw_html, url)
    author = _clean_plain_text(str(getattr(metadata, "author", "") or ""))
    return text, title, published, updated, author[:512] or None


_COLLECTION_STATS: ContextVar[dict[str, int] | None] = ContextVar(
    "news_collection_stats", default=None
)
_DISCOVERY_SHORTLIST: ContextVar[list[dict] | None] = ContextVar(
    "news_discovery_shortlist", default=None,
)


def _collection_stat(name: str, count: int = 1) -> None:
    stats = _COLLECTION_STATS.get()
    if stats is not None:
        stats[name] = stats.get(name, 0) + count


async def _wait_bounded(tasks, *, timeout: float):
    """Drain unfinished HTTP tasks before the collection's HTTP client closes."""
    pending = tasks
    try:
        done, pending = await asyncio.wait(tasks, timeout=timeout)
        return done, pending
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


def _discovery_trace_item(item: DiscoveryResult) -> dict[str, str]:
    # Search providers may echo user text in a title or carry secrets in URL
    # parameters. A stable digest allows auditing the shortlist without either.
    return {
        "source_id": item.source_id if item.source_id in SOURCE_BY_ID else "unregistered",
        "url_sha256": content_sha256(item.url),
    }


class CollectionResult(tuple):
    """Legacy two-value result with per-call diagnostics, safe across asyncio tasks."""

    def __new__(cls, documents, warnings, stats, shortlist=()):
        result = super().__new__(cls, (documents, warnings))
        result.stats = dict(stats)
        result.shortlist = list(shortlist)
        result.search_trace = {}
        return result


class LiveNewsCollector:
    """Collect relevant, full-text articles from the allowlisted Vietnamese sources."""

    def __init__(
        self,
        searxng_url: str = "",
        max_articles: int = 16,
        *,
        timeout_seconds: float = 35.0,
        request_timeout_seconds: float = 5.0,
        max_concurrent: int = 4,
        transport: httpx.AsyncBaseTransport | None = None,
        dns_resolver: Callable[[str], Sequence[str]] | None = None,
        artifact_root: str | None = None,
        cache_root: str | Path | None = None,
        now_factory: Callable[[], datetime] | None = None,
        search_provider: SearchProvider | None = None,
        scheduled_rss: bool = False,
    ) -> None:
        self.scheduled_rss = scheduled_rss
        self.searxng_url = "" if scheduled_rss else searxng_url
        self.max_articles = max(1, min(max_articles, 32))
        self.timeout_seconds = max(1.0, min(timeout_seconds, 60.0))
        self.request_timeout_seconds = max(0.5, min(request_timeout_seconds, 12.0))
        self.max_concurrent = max(1, min(max_concurrent, 5))
        self.transport = transport
        self.dns_resolver = dns_resolver
        self.artifacts = NewsArtifactStore(Path(artifact_root)) if artifact_root else None
        self.now_factory = now_factory or (lambda: datetime.now(UTC))
        self.fetch_cache = _PersistentNewsFetchCache(
            cache_root if cache_root is not None else artifact_root
        )
        self.search_provider = search_provider or SearxNGSearchProvider(
            self.searxng_url,
            timeout_seconds=min(self.request_timeout_seconds, 5.0),
            transport=transport,
        )

    async def _discover(self, queries, sources, focus, *, public_query=None):
        if not queries:
            return [], []
        results, warnings = await self.search_provider.search(queries[0], sources, queries[1:])
        has_relevant_results = any(
            _discovery_matches(focus, item)
            and relevant_hit(queries, focus, f"{item.title} {item.summary}")
            for item in results
        )
        missing_queries = []
        if (
            len(focus.subject_groups) > 1 and not focus.event_anchors
            and not focus.required_phrases and not focus.verification and not public_query
        ):
            # Independent issuer lookups must each have a relevant candidate.
            # Keep partner-pair or project searches intact as a single event.
            for group in focus.subject_groups:
                scoped = replace(focus, subject_groups=(group,))
                terms = [term for term in queries if subject_match(scoped, term)]
                if terms and not any(
                    _discovery_matches(scoped, item)
                    and relevant_hit(terms, scoped, f"{item.title} {item.summary}")
                    for item in results
                ):
                    missing_queries.extend(terms)
        if public_query:
            has_relevant_results = has_relevant_results or any(
                _unscoped_candidate_with_topic(focus, item) for item in results
            )
        if (
            (not has_relevant_results or missing_queries) and self.searxng_url
            and isinstance(self.search_provider, SearxNGSearchProvider)
            and any(s.source_type == "media" and s.search_enabled for s in sources)
        ):
            # A healthy empty response and an engine failure both need an
            # independent discovery path. Keep their diagnostics distinct.
            override = public_query
            if not override and (
                not _focused_queries(focus) or focus.verification or len(focus.subject_groups) > 1
            ):
                override = (missing_queries or queries)[:4]
            fallback, fallback_warnings = await self._discover_public(focus, sources, override)
            results.extend(fallback)
            warnings.extend(fallback_warnings)
        return results, list(dict.fromkeys(warnings))

    async def _discover_public(self, focus, sources, query=None):
        from app.contexts.news.infrastructure.search_fallback import PublicNewsSearch

        _collection_stat("public_search_fallback_attempted")
        results, warnings = await PublicNewsSearch(
            timeout_seconds=min(4.5, self.request_timeout_seconds),
            transport=self.transport, dns_resolver=self.dns_resolver,
        ).search(focus, sources, query_override=query)
        _collection_stat("public_search_fallback_results", len(results))
        return results, warnings

    @staticmethod
    def _search_queries(
        query: str | object,
        question: str,
        existing_documents: Sequence[NewsDocument],
    ) -> list[str]:
        focus = query_news_focus(query, question)
        if not safe_expression(getattr(query, "question", question)):
            return []
        if focused := _focused_queries(focus):
            if (
                focus.verification and not focus.required_phrases
                and not _scoped_discovery(focus) and (focus.event_groups or focus.amount_literals)
            ):
                return verification_queries(getattr(query, "question", question), focus)
            if len(focus.subject_groups) <= 1 or focus.event_anchors or focus.required_phrases:
                return list(dict.fromkeys(
                    term for item in focused[:4] if (term := safe_expression(item))
                ))
        if (
            isinstance(query, NewsQuery) and query.source_ids and query.explicit_window
            and query.request_operation in {None, "latest", "impact"}
            and (framing := _PUBLISHER_QUESTION_PREFIX.match(query.question))
        ):
            # Publisher and date are already enforced by the source and time filters.
            # Search the actual subject, without repeating the question's output request.
            body = _PUBLISHER_SUBJECT_REQUEST.sub("", query.question[framing.end():], count=1)
            body = re.split(r"[?!]|\.\s+", body, maxsplit=1)[0]
            if subject := _PUBLISHER_QUESTION_TAIL.split(body, maxsplit=1)[0].strip(" .,;:"):
                subject = _PUBLISHER_TICKER_ALIAS.sub(
                    lambda match: "" if match[1] in query.tickers
                    and match[1] in resolve_tickers(subject[:match.start()]) else match[0],
                    subject,
                )
                return [safe_expression(subject)]
        return compact_queries(query, question, focus)

    @staticmethod
    def _search_sources(query: str | object, question: str) -> list[NewsSource]:
        if isinstance(query, NewsQuery) and query.source_ids:
            return [source for source in NEWS_SOURCES if source.id in query.source_ids]
        folded = _fold(question)
        tickers = set(getattr(query, "tickers", ()) or ()) if not isinstance(query, str) else set()
        if not tickers:
            tickers.update(_query_tickers(question))
        selected_primary: set[str] = set()
        selected_primary.update(
            source.id for source in NEWS_SOURCES
            if source.source_type == "primary"
            and set(source.issuer_tickers) & {str(ticker).upper() for ticker in tickers}
        )
        selected_primary.update(
            source.id for source in NEWS_SOURCES
            if source.source_type == "primary" and any(
                re.search(r"(?<!\w)" + re.escape(_fold(alias)) + r"(?!\w)", folded)
                for alias in source.subject_aliases
            )
        )
        if "FPT" in {str(item).upper() for item in tickers} and "fpt telecom" not in folded:
            selected_primary.add("fpt")
        if any(
            term in folded for term in ("sbv", "lai suat", "tin dung", "monetary", "interest rate")
        ):
            selected_primary.add("sbv")
        if any(
            term in folded
            for term in ("ssc", "thong tu", "nghi dinh", "vi pham", "regulation", "circular")
        ):
            selected_primary.add("ssc")
        if any(term in folded for term in ("hnx", "cong bo thong tin", "listing", "disclosure")):
            selected_primary.add("hnx")
        if tickers:
            selected_primary.update({"hnx", "ssc"})
        if not selected_primary:
            selected_primary.add("hnx")
        media = [source for source in NEWS_SOURCES if source.source_type == "media"]
        primary = [
            source
            for source in NEWS_SOURCES
            if source.source_type == "primary" and source.id in selected_primary
        ]
        return [*media, *primary]

    async def collect(self, query, existing_documents=()) -> CollectionResult:
        stats: dict[str, int] = {}
        token = _COLLECTION_STATS.set(stats)
        shortlist: list[dict] = []
        shortlist_token = _DISCOVERY_SHORTLIST.set(shortlist)
        try:
            with trace_search() as trace:
                documents, warnings = await self._collect(query, existing_documents)
                stats["saved_versions"] = len({document.id for document in documents})
                result = CollectionResult(documents, warnings, stats, shortlist)
                result.search_trace = trace
                return result
        finally:
            _DISCOVERY_SHORTLIST.reset(shortlist_token)
            _COLLECTION_STATS.reset(token)

    async def _collect(
        self,
        query: str | object,
        existing_documents: Sequence[NewsDocument] = (),
    ) -> tuple[list[NewsDocument], list[str]]:
        question = query if isinstance(query, str) else str(getattr(query, "question", ""))
        ranking_question = question
        if not isinstance(query, str):
            requested_tickers = getattr(query, "tickers", ()) or ()
            requested_keywords = getattr(query, "keywords", ()) or ()
            # Request framing such as "mới nhất" is not an article subject.
            # Use the planner's semantic terms to allocate bounded downloads,
            # retaining the original question for discovery/provenance.
            ranking_question = " ".join(
                str(item) for item in (*requested_tickers, *requested_keywords)
            ).strip() or question
            question = " ".join(
                [
                    question,
                    *(str(item) for item in requested_tickers),
                    *(str(item) for item in requested_keywords),
                ]
            )
        question = question.strip()
        if not question:
            return [], ["News collection skipped because the query is empty."]

        warnings: list[str] = []
        discovered: list[DiscoveryResult] = []
        documents: list[NewsDocument] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout_seconds
        search_sources = (
            [source for source in NEWS_SOURCES if source.scheduled_rss]
            if self.scheduled_rss else self._search_sources(query, question)
        )
        query_variants = [] if self.scheduled_rss else self._search_queries(
            query, question, existing_documents,
        )
        record_queries(query_variants)
        focus = SearchFocus() if self.scheduled_rss else query_news_focus(query, question)
        if focused := _focused_queries(focus):
            ranking_question = focused[0]
        reference_sink: dict[str, _Fetched] = {}
        # On-demand refresh reads the query's registered sources. A newly
        # configured foreign issuer feed must not be downloaded for every
        # unrelated Vietnamese company question.
        feeds = [(source, feed_url) for source in search_sources for feed_url in source.feed_urls]
        recent_archive_days = None
        archives = []
        if isinstance(query, NewsQuery) and query.explicit_window:
            today = query.as_of.astimezone(VN_TZ).date()
            end_day = query.window_end.astimezone(VN_TZ).date()
            start_day = query.window_start.astimezone(VN_TZ).date()
            if (
                query.mode == "live" and query.window_basis == "publication"
                and query.request_operation in {None, "latest"}
                and end_day == today and (end_day - start_day).days <= 7
            ):
                recent_archive_days = (start_day, end_day)
            if recent_archive_days is not None or end_day < today:
                archives = [source for source in search_sources if source.id == "fpt"]
        _collection_stat(
            "attempted_discovery_provider_count",
            len(feeds) + len(archives) + bool(self.searxng_url and query_variants),
        )
        try:
            async with _BoundedSourceFetcher(
                timeout_seconds=self.request_timeout_seconds,
                max_concurrent=self.max_concurrent,
                transport=self.transport,
                dns_resolver=self.dns_resolver,
                fetch_cache=self.fetch_cache,
            ) as fetcher:
                if self.scheduled_rss:
                    fetcher.request_interval = max(fetcher.request_interval, 1.0)
                feed_tasks = [
                    asyncio.create_task(self._feed_candidates(fetcher, source, feed_url))
                    for source, feed_url in feeds
                ]
                search_task = None if not query_variants else asyncio.create_task(
                    self._discover(query_variants, search_sources, focus)
                )
                archive_tasks = [
                    asyncio.create_task(discover_archive(
                        fetcher, source, query.question, recent_days=recent_archive_days,
                    ))
                    for source in archives
                ]
                discovery_tasks: set[asyncio.Task[object]] = {
                    *feed_tasks,
                    *archive_tasks,
                }
                if search_task is not None:
                    discovery_tasks.add(search_task)
                if not discovery_tasks:
                    return [], ["No eligible discovery source for this request."]
                discovery_budget = min(14.0, self.timeout_seconds * 0.4)
                done, pending = await _wait_bounded(
                    discovery_tasks,
                    timeout=min(discovery_budget, max(0.1, deadline - loop.time() - 3.0)),
                )
                if pending:
                    _collection_stat("discovery_failures", len(pending))
                    warnings.append(
                        "Some news discovery providers did not finish within their time budget."
                    )
                for (source, _feed_url), task in zip(feeds, feed_tasks, strict=True):
                    if task.cancelled() or task not in done:
                        continue
                    try:
                        outcome = task.result()
                    except PublisherCooldown:
                        _collection_stat("feed_deferred_" + source.id)
                        _collection_stat("discovery_failures")
                        warnings.append(f"RSS discovery failed for {source.name} (publisher rate limit).")
                        continue
                    except Exception as error:
                        _collection_stat(f"feed_error_{source.id}_{type(error).__name__}")
                        _collection_stat("discovery_failures")
                        warnings.append(f"RSS discovery failed for {source.name}.")
                        continue
                    if isinstance(outcome, BaseException):
                        _collection_stat("discovery_failures")
                        warnings.append(f"RSS discovery failed for {source.name}.")
                    else:
                        _collection_stat("successful_discovery_provider_count")
                        discovered.extend(outcome)
                if search_task is not None and search_task in done and not search_task.cancelled():
                    try:
                        searched, search_warnings = search_task.result()
                    except Exception:
                        _collection_stat("discovery_failures")
                        warnings.append("SearxNG discovery provider failed.")
                    else:
                        if self.searxng_url:
                            if searched or not search_warnings:
                                _collection_stat("successful_discovery_provider_count")
                            if search_warnings:
                                _collection_stat("discovery_failures")
                        discovered.extend(searched)
                        warnings.extend(search_warnings)
                for source, task in zip(archives, archive_tasks, strict=True):
                    if task.cancelled() or task not in done:
                        continue
                    try:
                        hits = task.result()
                    except (httpx.HTTPError, OSError, NewsProviderError, ValueError):
                        _collection_stat("discovery_failures")
                        warnings.append(f"Archive discovery failed for {source.name}.")
                        continue
                    _collection_stat("successful_discovery_provider_count")
                    _collection_stat("archive_candidates", len(hits))
                    discovered.extend(
                        DiscoveryResult(
                            source_id=source.id, url=url, title=title,
                            from_recent_publisher_index=recent_archive_days is not None,
                        )
                        for url, title in hits
                    )

                retry_query = (
                    safe_expression(focus.fallback_search_query or "") if query_variants else ""
                )
                scoped_query = query if isinstance(query, NewsQuery) and (
                    retry_query or archives
                ) else None
                can_retry = bool(retry_query) and scoped_query is not None and all(
                    fold_text(retry_query) != fold_text(variant) for variant in query_variants
                )
                direct_limit = max(1, self.max_articles - MAX_REFERENCE_URLS)
                # Reserve a small share of the existing budget for a single
                # focused retry on requests that have a safe shorter query.
                reserve = min(2, direct_limit // 2) if can_retry else 0
                first_deadline = deadline
                if can_retry:
                    first_deadline -= min(6.0, self.timeout_seconds * 0.2)
                handled: set[str] = set()
                first, warm, attempted = await self._collect_discoveries(
                    fetcher, discovered, ranking_question, focus, existing_documents,
                    reference_sink, handled, warnings, deadline=deadline,
                    limit=direct_limit, scoped_query=scoped_query,
                    reserve_for_retry=reserve, retry_deadline=first_deadline,
                )
                documents.extend(first)
                if (
                    can_retry and scoped_query is not None and attempted < direct_limit
                    and not any(
                        _matches_collection_window(scoped_query, item)
                        for item in (*first, *warm)
                    )
                ):
                    retry_budget = min(4.0, deadline - loop.time() - 0.75)
                    if retry_query and retry_budget >= 0.25:
                        _collection_stat("topic_search_retry_attempted")
                        # Don't spend the retry on configured engines that
                        # already failed to produce an admissible result.
                        provider_unavailable = bool(
                            self.searxng_url
                            and isinstance(self.search_provider, SearxNGSearchProvider)
                            and (
                                search_task in pending
                                or any("searxng" in warning.casefold() for warning in warnings)
                            )
                        )
                        retry = (
                            self._discover_public(focus, search_sources, retry_query)
                            if provider_unavailable else self._discover(
                                [retry_query], search_sources, focus, public_query=retry_query,
                            )
                        )
                        try:
                            retried, retry_warnings = await asyncio.wait_for(
                                retry, timeout=retry_budget,
                            )
                        except TimeoutError:
                            warnings.append("Focused news search retry exceeded its time budget.")
                            _collection_stat("discovery_failures")
                        except (httpx.HTTPError, OSError, ValueError, NewsProviderError):
                            warnings.append("Focused news search retry provider failed.")
                            _collection_stat("discovery_failures")
                        else:
                            warnings.extend(retry_warnings)
                            # Carry RSS publication metadata into matching
                            # search hits, and let new ranking pick an untried hit.
                            extra, reused, _attempted = await self._collect_discoveries(
                                fetcher, [*discovered, *retried], retry_query, focus,
                                existing_documents, reference_sink, handled, warnings,
                                deadline=deadline, limit=direct_limit - attempted,
                                scoped_query=scoped_query,
                            )
                            discovered.extend(retried)
                            documents.extend(extra)
                            _collection_stat("topic_search_retry_accepted", sum(
                                _matches_collection_window(scoped_query, item)
                                for item in (*extra, *reused)
                            ))
                _collection_stat("discovered_candidates", len(discovered))
                if documents:
                    documents = await self._backfill_and_relink(
                        fetcher, documents, existing_documents, reference_sink, warnings, deadline,
                    )
                    self._store_artifacts(documents)
        except (httpx.HTTPError, NewsProviderError, UnapprovedNewsSourceError) as error:
            _collection_stat("discovery_failures")
            warnings.append(f"News collection stopped: {type(error).__name__}.")
        if not warnings and not documents:
            stats = _COLLECTION_STATS.get() or {}
            # A valid body can be outside the requested scope or match an
            # immutable version. Both are different from an unreadable article.
            if stats.get("article_requests") and not (stats.get("article_text_verified") or stats.get("reused_cached")):
                warnings.append(
                    "Discovery results were found, but no permitted full article text was available."
                )
            elif not discovered:
                warnings.append("No relevant RSS or search discoveries were available.")
        if any(document.published_at is None for document in documents):
            warnings.append(
                "Some articles have no verified publisher publication date; "
                "the date remains unknown."
            )
        return documents, list(dict.fromkeys(warnings))

    async def _collect_discoveries(
        self,
        fetcher: _BoundedSourceFetcher,
        discovered: Sequence[DiscoveryResult],
        ranking_question: str,
        focus: SearchFocus,
        existing_documents: Sequence[NewsDocument],
        reference_sink: dict[str, _Fetched],
        handled: set[str],
        warnings: list[str],
        *,
        deadline: float,
        limit: int,
        scoped_query: NewsQuery | None,
        reserve_for_retry: int = 0,
        retry_deadline: float | None = None,
    ) -> tuple[list[NewsDocument], list[NewsDocument], int]:
        remaining = [item for item in discovered if item.url not in handled]
        if self.scheduled_rss:
            ranked = self._rank_scheduled_rss(remaining, existing_documents)
        else:
            ranked = self._rank_discovery(remaining, ranking_question, existing_documents, focus=focus)
        shortlist = _DISCOVERY_SHORTLIST.get()
        if shortlist is not None and len(shortlist) < 2:
            shortlist.append({
                "candidate_count": len(ranked),
                "top_before_focus": [_discovery_trace_item(item) for item in ranked[:5]],
            })
            shortlist_entry = shortlist[-1]
        else:
            shortlist_entry = None
        topic_probes: list[DiscoveryResult] = []
        if focus.subject_groups or focus.required_phrases or _scoped_discovery(focus):
            exact = [item for item in ranked if _discovery_matches(focus, item)]
            verification_probes = [
                item for item in ranked
                if item not in exact and item.subject_requires_article_check
                and focus.verification and not focus.required_phrases
                and event_match(focus, f"{item.title} {item.summary}")
            ]
            if _scoped_discovery(focus) and not focus.required_phrases:
                candidates_for_probe = [
                    item for item in ranked if item not in exact and (
                        _needs_topic_body_check(focus, item)
                        or scoped_query is not None and _unscoped_candidate_with_topic(focus, item)
                    )
                ]

                def probe_priority(item):
                    folded = fold_text(f"{item.title} {item.summary}")
                    return (
                        sum(
                            any(phrase_in(folded, alias) for alias in group)
                            for group in focus.required_topic_groups
                        ),
                        item.published_at or datetime.min.replace(tzinfo=UTC),
                    )

                topic_probes = sorted(
                    candidates_for_probe, key=probe_priority, reverse=True,
                )[:2]
            ranked = [*exact, *verification_probes]
            if focus.verification:
                ranked.sort(key=lambda item: focus_score(
                    focus, f"{item.title} {item.summary}",
                ), reverse=True)
            ranked = list(dict.fromkeys([*ranked, *topic_probes]))
        if scoped_query and scoped_query.explicit_window:
            ranked = [
                item for item in ranked
                if not (anchor := _window_timestamp(item.published_at, item.updated_at, scoped_query))
                or _window_contains(scoped_query, anchor, scoped_query.window_start,
                                    scoped_query.window_end)
            ]
        _collection_stat("eligible_candidates", len(ranked))
        if shortlist_entry is not None:
            shortlist_entry["top_after_focus"] = [_discovery_trace_item(item) for item in ranked[:5]]

        warm: list[NewsDocument] = []
        fetchable: list[DiscoveryResult] = []
        for item in ranked:
            if self.scheduled_rss:
                missing = self.fetch_cache.get("article_unavailable", item.url)
                if missing and self._cache_record_is_fresh(missing, MISSING_ARTICLE_CACHE_SECONDS):
                    _collection_stat("skip_missing_" + item.source_id)
                    continue
            saved = self._fresh_existing_article(item, existing_documents)
            if saved is None:
                fetchable.append(item)
            else:
                handled.add(item.url)
                _collection_stat("reused_cached")
                if scoped_query is None or _matches_query(saved, scoped_query):
                    warm.append(saved)

        if scoped_query is not None and not any(
            _matches_collection_window(scoped_query, item) for item in warm
        ):
            limit -= reserve_for_retry
            deadline = retry_deadline if retry_deadline is not None else deadline
        loop = asyncio.get_running_loop()
        remaining_seconds = deadline - loop.time()
        if not fetchable or remaining_seconds <= 0.25 or limit <= 0:
            return [], warm, 0
        request_budget = self.request_timeout_seconds * 2
        fetch_capacity = max(1, int(remaining_seconds / request_budget * self.max_concurrent))
        selected = fetchable[: min(limit, fetch_capacity)]
        handled.update(item.url for item in selected)
        _collection_stat("direct_candidates", len(selected))
        download_tasks = [
            asyncio.create_task(self._download_candidate(
                fetcher, item, existing_documents,
                reference_sink=reference_sink, store_artifact=False,
            ))
            for item in selected
        ]
        done, pending = await _wait_bounded(
            download_tasks, timeout=max(0.0, deadline - loop.time()),
        )
        if pending:
            _collection_stat("article_failures", len(pending))
            warnings.append("Some article downloads exceeded the remaining collection time.")

        documents = []
        for item, task in zip(selected, download_tasks, strict=True):
            if task.cancelled() or task not in done:
                continue
            try:
                document = task.result()
            except ArticleUnavailable:
                if self.scheduled_rss:
                    _collection_stat("missing_" + item.source_id)
                    _collection_stat("rejected_articles")
                    continue
                _collection_stat("article_failures")
                warnings.append(f"Article retrieval failed for {item.source_id}: ArticleUnavailable.")
                continue
            except Exception as error:
                _collection_stat(f"article_error_{item.source_id}_{type(error).__name__}")
                _collection_stat("article_failures")
                warnings.append(
                    f"Article retrieval failed for {item.source_id}: {type(error).__name__}."
                )
                continue
            if document is None:
                # An unchanged HTTP response may have refreshed its validator.
                saved = self._fresh_existing_article(item, existing_documents)
                if saved is not None and (
                    scoped_query is None or _matches_query(saved, scoped_query)
                ):
                    warm.append(saved)
            elif scoped_query is not None:
                if _matches_query(document, scoped_query):
                    documents.append(document)
            elif item not in topic_probes or focus_match(
                focus, f"{document.title} {document.text}", event_required=focus.verification,
            ):
                documents.append(document)
        return documents, warm, len(selected)

    async def collect_urls(self, urls, existing_documents=()) -> CollectionResult:
        stats: dict[str, int] = {}
        token = _COLLECTION_STATS.set(stats)
        try:
            documents, warnings = await self._collect_urls(urls, existing_documents)
            stats["saved_versions"] = len({document.id for document in documents})
            return CollectionResult(documents, warnings, stats)
        finally:
            _COLLECTION_STATS.reset(token)

    async def _collect_urls(
        self,
        urls: Sequence[str],
        existing_documents: Sequence[NewsDocument] = (),
    ) -> tuple[list[NewsDocument], list[str]]:
        """Fetch operator-supplied URLs after resolving each against the source registry."""

        warnings: list[str] = []
        candidates: list[DiscoveryResult] = []
        seen: set[str] = set()
        for url in list(dict.fromkeys(item.strip() for item in urls if item.strip())):
            try:
                source = source_for_url(url)
                canonical = canonicalize_url(url, source=source)
            except (UnapprovedNewsSourceError, ValueError):
                _collection_stat("rejected_articles")
                warnings.append(
                    "An input URL was rejected because it is outside the approved source registry."
                )
                continue
            if canonical in seen:
                continue
            seen.add(canonical)
            slug = urlsplit(canonical).path.rsplit("/", 1)[-1] or source.name
            candidates.append(
                DiscoveryResult(
                    source_id=source.id,
                    url=canonical,
                    title=_clean_plain_text(slug.replace("-", " ").replace("_", " "))[:1000],
                )
            )
        direct_limit = max(
            1,
            self.max_articles - min(MAX_REFERENCE_URLS, self.max_articles - 1),
        )
        candidates = candidates[:direct_limit]
        if not candidates:
            return [], list(dict.fromkeys(warnings))
        documents: list[NewsDocument] = []
        reference_sink: dict[str, _Fetched] = {}
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout_seconds
        try:
            async with _BoundedSourceFetcher(
                timeout_seconds=self.request_timeout_seconds,
                max_concurrent=self.max_concurrent,
                transport=self.transport,
                dns_resolver=self.dns_resolver,
            ) as fetcher:
                tasks = [
                    asyncio.create_task(
                        self._download_candidate(
                            fetcher,
                            candidate,
                            existing_documents,
                            reference_sink=reference_sink,
                            store_artifact=False,
                        )
                    )
                    for candidate in candidates
                ]
                done, pending = await _wait_bounded(
                    tasks,
                    timeout=min(
                        self.timeout_seconds,
                        max(0.0, deadline - loop.time()),
                    ),
                )
                if pending:
                    _collection_stat("article_failures", len(pending))
                    warnings.append("Some approved URLs exceeded the collection time budget.")
                for candidate, task in zip(candidates, tasks, strict=True):
                    if task.cancelled() or task not in done:
                        continue
                    try:
                        document = task.result()
                    except Exception as error:
                        _collection_stat("article_failures")
                        warnings.append(
                            f"Article retrieval failed for {candidate.source_id}: "
                            f"{type(error).__name__}."
                        )
                        continue
                    if document is not None:
                        documents.append(document)
                if documents:
                    documents = await self._backfill_and_relink(
                        fetcher, documents, existing_documents, reference_sink, warnings, deadline,
                    )
                    self._store_artifacts(documents)
        except (httpx.HTTPError, NewsProviderError, UnapprovedNewsSourceError) as error:
            _collection_stat("article_failures")
            warnings.append(f"Approved URL collection stopped: {type(error).__name__}.")
        if candidates and not documents and not warnings:
            warnings.append("Approved URLs yielded no permitted full article text.")
        if any(document.published_at is None for document in documents):
            warnings.append(
                "Some articles have no verified publisher publication date; "
                "the date remains unknown."
            )
        return documents, list(dict.fromkeys(warnings))

    async def _feed_candidates(
        self,
        fetcher: _BoundedSourceFetcher,
        source: NewsSource,
        feed_url: str,
    ) -> list[DiscoveryResult]:
        cached = _RSS_CACHE.get(feed_url)
        now = time.monotonic()
        if cached and now - cached[0] < RSS_CACHE_SECONDS:
            return list(cached[1])

        record = self.fetch_cache.get("rss", feed_url)
        if record is not None and record.payload.get("version") != 2:
            # Old parsed feeds conflate the publication and update clocks.
            record = None
        if record is not None and self._cache_record_is_fresh(record, RSS_CACHE_SECONDS):
            results = self._decode_discoveries(record.payload, source)
            _RSS_CACHE[feed_url] = (now, results)
            return results

        async def read_feed():
            return await fetcher.get(
                feed_url,
                source,
                max_bytes=MAX_RSS_BYTES,
                if_none_match=record.etag if record else None,
                if_modified_since=record.last_modified if record else None,
            )
        try:
            try:
                fetched = await read_feed()
            except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ConnectError):
                if not self.scheduled_rss:
                    raise
                _collection_stat("feed_retry_" + source.id)
                await asyncio.sleep(0.5)
                fetched = await read_feed()
            if fetched.status_code == 304:
                if record is None:
                    raise NewsProviderError("publisher returned 304 without a saved RSS feed")
                results = self._decode_discoveries(record.payload, source)
            else:
                results = _parse_rss_feed(fetched.body, source)
        except (httpx.TimeoutException, TimeoutError, asyncio.CancelledError):
            observe_rss(source.id, "timeout", "provider_timeout")
            raise
        except PublisherCooldown:
            observe_rss(source.id, "failed", "publisher_rate_limited")
            raise
        except Exception:
            observe_rss(source.id, "failed", "provider_failed")
            raise
        observe_rss(source.id, "ok")
        if fetched.status_code == 304:
            self.fetch_cache.put(
                "rss",
                feed_url,
                payload=record.payload,
                etag=fetched.headers.get("etag") or record.etag,
                last_modified=fetched.headers.get("last-modified") or record.last_modified,
                checked_at=self._now_utc(),
            )
        else:
            payload = self._encode_discoveries(results)
            self.fetch_cache.put(
                "rss",
                feed_url,
                payload=payload,
                etag=fetched.headers.get("etag"),
                last_modified=fetched.headers.get("last-modified"),
                checked_at=self._now_utc(),
            )
        _RSS_CACHE[feed_url] = (now, results)
        return results

    def _now_utc(self) -> datetime:
        now = self.now_factory()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("collector clock must return a timezone-aware datetime")
        return now.astimezone(UTC)

    def _cache_record_is_fresh(self, record: _FetchCacheRecord, max_age_seconds: int) -> bool:
        age = (self._now_utc() - record.checked_at).total_seconds()
        return 0 <= age < max_age_seconds

    @staticmethod
    def _encode_discoveries(results: Sequence[DiscoveryResult]) -> dict[str, object]:
        return {
            "version": 2,
            "items": [
                {
                    "source_id": result.source_id,
                    "url": result.url,
                    "title": result.title,
                    "summary": result.summary[:1000],
                    "published_at": result.published_at.isoformat()
                    if result.published_at
                    else None,
                    "updated_at": result.updated_at.isoformat() if result.updated_at else None,
                }
                for result in results
            ],
        }

    @staticmethod
    def _decode_discoveries(
        payload: dict[str, object], source: NewsSource
    ) -> list[DiscoveryResult]:
        items = payload.get("items")
        if payload.get("version") != 2 or not isinstance(items, list):
            return []
        results: list[DiscoveryResult] = []
        for item in items:
            if not isinstance(item, dict) or item.get("source_id") != source.id:
                continue
            try:
                published = item.get("published_at")
                updated = item.get("updated_at")
                results.append(
                    DiscoveryResult(
                        source_id=source.id,
                        url=canonicalize_url(str(item["url"]), source=source),
                        title=str(item["title"])[:1000],
                        summary=str(item.get("summary") or "")[:1000],
                        published_at=datetime.fromisoformat(published) if published else None,
                        updated_at=datetime.fromisoformat(updated) if updated else None,
                    )
                )
            except (KeyError, TypeError, ValueError, UnapprovedNewsSourceError):
                continue
        return results

    def _rank_scheduled_rss(
        self, candidates: Sequence[DiscoveryResult], existing_documents: Sequence[NewsDocument],
    ) -> list[DiscoveryResult]:
        """Allocate the fetch budget across publishers and avoid rechecking the same URLs first."""
        latest: dict[str, NewsDocument] = {}
        for document in existing_documents:
            previous = latest.get(document.canonical_url)
            if previous is None or document.ingested_at > previous.ingested_at:
                latest[document.canonical_url] = document
        oldest = datetime.min.replace(tzinfo=UTC)
        by_source: dict[str, dict[str, DiscoveryResult]] = {}
        for item in sorted(
            candidates, key=lambda candidate: candidate.updated_at or candidate.published_at or oldest,
            reverse=True,
        ):
            if is_article_url(item.url):
                by_source.setdefault(item.source_id, {}).setdefault(item.url, item)

        def priority(item: DiscoveryResult) -> tuple[int, float, str]:
            previous = latest.get(item.url)
            dated = item.updated_at or item.published_at
            if previous is None:
                return (0, -dated.timestamp() if dated else 0.0, item.url)
            if self._discovery_metadata_changed(item, previous):
                return (1, -dated.timestamp() if dated else 0.0, item.url)
            record = self.fetch_cache.get("article", self._article_cache_key(item.source_id, item.url))
            checked = record.checked_at if record else previous.ingested_at
            return (2, checked.timestamp(), item.url)

        queues = [sorted(items.values(), key=priority) for items in by_source.values()]
        return [item for batch in zip_longest(*queues) for item in batch if item is not None]

    @staticmethod
    def _rank_discovery(
        results: Sequence[DiscoveryResult],
        query: str,
        existing_documents: Sequence[NewsDocument],
        *,
        focus: SearchFocus | None = None,
    ) -> list[DiscoveryResult]:
        unique: dict[str, tuple[int, DiscoveryResult]] = {}
        for result in results:
            score = _relevance(result, query)
            if result.from_recent_publisher_index and focus and subject_match(focus, result.title):
                # Publisher sitemap slugs are lowercase, unlike symbols found
                # in article titles. Prioritize this approved source and verify
                # the article's date and subject after fetching the body.
                score = max(score, 13) + 4
            if focus and _scoped_discovery(focus):
                # A validated topic can match without the usual ticker or
                # token length heuristic (for example the two-letter term AI).
                if _discovery_matches(focus, result):
                    score += 20
                elif _needs_topic_body_check(focus, result) or (
                    focus.fallback_search_query and _unscoped_candidate_with_topic(focus, result)
                ):
                    score += 1
            if score <= 0:
                continue
            prior = unique.get(result.url)
            if prior is None:
                unique[result.url] = (score, result)
            else:
                chosen = result if score > prior[0] else prior[1]
                # Search has no verified dates. Retain publisher RSS timestamps
                # even if its title/summary scored lower than the search hit.
                merged = replace(
                    chosen,
                    published_at=chosen.published_at
                    or result.published_at
                    or prior[1].published_at,
                    updated_at=chosen.updated_at or result.updated_at or prior[1].updated_at,
                )
                unique[result.url] = (max(score, prior[0]), merged)
        candidates = [(score, result) for score, result in unique.values()]
        candidates.sort(
            key=lambda pair: (
                pair[0],
                pair[1].published_at or datetime.min.replace(tzinfo=UTC),
                pair[1].url,
            ),
            reverse=True,
        )
        return [result for _, result in candidates]

    async def _download_candidate(
        self,
        fetcher: _BoundedSourceFetcher,
        result: DiscoveryResult,
        existing_documents: Sequence[NewsDocument],
        *,
        reference_sink: dict[str, _Fetched] | None = None,
        expected_anchor: str | None = None,
        store_artifact: bool = True,
        prefer_article_dates: bool = False,
    ) -> NewsDocument | None:
        source = SOURCE_BY_ID.get(result.source_id)
        if source is None:
            raise UnapprovedNewsSourceError(f"unregistered source: {result.source_id}")
        canonical_url = canonicalize_url(result.url, source=source)
        if not is_article_url(canonical_url):
            _collection_stat("rejected_articles")
            return None
        previous = [
            document
            for document in existing_documents
            if document.source_id == source.id and document.canonical_url == canonical_url
        ]
        latest = max(previous, key=lambda document: document.ingested_at, default=None)
        cache_key = self._article_cache_key(source.id, canonical_url)
        record = self.fetch_cache.get("article", cache_key)
        can_reuse_validator = (
            latest is not None
            and record is not None
            and record.payload == self._article_cache_payload()
            and record.content_hash
            == getattr(latest, "source_content_hash", latest.content_hash)
            and not self._discovery_metadata_changed(result, latest)
        )
        if (
            can_reuse_validator
            and self._cache_record_is_fresh(record, ARTICLE_CACHE_SECONDS)
        ):
            _collection_stat("reused_cached")
            return None
        for attempt in range(2):
            try:
                fetched = await _fetch_article_once(
                    fetcher, canonical_url, source, record if can_reuse_validator else None,
                )
            except ArticleUnavailable:
                if self.scheduled_rss:
                    self.fetch_cache.put(
                        "article_unavailable", result.url, payload={}, etag=None,
                        last_modified=None, checked_at=datetime.now(UTC),
                    )
                raise
            except (httpx.RemoteProtocolError, httpx.TimeoutException, httpx.ConnectError) as exc:
                if attempt or (not self.scheduled_rss and not isinstance(
                    exc, (httpx.RemoteProtocolError, httpx.ReadTimeout)
                )):
                    raise
                _collection_stat("article_retries")
                if self.scheduled_rss:
                    await asyncio.sleep(0.5)
            else:
                break
        if fetched.status_code == 304:
            if not can_reuse_validator or latest is None or record is None:
                raise NewsProviderError("publisher returned 304 without a saved article revision")
            _collection_stat("reused_cached")
            self.fetch_cache.put(
                "article",
                cache_key,
                payload=self._article_cache_payload(),
                etag=fetched.headers.get("etag") or record.etag,
                last_modified=fetched.headers.get("last-modified") or record.last_modified,
                checked_at=self._now_utc(),
                content_hash=record.content_hash,
            )
            return None
        _collection_stat("article_fetched")
        final_url = canonicalize_url(fetched.url, source=source)
        if not is_article_url(final_url):
            _collection_stat("rejected_articles")
            return None
        if final_url != canonical_url:
            # Do not attach a stale URL's metadata or version chain to the
            # publisher's new destination after a redirect.
            canonical_url = final_url
            result = replace(result, published_at=None, updated_at=None)
            previous = [
                document for document in existing_documents
                if document.source_id == source.id and document.canonical_url == canonical_url
            ]
            cache_key = self._article_cache_key(source.id, canonical_url)
            record = None
        full_text, extracted_title, article_published, article_updated, author = _extract_article(
            fetched.body,
            fetched.url,
            content_type=fetched.headers.get("content-type", ""),
            allow_pdf=source.source_type == "primary",
        )
        if len(full_text) < 120:
            _collection_stat("rejected_articles")
            # RSS and search excerpts identify articles; only full-text extraction
            # can become a source document used for factual claims.
            return None
        _collection_stat("article_extracted")
        if expected_anchor and (
            not extracted_title or not _reference_title_matches(expected_anchor, extracted_title)
        ):
            # A link is followed only when its informative body anchor resolves
            # to the fetched article's own title, excluding unrelated links.
            _collection_stat("rejected_articles")
            return None
        # A source revision includes publisher metadata; metadata-only edits
        # must not silently reuse the old version or overwrite frozen snapshots.
        # RSS may put the latest edit into pubDate. The publisher page wins
        # on conflicting dates. Keep a feed's more precise publication clock
        # when the page supplies only local midnight on the very same day.
        published_at = article_published or result.published_at
        if article_published and result.published_at and not prefer_article_dates:
            local = article_published.astimezone(VN_TZ)
            if (
                local.time() == datetime.min.time()
                and local.date() == result.published_at.astimezone(VN_TZ).date()
                and result.published_at != article_updated
            ):
                published_at = result.published_at
        updated_at = article_updated or result.updated_at
        # A search hit's title is as untrusted as its snippet. Only derive
        # issuer labels, version hashes and evidence from the publisher page.
        title = extracted_title or full_text[:160].rstrip()
        source_hash = content_sha256(
            json.dumps(
                {
                    "ingestion_rules": ARTICLE_INGESTION_RULES_VERSION,
                    "text": full_text,
                    "title": title,
                    "published_at": published_at.isoformat() if published_at else None,
                    "updated_at": updated_at.isoformat() if updated_at else None,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        if any(
            getattr(document, "source_content_hash", document.content_hash) == source_hash
            for document in previous
        ):
            self.fetch_cache.put(
                "article",
                cache_key,
                payload=self._article_cache_payload(),
                etag=fetched.headers.get("etag") or (record.etag if record else None),
                last_modified=fetched.headers.get("last-modified")
                or (record.last_modified if record else None),
                checked_at=self._now_utc(),
                content_hash=source_hash,
            )
            _collection_stat("reused_cached")
            return None
        retention = (
            "full" if source.source_type == "primary" and source.full_text_retention else "excerpt"
        )
        retained_text = full_text
        if retention == "excerpt":
            retained_text = _retained_excerpt(full_text)
        else:
            retained_text = _clean_plain_text(retained_text)
        if not retained_text:
            _collection_stat("rejected_articles")
            return None
        _collection_stat("article_text_verified")
        stored_hash = content_sha256(retained_text)
        document_id = "news_" + content_sha256(f"{source.id}\0{canonical_url}\0{source_hash}")
        now = self.now_factory()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("collector clock must return a timezone-aware datetime")
        ingested_at = now.astimezone(UTC)
        first_seen_at = min(
            (document.first_seen_at for document in previous),
            default=ingested_at,
        )
        available_at = max(
            [ingested_at, *(stamp for stamp in (published_at, updated_at) if stamp is not None)]
        )
        annotations = extract_event_annotations(retained_text)
        tickers = article_tickers(title, full_text)
        topics = self._topics_in_text(f"{title} {full_text}")
        country = self._country_from_text(
            f"{title} {retained_text}", tickers
        )
        if source.source_type == "primary":
            # Do not relabel a foreign issuer's own announcement as Vietnamese
            # merely because it uses the same primary-source adapter.
            country = source.country
        event_id, related_ids = _event_lineage(
            canonical_url, retained_text, fetched.body, existing_documents, previous
        )
        document = NewsDocument.model_validate(
            {
                "id": document_id,
                "author": author,
                "original_url": fetched.url if len(fetched.url) <= 2048 else None,
                "source_id": source.id,
                "source_name": source.name,
                "source_type": source.source_type,
                "origin_group": source.origin_group,
                "canonical_url": canonical_url,
                "title": title,
                "text": retained_text,
                "content_hash": stored_hash,
                "source_content_hash": source_hash,
                "published_at": published_at,
                "updated_at": updated_at,
                "first_seen_at": first_seen_at,
                "ingested_at": ingested_at,
                "available_at": available_at,
                "tickers": tickers,
                "topics": topics,
                "country": country,
                "event_id": event_id,
                **_event_values(annotations),
                "supersedes": [prior.id for prior in previous if prior.id],
                "related_document_ids": related_ids,
                "retention": retention,
            }
        )
        self.fetch_cache.put(
            "article",
            cache_key,
            payload=self._article_cache_payload(),
            etag=fetched.headers.get("etag") or (record.etag if record else None),
            last_modified=fetched.headers.get("last-modified")
            or (record.last_modified if record else None),
            checked_at=self._now_utc(),
            content_hash=source_hash,
        )
        if reference_sink is not None:
            reference_sink[document.id] = fetched
        if store_artifact and self.artifacts is not None:
            self.artifacts.store(document, source_content_hash=source_hash)
        return document

    @staticmethod
    def _article_cache_key(source_id: str, canonical_url: str) -> str:
        return f"{source_id}\0{canonical_url}"

    @staticmethod
    def _article_cache_payload() -> dict[str, object]:
        return {
            "version": 2,
            "ingestion_rules": ARTICLE_INGESTION_RULES_VERSION,
        }

    @staticmethod
    def _discovery_metadata_changed(
        result: DiscoveryResult, latest: NewsDocument
    ) -> bool:
        return bool(
            (result.published_at is not None and result.published_at != latest.published_at)
            or (result.updated_at is not None and result.updated_at != latest.updated_at)
        )

    def _fresh_existing_article(
        self,
        result: DiscoveryResult,
        existing_documents: Sequence[NewsDocument],
    ) -> NewsDocument | None:
        source = SOURCE_BY_ID.get(result.source_id)
        if source is None:
            return None
        try:
            canonical_url = canonicalize_url(result.url, source=source)
        except (UnapprovedNewsSourceError, ValueError):
            return None
        latest = max(
            (
                document
                for document in existing_documents
                if document.source_id == source.id and document.canonical_url == canonical_url
            ),
            key=lambda document: document.ingested_at,
            default=None,
        )
        if latest is None or self._discovery_metadata_changed(result, latest):
            return None
        record = self.fetch_cache.get(
            "article", self._article_cache_key(source.id, canonical_url)
        )
        if (
            record is not None
            and record.payload == self._article_cache_payload()
            and record.content_hash
            == getattr(latest, "source_content_hash", latest.content_hash)
            and self._cache_record_is_fresh(record, ARTICLE_CACHE_SECONDS)
        ):
            materialize = getattr(latest, "materialize", None)
            return materialize() if materialize is not None else latest
        return None

    async def _backfill_and_relink(
        self,
        fetcher: _BoundedSourceFetcher,
        documents: list[NewsDocument],
        existing_documents: Sequence[NewsDocument],
        reference_sink: dict[str, _Fetched],
        warnings: list[str],
        deadline: float,
    ) -> list[NewsDocument]:
        referenced, reference_warnings = await self._backfill_references(
            fetcher, documents, existing_documents, reference_sink, deadline,
        )
        documents.extend(referenced)
        warnings.extend(reference_warnings)
        return self._relink_documents(documents, existing_documents, reference_sink)

    async def _backfill_references(
        self,
        fetcher: _BoundedSourceFetcher,
        documents: Sequence[NewsDocument],
        existing_documents: Sequence[NewsDocument],
        reference_sink: dict[str, _Fetched],
        deadline: float,
    ) -> tuple[list[NewsDocument], list[str]]:
        """Follow at most two informative article-body references within the caller deadline."""

        added: list[NewsDocument] = []
        warnings: list[str] = []
        known_documents = [*existing_documents, *documents]
        seen_urls = {document.canonical_url for document in known_documents}
        frontier = list(documents)
        followed = 0
        loop = asyncio.get_running_loop()
        for _depth in range(1, MAX_REFERENCE_DEPTH + 1):
            remaining_capacity = min(
                MAX_REFERENCE_URLS - followed,
                self.max_articles - len(documents) - len(added),
            )
            if remaining_capacity <= 0 or loop.time() >= deadline:
                break
            candidates: list[tuple[DiscoveryResult, str]] = []
            for document in frontier:
                fetched = reference_sink.get(document.id)
                if fetched is None:
                    continue
                for target, source_id, anchor in _article_reference_candidates(
                    document.canonical_url, fetched.body, document.text
                ):
                    if target in seen_urls:
                        continue
                    seen_urls.add(target)
                    candidates.append(
                        (DiscoveryResult(source_id=source_id, url=target, title=anchor), anchor)
                    )
                    if len(candidates) >= remaining_capacity:
                        break
                if len(candidates) >= remaining_capacity:
                    break
            if not candidates:
                break
            followed += len(candidates)
            tasks = [
                asyncio.create_task(
                    self._download_candidate(
                        fetcher,
                        result,
                        known_documents,
                        reference_sink=reference_sink,
                        expected_anchor=anchor,
                        store_artifact=False,
                    )
                )
                for result, anchor in candidates
            ]
            done, pending = await _wait_bounded(
                tasks,
                timeout=max(0.0, deadline - loop.time()),
            )
            if pending:
                _collection_stat("article_failures", len(pending))
                warnings.append(
                    "Some approved original-article references exceeded the time budget."
                )
            frontier = []
            for (result, _anchor), task in zip(candidates, tasks, strict=True):
                if task.cancelled() or task not in done:
                    continue
                try:
                    document = task.result()
                except Exception as error:
                    _collection_stat("article_failures")
                    warnings.append(
                        f"Original-article backfill failed for {result.source_id}: "
                        f"{type(error).__name__}."
                    )
                    continue
                if document is not None:
                    added.append(document)
                    known_documents.append(document)
                    frontier.append(document)
            if not frontier:
                break
        return added, list(dict.fromkeys(warnings))

    @staticmethod
    def _relink_documents(
        documents: Sequence[NewsDocument],
        existing_documents: Sequence[NewsDocument],
        reference_sink: dict[str, _Fetched],
    ) -> list[NewsDocument]:
        """Resolve relationships after all fetched originals are available."""

        all_known = [*existing_documents, *documents]
        updated: dict[str, NewsDocument] = {}
        for document in documents:
            fetched = reference_sink.get(document.id)
            if fetched is None:
                updated[document.id] = document
                continue
            previous = [
                item
                for item in existing_documents
                if item.source_id == document.source_id
                and item.canonical_url == document.canonical_url
            ]
            event_id, related_ids = _event_lineage(
                document.canonical_url,
                document.text,
                fetched.body,
                all_known,
                previous,
            )
            updated[document.id] = document.model_copy(
                update={"event_id": event_id, "related_document_ids": related_ids}
            )

        # Make newly fetched reference pairs navigable in both directions while
        # leaving already persisted source documents immutable.
        for document in list(updated.values()):
            for related_id in document.related_document_ids:
                related = updated.get(related_id)
                if related is not None:
                    updated[related_id] = related.model_copy(
                        update={
                            "related_document_ids": sorted(
                                {*related.related_document_ids, document.id}
                            )
                        }
                    )
        return list(updated.values())

    def _store_artifacts(self, documents: Sequence[NewsDocument]) -> None:
        if self.artifacts is None:
            return
        for document in documents:
            self.artifacts.store(
                document,
                source_content_hash=document.source_content_hash,
            )

    @staticmethod
    def _topics_in_text(text: str) -> list[str]:
        folded = _fold(text)
        terms = {
            "dividend": ("co tuc", "dividend"),
            "financial_results": ("loi nhuan", "doanh thu", "ket qua kinh doanh", "earnings"),
            "corporate_action": ("phat hanh", "chia tach", "co phieu thuong", "capital increase"),
            "regulation": ("quy dinh", "thong tu", "nghi dinh", "regulation", "circular"),
            "monetary_policy": ("lai suat", "tin dung", "monetary policy", "interest rate"),
            "governance": ("dai hoi co dong", "hoi dong quan tri", "shareholder meeting"),
        }
        return sorted(
            topic for topic, needles in terms.items() if any(needle in folded for needle in needles)
        )

    @staticmethod
    def _country_from_text(text: str, tickers: Sequence[str]) -> str:
        folded = _fold(text)
        vietnam_cues = (
            "viet nam",
            "vietnam",
            "vietnamese",
            "vnindex",
            "vn-index",
            "upcom",
            "ngan hang nha nuoc",
            "uy ban chung khoan nha nuoc",
            "hose",
            "hnx",
            "ho chi minh",
            "ha noi",
            "dong viet nam",
            "vnd",
        )
        if tickers or any(cue in folded for cue in vietnam_cues):
            return "VN"
        international_cues = (
            "federal reserve",
            "fed rate",
            "wall street",
            "s&p 500",
            "nasdaq",
            "dow jones",
            "european central bank",
            "ecb",
            "central bank of china",
            "people's bank of china",
            "ngan hang trung uong chau au",
            "ngan hang nhan dan trung quoc",
            "bank of japan",
            "boj",
            "china",
            "trung quoc",
            "beijing",
            "bac kinh",
            "united states",
            "hoa ky",
            "u.s. market",
            "global market",
            "world oil",
            "brent crude",
            "wti crude",
            "european market",
            "japanese yen",
            "us dollar index",
        )
        if any(cue in folded for cue in international_cues):
            return "INT"
        return "unknown"
