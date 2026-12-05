from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.application.service import NewsService
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure import providers as news_providers
from app.contexts.news.infrastructure.artifacts import NewsArtifactStore
from app.contexts.news.infrastructure.models import (
    NewsEventVersionRecord,
    SnapshotNewsDocumentRecord,
)
from app.contexts.news.infrastructure.operations_observations import (
    NewsObservationBatch,
    news_observation,
    read_news_observations,
)
from app.contexts.news.infrastructure.providers import (
    _RSS_CACHE,
    DiscoveryResult,
    LiveNewsCollector,
    NewsProviderError,
    SearxNGSearchProvider,
    _BoundedSourceFetcher,
    _relevance,
)
from app.contexts.news.infrastructure.repository import (
    NewsSnapshotNotFound,
    SqlAlchemyNewsRepository,
)
from app.contexts.news.infrastructure.sources import (
    NEWS_SOURCES,
    SOURCE_BY_ID,
    UnapprovedNewsSourceError,
)
from app.db.models import Base
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

AS_OF = datetime(2026, 9, 9, 8, tzinfo=UTC)


def _public_dns(_host: str) -> list[str]:
    return ["93.184.216.34"]


def _rss(*, include_date: bool = False, title: str = "FPT plans business update") -> bytes:
    date_element = "<pubDate>Tue, 08 Sep 2026 08:00:00 +0000</pubDate>" if include_date else ""
    return (
        "<?xml version='1.0' encoding='utf-8'?>"
        "<rss version='2.0'><channel><title>Publisher feed</title><item>"
        f"<title>{title}</title>"
        "<link>https://vnexpress.net/fpt-business-update.html</link>"
        "<description>FPT said it will update its business plan.</description>"
        f"{date_element}</item></channel></rss>"
    ).encode()


def _article(*, long: bool = True) -> bytes:
    words = "FPT announced a board meeting and operating plan. " * (60 if long else 1)
    return (
        "<!doctype html><html><head><title>FPT announces an operating plan</title>"
        "</head><body><article><h1>FPT announces an operating plan</h1>"
        f"<p>{words}</p></article></body></html>"
    ).encode()


def _transport_handler(
    *,
    feed: bytes | None = None,
    article: bytes | None = None,
    robots: str = "",
    article_content_type: str = "text/html; charset=utf-8",
) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            if not robots:
                return httpx.Response(404, request=request)
            return httpx.Response(200, text=robots, request=request)
        if request.url.path.endswith(".rss"):
            return httpx.Response(
                200,
                content=feed or _rss(),
                headers={"content-type": "application/rss+xml"},
                request=request,
            )
        if request.url.path == "/fpt-business-update.html":
            return httpx.Response(
                200,
                content=article or _article(),
                headers={"content-type": article_content_type},
                request=request,
            )
        return httpx.Response(404, request=request)

    return httpx.MockTransport(handle)


def _document(
    *,
    published_at: datetime | None = None,
    text: str = "FPT announced an operating plan after the board meeting.",
    event_status: str = "unknown",
    event_status_quote: str | None = None,
    annotation_known_at: datetime | None = None,
) -> NewsDocument:
    return NewsDocument.model_validate(
        {
            "id": "news-fixture-fpt",
            "source_id": "cafef",
            "source_name": "CafeF",
            "source_type": "media",
            "origin_group": "cafef",
            "canonical_url": "https://cafef.vn/fpt-test.chn",
            "title": "FPT operating plan",
            "text": text,
            "source_content_hash": hashlib.sha256(text.encode()).hexdigest(),
            "published_at": published_at,
            "first_seen_at": AS_OF,
            "ingested_at": AS_OF,
            "available_at": AS_OF,
            "tickers": ["FPT"],
            "topics": ["corporate_action"],
            "event_status": event_status,
            "event_status_quote": event_status_quote,
            "annotation_known_at": annotation_known_at,
            "retention": "excerpt",
        }
    )


def _session() -> tuple[Session, object]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return Session(engine, expire_on_commit=False), engine


