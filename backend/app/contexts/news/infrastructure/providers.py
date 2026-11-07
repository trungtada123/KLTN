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
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import httpx
from app.contexts.market.infrastructure.fixture_provider import UNIVERSE
from app.contexts.news.application.planner import resolve_tickers
from app.contexts.news.application.ports import SearchProvider
from app.contexts.news.domain.models import NewsDocument, content_sha256
from app.contexts.news.infrastructure.artifacts import (
    EventAnnotations,
    NewsArtifactStore,
    extract_event_annotations,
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
ARTICLE_INGESTION_RULES_VERSION = "news-v2-verified-dates-entities-lineage"
_USER_AGENT = "FinAgentNewsReader/1.0 (+https://finagent.local/news-ingestion)"
_SUPPORTED_TICKERS = frozenset(row[0] for row in UNIVERSE)


class NewsProviderError(RuntimeError):
    """A source failed or violated the bounded fetch policy."""


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    source_id: str
    url: str
    title: str
    summary: str = ""
    published_at: datetime | None = None
    updated_at: datetime | None = None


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
    source_time = getattr(entry, parsed_key, None)
    if source_time:
        try:
            return datetime(*source_time[:6], tzinfo=UTC)
        except (TypeError, ValueError):
            pass
    return _parse_source_datetime(getattr(entry, primary, None))


def _clean_plain_text(text: str) -> str:
    text = html.unescape(text)
    text = text.replace("\x00", " ")
    return re.sub(r"\s+", " ", text).strip()


def _fold(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _query_tickers(query: str) -> list[str]:
    candidates = re.findall(r"(?<![A-Za-z0-9])[A-Z][A-Z0-9&]{1,5}(?![A-Za-z0-9])", query)
    return list(
        dict.fromkeys(
            ticker for ticker in candidates if ticker not in _COMMON_UPPERCASE and len(ticker) <= 5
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
    related = [doc for doc in existing if policy and _policy_reference(doc.text) == policy]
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
    ) -> None:
        self.timeout = httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 4.0))
        self.transport = transport
        self.dns_resolver = dns_resolver
        self.dns_timeout_seconds = min(3.0, max(0.25, timeout_seconds))
        self.max_body_bytes = max_body_bytes
        self.semaphore = asyncio.Semaphore(max(1, min(max_concurrent, 8)))
        self._robots: dict[str, tuple[float, RobotFileParser | None, bool]] = {}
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
        return canonical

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
            async with self.semaphore:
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
            return [], ["SearxNG discovery configuration is invalid."]
        # This endpoint is operator-configured and may be a local Compose service.
        # Its returned article URLs still pass the strict publisher allowlist.
        timeout = self.timeout
        queries = list(
            dict.fromkeys(item.strip() for item in (query, *query_variants) if item.strip())
        )[:4]
        source_groups = [
            [item for item in sources if item.source_type == "media" and item.search_enabled],
            [item for item in sources if item.source_type == "primary" and item.search_enabled],
        ]
        source_groups = [group for group in source_groups if group]
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                trust_env=False,
                transport=self.transport,
            ) as client:
                task_specs = [
                    (search_query, group) for search_query in queries for group in source_groups
                ]
                tasks = [
                    self._search_group(client, search_query, group)
                    for search_query, group in task_specs
                ]
                outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        except (httpx.HTTPError, TimeoutError, ValueError):
            return [], ["SearxNG discovery provider failed."]
        results: list[DiscoveryResult] = []
        warnings: list[str] = []
        for (_, group), outcome in zip(task_specs, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                group_name = (
                    "official sources" if group[0].source_type == "primary" else "publishers"
                )
                warnings.append(f"SearxNG discovery failed for {group_name}.")
            else:
                results.extend(outcome)
        return results, warnings

    async def _search_group(
        self,
        client: httpx.AsyncClient,
        query: str,
        sources: Sequence[NewsSource],
    ) -> list[DiscoveryResult]:
        domain_clause = " OR ".join(
            f"site:{domain}" for source in sources for domain in source.domains
        )
        search_text = f"{domain_clause} ({query})"
        params = urlencode(
            {
                "q": search_text,
                "format": "json",
                "categories": "general,news",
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
                if not 200 <= response.status_code < 300:
                    raise NewsProviderError(f"SearxNG returned HTTP {response.status_code}")
                body = await _bounded_response_body(response, 512 * 1024)
        payload = json.loads(body.decode("utf-8"))
        raw_results = payload.get("results", [])
        if not isinstance(raw_results, list):
            raise NewsProviderError("SearxNG returned an invalid result list")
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
        if tag == "script" and attributes.get("type", "").casefold() == "application/ld+json":
            self._json_buffer = []

    def handle_data(self, data):
        if self._json_buffer is not None:
            self._json_buffer.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._json_buffer is not None:
            self.json_scripts.append("".join(self._json_buffer))
            self._json_buffer = None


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
                    if value.get(source_key):
                        parser.dates.setdefault(target_key, value[source_key])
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
) -> tuple[str, str, datetime | None, datetime | None]:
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
            return full_text, title, None, None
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
    return text, title, published, updated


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
    ) -> None:
        self.searxng_url = searxng_url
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
            searxng_url,
            timeout_seconds=min(self.request_timeout_seconds, 5.0),
            transport=transport,
        )

    @staticmethod
    def _search_queries(
        query: str | object,
        question: str,
        existing_documents: Sequence[NewsDocument],
    ) -> list[str]:
        tickers = list(getattr(query, "tickers", ()) or ()) if not isinstance(query, str) else []
        if not tickers:
            tickers = _query_tickers(question)
        topics = list(getattr(query, "topics", ()) or ()) if not isinstance(query, str) else []
        keywords = list(getattr(query, "keywords", ()) or ()) if not isinstance(query, str) else []
        context = " ".join([*tickers[:4], *topics[:3], *keywords[:4]]).strip()
        context = context or question
        variants = [
            question,
            f"{context} latest official announcement disclosure results",
            f"{context} history announcement filing event",
            f"{context} update correction withdrawn cancelled cancellation",
        ]
        if not isinstance(query, str):
            window_start = getattr(query, "window_start", None)
            window_end = getattr(query, "window_end", None)
            explicit = bool(getattr(query, "explicit_window", False))
            if window_start is not None and window_end is not None and explicit:
                variants[2] += (
                    f" after:{window_start.date().isoformat()} "
                    f"before:{window_end.date().isoformat()}"
                )
        if existing_documents:
            recent = sorted(
                existing_documents,
                key=lambda document: document.available_at,
                reverse=True,
            )[:2]
            for document in recent:
                if document.title.strip():
                    reference = (
                        f'"{document.title[:180]}" update correction withdrawal cancellation'
                    )
                    variants[-1] += f" related to {reference}"
                    break
        return list(dict.fromkeys(value.strip() for value in variants if value.strip()))[:4]

    @staticmethod
    def _search_sources(query: str | object, question: str) -> list[NewsSource]:
        folded = _fold(question)
        tickers = set(getattr(query, "tickers", ()) or ()) if not isinstance(query, str) else set()
        tickers.update(_query_tickers(question))
        selected_primary: set[str] = set()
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

    async def collect(
        self,
        query: str | object,
        existing_documents: Sequence[NewsDocument] = (),
    ) -> tuple[list[NewsDocument], list[str]]:
        question = query if isinstance(query, str) else str(getattr(query, "question", ""))
        if not isinstance(query, str):
            requested_tickers = getattr(query, "tickers", ()) or ()
            requested_keywords = getattr(query, "keywords", ()) or ()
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
        reused_count = 0
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout_seconds
        search_sources = self._search_sources(query, question)
        query_variants = self._search_queries(query, question, existing_documents)
        reference_sink: dict[str, _Fetched] = {}
        feeds = [(source, feed_url) for source in NEWS_SOURCES for feed_url in source.feed_urls]
        try:
            async with _BoundedSourceFetcher(
                timeout_seconds=self.request_timeout_seconds,
                max_concurrent=self.max_concurrent,
                transport=self.transport,
                dns_resolver=self.dns_resolver,
            ) as fetcher:
                feed_tasks = [
                    asyncio.create_task(self._feed_candidates(fetcher, source, feed_url))
                    for source, feed_url in feeds
                ]
                search_task = asyncio.create_task(
                    self.search_provider.search(question, search_sources, query_variants[1:])
                )
                discovery_tasks: set[asyncio.Task[object]] = {
                    *feed_tasks,
                    search_task,
                }
                discovery_budget = min(14.0, self.timeout_seconds * 0.4)
                done, pending = await asyncio.wait(
                    discovery_tasks,
                    timeout=min(discovery_budget, max(0.1, deadline - loop.time() - 3.0)),
                )
                for task in pending:
                    task.cancel()
                if pending:
                    warnings.append(
                        "Some news discovery providers did not finish within their time budget."
                    )
                    await asyncio.gather(*pending, return_exceptions=True)
                for (source, _feed_url), task in zip(feeds, feed_tasks, strict=True):
                    if task.cancelled() or task not in done:
                        continue
                    try:
                        outcome = task.result()
                    except Exception:
                        warnings.append(f"RSS discovery failed for {source.name}.")
                        continue
                    if isinstance(outcome, BaseException):
                        warnings.append(f"RSS discovery failed for {source.name}.")
                    else:
                        discovered.extend(outcome)
                if search_task in done and not search_task.cancelled():
                    search_result = search_task.result()
                    if isinstance(search_result, BaseException):
                        warnings.append("SearxNG discovery provider failed.")
                    else:
                        searched, search_warnings = search_result
                        discovered.extend(searched)
                        warnings.extend(search_warnings)

                relevant = self._rank_discovery(discovered, question, existing_documents)
                warm_candidates = [
                    result
                    for result in relevant
                    if self._existing_article_is_fresh(result, existing_documents)
                ]
                reused_count = len(warm_candidates)
                fetchable = [result for result in relevant if result not in warm_candidates]
                remaining_seconds = deadline - loop.time()
                if fetchable and remaining_seconds > 0.25:
                    request_budget = self.request_timeout_seconds * 2
                    fetch_capacity = max(
                        1,
                        int(remaining_seconds / request_budget * self.max_concurrent),
                    )
                    direct_limit = max(
                        1,
                        self.max_articles - min(MAX_REFERENCE_URLS, self.max_articles - 1),
                    )
                    # Already-current saved articles do not consume the bounded
                    # download slots intended for new or stale candidates.
                    selected = fetchable[: min(direct_limit, fetch_capacity)]
                    download_tasks = [
                        asyncio.create_task(
                            self._download_candidate(
                                fetcher,
                                result,
                                existing_documents,
                                reference_sink=reference_sink,
                                store_artifact=False,
                            )
                        )
                        for result in selected
                    ]
                    done_downloads, pending_downloads = await asyncio.wait(
                        download_tasks,
                        timeout=max(0.0, deadline - loop.time()),
                    )
                    for task in pending_downloads:
                        task.cancel()
                    if pending_downloads:
                        warnings.append(
                            "Some article downloads exceeded the remaining collection time."
                        )
                        await asyncio.gather(*pending_downloads, return_exceptions=True)
                    for result, task in zip(selected, download_tasks, strict=True):
                        if task.cancelled() or task not in done_downloads:
                            continue
                        try:
                            outcome = task.result()
                        except Exception as error:
                            warnings.append(
                                f"Article retrieval failed for {result.source_id}: "
                                f"{type(error).__name__}."
                            )
                            continue
                        if isinstance(outcome, BaseException):
                            warnings.append(
                                f"Article retrieval failed for {result.source_id}: "
                                f"{type(outcome).__name__}."
                            )
                        elif outcome is not None:
                            documents.append(outcome)
                if documents:
                    referenced, reference_warnings = await self._backfill_references(
                        fetcher,
                        documents,
                        existing_documents,
                        reference_sink,
                        deadline,
                    )
                    documents.extend(referenced)
                    warnings.extend(reference_warnings)
                    documents = self._relink_documents(
                        documents,
                        existing_documents,
                        reference_sink,
                    )
                    self._store_artifacts(documents)
        except (httpx.HTTPError, NewsProviderError, UnapprovedNewsSourceError) as error:
            warnings.append(f"News collection stopped: {type(error).__name__}.")
        if not discovered and not warnings:
            warnings.append("No relevant RSS or search discoveries were available.")
        elif discovered and not documents and not warnings and not reused_count:
            warnings.append(
                "Discovery results were found, but no permitted full article text was available."
            )
        if any(document.published_at is None for document in documents):
            warnings.append(
                "Some articles have no verified publisher publication date; "
                "the date remains unknown."
            )
        return documents, list(dict.fromkeys(warnings))

    async def collect_urls(
        self,
        urls: Sequence[str],
        existing_documents: Sequence[NewsDocument] = (),
    ) -> tuple[list[NewsDocument], list[str]]:
        """Fetch operator-supplied URLs after resolving each against the source registry."""

        warnings: list[str] = []
        candidates: list[DiscoveryResult] = []
        for url in list(dict.fromkeys(item.strip() for item in urls if item.strip())):
            try:
                source = source_for_url(url)
                canonical = canonicalize_url(url, source=source)
            except (UnapprovedNewsSourceError, ValueError):
                warnings.append(
                    "An input URL was rejected because it is outside the approved source registry."
                )
                continue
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
                done, pending = await asyncio.wait(
                    tasks,
                    timeout=min(
                        self.timeout_seconds,
                        max(0.0, deadline - loop.time()),
                    ),
                )
                for task in pending:
                    task.cancel()
                if pending:
                    warnings.append("Some approved URLs exceeded the collection time budget.")
                    await asyncio.gather(*pending, return_exceptions=True)
                for candidate, task in zip(candidates, tasks, strict=True):
                    if task.cancelled() or task not in done:
                        continue
                    try:
                        document = task.result()
                    except Exception as error:
                        warnings.append(
                            f"Article retrieval failed for {candidate.source_id}: "
                            f"{type(error).__name__}."
                        )
                        continue
                    if document is not None:
                        documents.append(document)
                if documents:
                    referenced, reference_warnings = await self._backfill_references(
                        fetcher,
                        documents,
                        existing_documents,
                        reference_sink,
                        deadline,
                    )
                    documents.extend(referenced)
                    warnings.extend(reference_warnings)
                    documents = self._relink_documents(
                        documents,
                        existing_documents,
                        reference_sink,
                    )
                    self._store_artifacts(documents)
        except (httpx.HTTPError, NewsProviderError, UnapprovedNewsSourceError) as error:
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
        if record is not None and self._cache_record_is_fresh(record, RSS_CACHE_SECONDS):
            results = self._decode_discoveries(record.payload, source)
            _RSS_CACHE[feed_url] = (now, results)
            return results

        fetched = await fetcher.get(
            feed_url,
            source,
            max_bytes=MAX_RSS_BYTES,
            if_none_match=record.etag if record else None,
            if_modified_since=record.last_modified if record else None,
        )
        if fetched.status_code == 304:
            if record is None:
                raise NewsProviderError("publisher returned 304 without a saved RSS feed")
            results = self._decode_discoveries(record.payload, source)
            self.fetch_cache.put(
                "rss",
                feed_url,
                payload=record.payload,
                etag=fetched.headers.get("etag") or record.etag,
                last_modified=fetched.headers.get("last-modified") or record.last_modified,
                checked_at=self._now_utc(),
            )
        else:
            results = _parse_rss_feed(fetched.body, source)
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
            "version": 1,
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
        if payload.get("version") != 1 or not isinstance(items, list):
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

    @staticmethod
    def _rank_discovery(
        results: Sequence[DiscoveryResult],
        query: str,
        existing_documents: Sequence[NewsDocument],
    ) -> list[DiscoveryResult]:
        unique: dict[str, tuple[int, DiscoveryResult]] = {}
        for result in results:
            score = _relevance(result, query)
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
    ) -> NewsDocument | None:
        source = SOURCE_BY_ID.get(result.source_id)
        if source is None:
            raise UnapprovedNewsSourceError(f"unregistered source: {result.source_id}")
        canonical_url = canonicalize_url(result.url, source=source)
        if not is_article_url(canonical_url):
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
            return None
        fetched = await fetcher.get(
            canonical_url,
            source,
            max_bytes=MAX_ARTICLE_BYTES,
            if_none_match=record.etag if can_reuse_validator and record else None,
            if_modified_since=record.last_modified if can_reuse_validator and record else None,
        )
        if fetched.status_code == 304:
            if not can_reuse_validator or latest is None or record is None:
                raise NewsProviderError("publisher returned 304 without a saved article revision")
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
        full_text, extracted_title, article_published, article_updated = _extract_article(
            fetched.body,
            fetched.url,
            content_type=fetched.headers.get("content-type", ""),
            allow_pdf=source.source_type == "primary",
        )
        if len(full_text) < 120:
            # RSS and search excerpts identify articles; only full-text extraction
            # can become a source document used for factual claims.
            return None
        if expected_anchor and (
            not extracted_title or not _reference_title_matches(expected_anchor, extracted_title)
        ):
            # A link is followed only when its informative body anchor resolves
            # to the fetched article's own title, excluding unrelated links.
            return None
        # A source revision includes publisher metadata; metadata-only edits
        # must not silently reuse the old version or overwrite frozen snapshots.
        published_at = result.published_at or article_published
        updated_at = article_updated or result.updated_at
        source_hash = content_sha256(
            json.dumps(
                {
                    "ingestion_rules": ARTICLE_INGESTION_RULES_VERSION,
                    "text": full_text,
                    "title": extracted_title or result.title,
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
            return None
        retention = (
            "full" if source.source_type == "primary" and source.full_text_retention else "excerpt"
        )
        retained_text = full_text
        if retention == "excerpt":
            retained_text = full_text[:2000]
        retained_text = _clean_plain_text(retained_text)
        if not retained_text:
            return None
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
        tickers = self._tickers_in_query_text(retained_text)
        topics = self._topics_in_text(retained_text)
        country = self._country_from_text(
            f"{extracted_title or result.title} {retained_text}", tickers
        )
        if source.source_type == "primary":
            # The registered primary adapters are all verified Vietnamese issuers,
            # exchanges or regulators; publisher language alone is not a cue.
            country = "VN"
        event_id, related_ids = _event_lineage(
            canonical_url, retained_text, fetched.body, existing_documents, previous
        )
        document = NewsDocument.model_validate(
            {
                "id": document_id,
                "source_id": source.id,
                "source_name": source.name,
                "source_type": source.source_type,
                "origin_group": source.origin_group,
                "canonical_url": canonical_url,
                "title": extracted_title or result.title,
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
            "version": 1,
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

    def _existing_article_is_fresh(
        self,
        result: DiscoveryResult,
        existing_documents: Sequence[NewsDocument],
    ) -> bool:
        source = SOURCE_BY_ID.get(result.source_id)
        if source is None:
            return False
        try:
            canonical_url = canonicalize_url(result.url, source=source)
        except (UnapprovedNewsSourceError, ValueError):
            return False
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
            return False
        record = self.fetch_cache.get(
            "article", self._article_cache_key(source.id, canonical_url)
        )
        return bool(
            record is not None
            and record.payload == self._article_cache_payload()
            and record.content_hash
            == getattr(latest, "source_content_hash", latest.content_hash)
            and self._cache_record_is_fresh(record, ARTICLE_CACHE_SECONDS)
        )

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
            done, pending = await asyncio.wait(
                tasks,
                timeout=max(0.0, deadline - loop.time()),
            )
            for task in pending:
                task.cancel()
            if pending:
                warnings.append(
                    "Some approved original-article references exceeded the time budget."
                )
                await asyncio.gather(*pending, return_exceptions=True)
            frontier = []
            for (result, _anchor), task in zip(candidates, tasks, strict=True):
                if task.cancelled() or task not in done:
                    continue
                try:
                    document = task.result()
                except Exception as error:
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
        return [updated[document.id] for document in documents]

    def _store_artifacts(self, documents: Sequence[NewsDocument]) -> None:
        if self.artifacts is None:
            return
        for document in documents:
            self.artifacts.store(
                document,
                source_content_hash=document.source_content_hash,
            )

    @staticmethod
    def _tickers_in_query_text(text: str) -> list[str]:
        from app.contexts.news.application.planner import resolve_tickers

        return resolve_tickers(text)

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