def test_publisher_groups_keep_fpt_and_vnexpress_from_same_origin_group() -> None:
    assert SOURCE_BY_ID["vnexpress"].origin_group == SOURCE_BY_ID["fpt"].origin_group
    assert SOURCE_BY_ID["cafef"].origin_group != SOURCE_BY_ID["vietstock"].origin_group
    assert {source.id for source in NEWS_SOURCES} >= {
        "vnexpress",
        "cafef",
        "vietstock",
        "fpt",
        "hnx",
        "ssc",
        "sbv",
    }


def test_broad_securities_queries_remain_relevant_and_global_articles_are_not_labeled_vietnam() -> (
    None
):
    discovery = DiscoveryResult(
        source_id="cafef",
        url="https://cafef.vn/chung-khoan-hom-nay.chn",
        title="Thị trường chứng khoán Việt Nam khởi sắc",
    )
    unrelated = DiscoveryResult(
        source_id="cafef",
        url="https://cafef.vn/du-lich.chn",
        title="Du lịch hè bùng nổ",
    )
    assert _relevance(discovery, "Tin tức chứng khoán hôm nay") > 0
    assert _relevance(unrelated, "Tin tức chứng khoán hôm nay") == 0
    assert LiveNewsCollector._country_from_text("Fed rate outlook lifts Wall Street", []) == "INT"
    assert (
        LiveNewsCollector._country_from_text("Fed rates, FPT earnings and Vietnam", ["FPT"]) == "VN"
    )


@pytest.mark.asyncio
async def test_fetcher_rejects_private_dns_before_request() -> None:
    source = SOURCE_BY_ID["vnexpress"]
    transport = _transport_handler()
    async with _BoundedSourceFetcher(
        timeout_seconds=1,
        max_concurrent=1,
        transport=transport,
        dns_resolver=lambda _host: ["127.0.0.1"],
    ) as fetcher:
        with pytest.raises(NewsProviderError, match="non-public address"):
            await fetcher.get(
                "https://vnexpress.net/fpt-business-update.html",
                source,
                max_bytes=4096,
            )


@pytest.mark.asyncio
async def test_fetcher_obeys_robots_and_does_not_follow_unapproved_redirects() -> None:
    source = SOURCE_BY_ID["vnexpress"]
    transport = _transport_handler(robots="User-agent: *\nDisallow: /fpt-business-update.html\n")
    async with _BoundedSourceFetcher(
        timeout_seconds=1,
        max_concurrent=1,
        transport=transport,
        dns_resolver=_public_dns,
    ) as fetcher:
        with pytest.raises(NewsProviderError, match="robots.txt disallows"):
            await fetcher.get(
                "https://vnexpress.net/fpt-business-update.html",
                source,
                max_bytes=4096,
            )

    def redirect(_request: httpx.Request) -> httpx.Response:
        if _request.url.path == "/robots.txt":
            return httpx.Response(404, request=_request)
        return httpx.Response(
            302,
            headers={"location": "http://127.0.0.1/private"},
            request=_request,
        )

    async with _BoundedSourceFetcher(
        timeout_seconds=1,
        max_concurrent=1,
        transport=httpx.MockTransport(redirect),
        dns_resolver=_public_dns,
    ) as fetcher:
        with pytest.raises(UnapprovedNewsSourceError):
            await fetcher.get(
                "https://vnexpress.net/fpt-business-update.html",
                source,
                max_bytes=4096,
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("publisher_recovers", [True, False])
async def test_article_retries_one_transient_protocol_error(publisher_recovers):
    url = "https://vnexpress.net/fpt-business-update.html"
    requests = 0

    def response(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        if request.url.path == "/robots.txt":
            return httpx.Response(404, request=request)
        requests += 1
        if requests == 1 or not publisher_recovers:
            raise httpx.RemoteProtocolError("server disconnected", request=request)
        return httpx.Response(200, content=_article(), request=request)

    collector = LiveNewsCollector(
        searxng_url="", transport=httpx.MockTransport(response), dns_resolver=_public_dns,
        now_factory=lambda: AS_OF,
    )
    result = await collector.collect_urls([url])
    documents, warnings = result
    assert requests == result.stats["article_requests"] == 2
    if publisher_recovers:
        assert [doc.canonical_url for doc in documents] == [url]
    else:
        assert not documents and result.stats["article_failures"] == 1
        assert any("RemoteProtocolError" in warning for warning in warnings)


@pytest.mark.asyncio
async def test_rss_snippet_never_becomes_a_fact_when_article_text_is_unavailable() -> None:
    calls: list[str] = []

    # Use a local handler so the test never opens an external connection.
    async def response(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404, request=request)
        if request.url.path.endswith(".rss"):
            return httpx.Response(200, content=_rss(), request=request)
        if request.url.path == "/fpt-business-update.html":
            return httpx.Response(200, content=_article(long=False), request=request)
        return httpx.Response(404, request=request)

    _RSS_CACHE.clear()
    collector = LiveNewsCollector(
        searxng_url="",
        max_articles=4,
        timeout_seconds=8,
        request_timeout_seconds=1,
        max_concurrent=3,
        transport=httpx.MockTransport(response),
        dns_resolver=_public_dns,
        now_factory=lambda: AS_OF,
    )
    documents, warnings = await collector.collect("FPT")
    assert documents == []
    assert "full article text" in " ".join(warnings)
    assert "/fpt-business-update.html" in calls


@pytest.mark.asyncio
async def test_live_collector_keeps_unknown_publication_time_unknown_and_caps_media_text() -> None:
    _RSS_CACHE.clear()
    collector = LiveNewsCollector(
        searxng_url="",
        max_articles=4,
        timeout_seconds=12,
        request_timeout_seconds=1,
        max_concurrent=4,
        transport=_transport_handler(article=_article()),
        dns_resolver=_public_dns,
        now_factory=lambda: AS_OF,
    )
    documents, _warnings = await collector.collect("FPT")
    assert len(documents) == 1
    document = documents[0]
    assert document.published_at is None
    assert document.updated_at is None
    assert document.available_at == document.ingested_at == AS_OF
    assert document.retention == "excerpt"
    assert len(document.text) <= 2000
    assert document.content_hash == hashlib.sha256(document.text.encode()).hexdigest()
    assert document.source_content_hash != document.content_hash


@pytest.mark.asyncio
async def test_rolling_digest_discovers_issuer_site_and_verifies_article_publication() -> None:
    now = datetime(2026, 11, 19, 4, tzinfo=UTC)
    current = "fpt-results-current"
    revised = "fpt-results-edited"
    sitemap = "<urlset>" + "".join(
        f"<url><loc>https://fpt.com/vi/tin-tuc/{slug}</loc><lastmod>2026-11-18</lastmod></url>"
        for slug in (current, revised)
    ) + "</urlset>"
    calls = []

    async def respond(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.host, request.url.path))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text=sitemap, headers={"content-type": "application/xml"})
        for slug, day in ((current, "18"), (revised, "10")):
            if request.url.path == f"/vi/tin-tuc/{slug}":
                content = _article().replace(
                    b"</head>",
                    f'<meta property="article:published_time" content="2026-11-{day}T08:15:00+07:00">'
                    '<meta property="article:modified_time" content="2026-11-18T08:15:00+07:00"></head>'.encode(),
                )
                return httpx.Response(200, content=content, headers={"content-type": "text/html"})
        return httpx.Response(503)

    collector = LiveNewsCollector(
        searxng_url="", transport=httpx.MockTransport(respond),
        dns_resolver=_public_dns, now_factory=lambda: now,
    )
    query = plan_news_query(
        "FPT có tin gì trong 48 giờ qua? Tìm trên web.", context_as_of=now, mode="live",
    ).model_copy(update={"keywords": ["fpt"], "request_operation": "latest"})

    documents, warnings = await collector.collect(query)
    result = NewsService().answer(query, documents, warnings=warnings)
    urls = {evidence["source_url"] for claim in result["claims"] for evidence in claim["evidence"]}

    assert ("fpt.com", "/sitemap.xml") in calls
    assert ("fpt.com", f"/vi/tin-tuc/{revised}") in calls
    assert urls == {f"https://fpt.com/vi/tin-tuc/{current}"}


@pytest.mark.asyncio
async def test_collect_urls_backfills_only_exact_article_body_references() -> None:
    anchor = "FPT cong bo ke hoach dau tu dai han"
    original_url = "https://cafef.vn/original.chn"
    repeated = "FPT investment plan details and corporate strategy. " * 12
    followup = (
        "<html><head><title>FPT dieu chinh ke hoach dau tu</title></head><body>"
        f'<nav><a href="https://cafef.vn/unrelated.chn">'
        "FPT ke hoach dau tu dai han tai Vietnam</a></nav>"
        "<article><h1>FPT dieu chinh ke hoach dau tu dai han</h1>"
        "<p>FPT thay doi ke hoach kinh doanh. Thong tin tham khao: "
        f'<a href="{original_url}">{anchor}</a>. More details about the update. '
        f"{repeated}</p></article></body></html>"
    ).encode()
    original = (
        "<html><head><title>FPT cong bo ke hoach dau tu dai han</title></head><body>"
        f"<article><h1>{anchor}</h1><p>{repeated}</p></article></body></html>"
    ).encode()
    requests: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404, request=request)
        body = {
            "/followup.chn": followup,
            "/original.chn": original,
            "/unrelated.chn": original,
        }.get(request.url.path)
        if body is None:
            return httpx.Response(404, request=request)
        return httpx.Response(
            200,
            content=body,
            headers={"content-type": "text/html; charset=utf-8"},
            request=request,
        )

    collector = LiveNewsCollector(
        searxng_url="",
        max_articles=4,
        timeout_seconds=8,
        request_timeout_seconds=1,
        max_concurrent=3,
        transport=httpx.MockTransport(handle),
        dns_resolver=_public_dns,
        now_factory=lambda: AS_OF,
    )
    documents, _warnings = await collector.collect_urls(
        ["https://cafef.vn/followup.chn"]
    )
    by_url = {document.canonical_url: document for document in documents}
    followup_document = by_url["https://cafef.vn/followup.chn"]
    original_document = by_url[original_url]
    assert len(documents) == 2
    assert original_document.event_id == followup_document.event_id
    assert original_document.id in followup_document.related_document_ids
    assert followup_document.id in original_document.related_document_ids
    assert followup_document.published_at is None
    assert original_document.published_at is None
    assert "/original.chn" in requests
    assert "/unrelated.chn" not in requests


@pytest.mark.asyncio
async def test_searx_dates_are_discovery_only_and_failures_are_reported() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://vietstock.vn/fpt-update.htm",
                        "title": "FPT update",
                        "content": "FPT announcement",
                        "publishedDate": "2026-09-01T00:00:00Z",
                    }
                ]
            },
            request=request,
        )

    provider = SearxNGSearchProvider(
        "http://searxng:8080",
        transport=httpx.MockTransport(handle),
    )
    results, warnings = await provider.search("FPT", [SOURCE_BY_ID["vietstock"]])
    assert not warnings
    assert results and results[0].published_at is None

    failed = SearxNGSearchProvider(
        "http://searxng:8080",
        transport=httpx.MockTransport(lambda request: httpx.Response(503, request=request)),
    )
    results, warnings = await failed.search("FPT", [SOURCE_BY_ID["vietstock"]])
    assert results == []
    assert warnings and "failed" in warnings[0]


@pytest.mark.asyncio
async def test_searx_records_partial_and_timeout_without_exposing_search_input(tmp_path):
    sources = [SOURCE_BY_ID["vietstock"]]
    secret = "PRIVATE-SEARCH-TEXT"
    response = {
        "results": [{"url": "https://vietstock.vn/fpt-update.htm", "title": secret}],
        "unresponsive_engines": [["engine", secret]],
    }
    provider = SearxNGSearchProvider(
        "http://searxng:8080", transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=response, request=request)
        ),
    )
    async with NewsObservationBatch(tmp_path, "live_rss"):
        results, warnings = await provider.search(secret, sources)
    assert len(results) == 1 and "incomplete" in warnings[0]
    original = read_news_observations(tmp_path)["web", "searxng"]
    assert original["status"] == "partial"
    assert original["last_success_at"] == original["observed_at"]

    def timed_out(request):
        raise httpx.ReadTimeout(secret, request=request)

    provider.transport = httpx.MockTransport(timed_out)
    async with NewsObservationBatch(tmp_path, "live_rss"):
        results, warnings = await provider.search(secret, sources)
    assert results == [] and "failed" in warnings[0]
    observed = read_news_observations(tmp_path)["web", "searxng"]
    assert observed["status"] == "timeout"
    assert observed["error_code"] == "provider_timeout"
    assert observed["last_success_at"] == original["last_success_at"]
    expired = news_observation(observed, now=datetime.now(UTC) + timedelta(hours=2))
    assert expired["status"] == "unknown" and expired["last_status"] == "timeout"
    assert secret.encode() not in (tmp_path / "news-source-observations.sqlite3").read_bytes()


def test_media_artifact_is_write_once_and_contains_only_the_retained_excerpt(
    tmp_path: Path,
) -> None:
    document = _document(text=("FPT results. " * 100))
    store = NewsArtifactStore(tmp_path)
    path = Path(store.store(document, source_content_hash="a" * 64))
    original = path.read_text(encoding="utf-8")
    assert len(document.text) <= 2000
    assert '"source_content_hash":"aaaaaaaa' in original
    assert store.store(document, source_content_hash="a" * 64) == path.as_posix()
    with pytest.raises(ValueError, match="different content"):
        store.store(document, source_content_hash="b" * 64)


def test_news_snapshot_pins_unknown_source_date_and_detects_manifest_tampering() -> None:
    session, engine = _session()
    try:
        repository = SqlAlchemyNewsRepository(session)
        document = _document(published_at=None)
        repository.save_documents([document])
        session.commit()
        snapshot_id = repository.freeze_snapshot(AS_OF, [document.id])
        session.commit()
        loaded = repository.load_documents(snapshot_id)
        assert loaded[0].published_at is None
        assert loaded[0].available_at == AS_OF

        membership = session.get(SnapshotNewsDocumentRecord, (snapshot_id, document.id))
        assert membership is not None
        membership.content_hash = "0" * 64
        session.commit()
        with pytest.raises(ValueError, match="manifest hash"):
            repository.load_documents(snapshot_id)
    finally:
        session.close()
        engine.dispose()


def test_current_read_corrects_legacy_currency_tag_without_changing_snapshot() -> None:
    session, engine = _session()
    try:
        repository = SqlAlchemyNewsRepository(session)
        article = _document(text="Ngân hàng Nhà nước điều hành lãi suất VND.").model_copy(
            update={"title": "Điều hành lãi suất", "tickers": ["VND"]},
        )
        repository.save_documents([article])
        snapshot_id = repository.freeze_snapshot(AS_OF, [article.id])
        session.commit()

        current, = repository.load_documents()
        frozen, = repository.load_documents(snapshot_id)
        assert not current.tickers
        assert current.id == frozen.id and current.content_hash == frozen.content_hash
        assert list(frozen.tickers) == ["VND"]
    finally:
        session.close()
        engine.dispose()


def test_news_snapshots_pin_point_in_time_event_versions_and_replay_exactly() -> None:
    session, engine = _session()
    try:
        repository = SqlAlchemyNewsRepository(session)
        text = "FPT announced an operating plan. It was cancelled following review."
        first_known_at = AS_OF.replace(hour=9)
        second_known_at = AS_OF.replace(hour=12)
        historical_boundary = AS_OF.replace(hour=10)
        current_boundary = AS_OF.replace(hour=13)
        original = _document(
            text=text,
            event_status="announced",
            event_status_quote="FPT announced an operating plan.",
            annotation_known_at=first_known_at,
        )
        repository.save_documents([original])
        session.commit()

        historical_snapshot = repository.freeze_snapshot(historical_boundary, [original.id])
        session.commit()
        historical = repository.load_documents(historical_snapshot)[0]
        assert historical.event_status == "announced"
        assert historical.annotation_known_at == first_known_at

        revised = original.model_copy(
            update={
                "event_status": "cancelled",
                "event_status_quote": "It was cancelled following review.",
                "annotation_known_at": second_known_at,
            }
        )
        repository.save_documents([revised])
        session.commit()

        # A later version cannot change an earlier manifest or its replay.
        assert repository.freeze_snapshot(historical_boundary, [original.id]) == historical_snapshot
        current_snapshot = repository.freeze_snapshot(current_boundary, [original.id])
        session.commit()
        current = repository.load_documents(current_snapshot)[0]
        replay = repository.load_documents(historical_snapshot)[0]

        assert current.event_status == "cancelled"
        assert current.annotation_known_at == second_known_at
        assert replay.event_status == historical.event_status == "announced"
        assert replay.annotation_known_at == historical.annotation_known_at == first_known_at
        membership = session.get(SnapshotNewsDocumentRecord, (current_snapshot, original.id))
        assert membership is not None
        assert membership.event_known_at.replace(tzinfo=UTC) == second_known_at
        versions = session.scalars(
            select(NewsEventVersionRecord).where(
                NewsEventVersionRecord.document_id == original.id
            )
        ).all()
        assert len(versions) == 2
        current_version = next(
            version for version in versions if version.id == membership.event_version_id
        )
        current_version.known_at = current_boundary.replace(hour=14)
        session.commit()
        with pytest.raises(ValueError, match="known after as_of"):
            repository.load_documents(current_snapshot)
    finally:
        session.close()
        engine.dispose()


def test_unknown_snapshot_raises_dedicated_error() -> None:
    session, engine = _session()
    try:
        repository = SqlAlchemyNewsRepository(session)
        with pytest.raises(NewsSnapshotNotFound):
            repository.load_documents("news-does-not-exist")
    finally:
        session.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_parsed_rss_cache_survives_collector_restart_and_revalidates(monkeypatch, tmp_path):
    source = SOURCE_BY_ID["vnexpress"]
    feed_url = source.feed_urls[0]
    requests: list[httpx.Request] = []
    parse_calls = 0
    original_parse = news_providers._parse_rss_feed

    def parse_once(body, parsed_source):
        nonlocal parse_calls
        parse_calls += 1
        return original_parse(body, parsed_source)

    monkeypatch.setattr(news_providers, "_parse_rss_feed", parse_once)

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404, request=request)
        if request.url == httpx.URL(feed_url):
            if request.headers.get("if-none-match") == '"rss-v1"':
                return httpx.Response(304, headers={"etag": '"rss-v1"'}, request=request)
            return httpx.Response(
                200,
                content=_rss(),
                headers={"content-type": "application/rss+xml", "etag": '"rss-v1"'},
                request=request,
            )
        return httpx.Response(404, request=request)

    _RSS_CACHE.clear()
    transport = httpx.MockTransport(handle)
    first = LiveNewsCollector(
        transport=transport,
        dns_resolver=_public_dns,
        cache_root=tmp_path,
        now_factory=lambda: AS_OF,
    )
    async with _BoundedSourceFetcher(
        timeout_seconds=1, max_concurrent=1, transport=transport, dns_resolver=_public_dns
    ) as fetcher:
        first_results = await first._feed_candidates(fetcher, source, feed_url)

    _RSS_CACHE.clear()
    second = LiveNewsCollector(
        transport=transport,
        dns_resolver=_public_dns,
        cache_root=tmp_path,
        now_factory=lambda: AS_OF + timedelta(minutes=6),
    )
    async with _BoundedSourceFetcher(
        timeout_seconds=1, max_concurrent=1, transport=transport, dns_resolver=_public_dns
    ) as fetcher:
        async with NewsObservationBatch(tmp_path, "live_rss"):
            second_results = await second._feed_candidates(fetcher, source, feed_url)
    observation = read_news_observations(tmp_path)["live_rss", source.id]
    assert observation["status"] == "ok" and observation["checked_count"] == 1

    assert first_results == second_results
    assert parse_calls == 1  # HTTP 304 reused parsed records; XML was not parsed again.
    assert any(request.headers.get("if-none-match") == '"rss-v1"' for request in requests)

    requests.clear()
    _RSS_CACHE.clear()
    third = LiveNewsCollector(
        transport=transport,
        dns_resolver=_public_dns,
        cache_root=tmp_path,
        now_factory=lambda: AS_OF + timedelta(minutes=7),
    )
    async with _BoundedSourceFetcher(
        timeout_seconds=1, max_concurrent=1, transport=transport, dns_resolver=_public_dns
    ) as fetcher:
        async with NewsObservationBatch(tmp_path, "live_rss"):
            third_results = await third._feed_candidates(fetcher, source, feed_url)
    assert third_results == first_results
    assert requests == []  # Fresh parsed feed metadata is reused after a new collector starts.
    assert read_news_observations(tmp_path)["live_rss", source.id] == observation


@pytest.mark.asyncio
async def test_article_cache_reuses_known_revision_and_preserves_changed_versions(tmp_path):
    source = SOURCE_BY_ID["vnexpress"]
    url = "https://vnexpress.net/fpt-business-update.html"
    candidate = DiscoveryResult(
        source_id=source.id,
        url=url,
        title="FPT plans business update",
    )
    requests: list[httpx.Request] = []
    changed = False
    changed_body = _article().replace(b"operating plan", b"revised operating plan")

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal changed
        requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404, request=request)
        if request.url.path == "/fpt-business-update.html":
            if request.headers.get("if-none-match") == '"article-v1"' and not changed:
                return httpx.Response(304, headers={"etag": '"article-v1"'}, request=request)
            if changed:
                return httpx.Response(
                    200,
                    content=changed_body,
                    headers={"content-type": "text/html", "etag": '"article-v2"'},
                    request=request,
                )
            return httpx.Response(
                200,
                content=_article(),
                headers={"content-type": "text/html", "etag": '"article-v1"'},
                request=request,
            )
        return httpx.Response(404, request=request)

    transport = httpx.MockTransport(handle)

    def collector_at(now: datetime) -> LiveNewsCollector:
        return LiveNewsCollector(
            transport=transport,
            dns_resolver=_public_dns,
            cache_root=tmp_path,
            now_factory=lambda: now,
        )

    async def download(collector: LiveNewsCollector, existing=()):
        async with _BoundedSourceFetcher(
            timeout_seconds=1,
            max_concurrent=1,
            transport=transport,
            dns_resolver=_public_dns,
        ) as fetcher:
            return await collector._download_candidate(fetcher, candidate, existing)

    original = await download(collector_at(AS_OF))
    assert original is not None
    assert original.first_seen_at == AS_OF

    requests.clear()
    revalidated = await download(collector_at(AS_OF + timedelta(minutes=6)), [original])
    assert revalidated is None
    assert any(
        request.url.path == "/fpt-business-update.html"
        and request.headers.get("if-none-match") == '"article-v1"'
        for request in requests
    )

    requests.clear()
    reused = await download(collector_at(AS_OF + timedelta(minutes=7)), [original])
    assert reused is None
    assert requests == []  # Fresh saved revision is reused without another HTTP request.

    requests.clear()
    changed = True
    revised = await download(collector_at(AS_OF + timedelta(minutes=12)), [original])
    assert revised is not None
    assert revised.id != original.id
    assert revised.source_content_hash != original.source_content_hash
    assert revised.first_seen_at == original.first_seen_at
    assert revised.ingested_at == AS_OF + timedelta(minutes=12)
    assert original.id in revised.supersedes
    assert any(request.url.path == "/fpt-business-update.html" for request in requests)
    cache_bytes = (tmp_path / "news-fetch-cache.sqlite3").read_bytes()
    assert b"FPT announced a board meeting" not in cache_bytes
