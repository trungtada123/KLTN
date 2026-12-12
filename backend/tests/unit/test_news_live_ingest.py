"""Publisher validation and concurrency at the live discovery boundary."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from app.contexts.news.infrastructure import providers
from app.contexts.news.infrastructure.providers import (
    DiscoveryResult,
    LiveNewsCollector,
    _BoundedSourceFetcher,
    _discovery_trace_item,
    _parse_rss_feed,
    _publisher_dates,
)
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID
from app.db.models import Base
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

PUBLISHER = SOURCE_BY_ID["vnexpress"]
URL = "https://vnexpress.net/tin-doanh-nghiep.html"
STAMP = datetime(2026, 10, 3, 10, 30, tzinfo=UTC)


def _dns(_):
    return ["93.184.216.34"]


def _article():
    text = "Vinamilk công bố kế hoạch tổ chức đại hội cổ đông trong tháng tới. " * 9
    return httpx.Response(
        200,
        text=(
            "<html><head><title>Vinamilk công bố kế hoạch</title>"
            '<meta property="article:published_time" content="2026-10-02T23:55:00+07:00">'
            '<meta property="article:modified_time" content="2026-10-03T17:30:00+07:00">'
            "</head><body><article><h1>Vinamilk công bố kế hoạch</h1>"
            f"<p>{text}</p></article></body></html>"
        ),
    )


@pytest.mark.parametrize(
    ("pubdate", "expected"),
    [
        ("Fri, 02 Oct 2026 17:00:00 GMT", datetime(2026, 10, 2, 17, tzinfo=UTC)),
        ("2026-10-03", datetime(2026, 10, 2, 17, tzinfo=UTC)),
        ("2026-10-03T00:30:00", datetime(2026, 10, 2, 17, 30, tzinfo=UTC)),
    ],
)
def test_rss_publication_never_becomes_an_edit(pubdate, expected):
    feed = (
        f'<rss version="2.0"><channel><item><title>Vinamilk</title><link>{URL}</link>'
        f"<pubDate>{pubdate}</pubDate></item></channel></rss>"
    )
    [result] = _parse_rss_feed(feed.encode(), PUBLISHER)
    assert result.published_at == expected
    assert result.updated_at is None


def test_article_json_ld_survives_malformed_metadata_and_ignores_event_date():
    html = (
        '<script type></script><meta property="article:published_time" content="invalid">'
        '<script type="application/ld+json">{"@graph":['
        '{"@type":"Event","datePublished":"2026-11-01"},'
        '{"@type":"NewsArticle","datePublished":"2026-10-03T17:30:00+07:00"}'
        "]}</script>"
    )
    assert _publisher_dates(html) == (STAMP, None)


def test_shortlist_does_not_log_search_titles_or_link_credentials():
    result = DiscoveryResult(PUBLISHER.id, URL + "?token=secret", "User's private text")
    item = _discovery_trace_item(result)
    assert set(item) == {"source_id", "url_sha256"}
    assert item["url_sha256"] == providers.content_sha256(result.url)


@pytest.mark.asyncio
async def test_index_title_and_rss_edit_cannot_override_source_metadata():
    def handle(request):
        return httpx.Response(404) if request.url.path == "/robots.txt" else _article()

    collector = LiveNewsCollector(transport=httpx.MockTransport(handle), dns_resolver=_dns)
    hit = DiscoveryResult(PUBLISHER.id, URL, "HPG đạt 99%", published_at=STAMP)
    async with _BoundedSourceFetcher(
        timeout_seconds=2,
        max_concurrent=2,
        transport=collector.transport,
        dns_resolver=_dns,
    ) as fetcher:
        document = await collector._download_candidate(fetcher, hit, [])
    assert document.published_at == datetime(2026, 10, 2, 16, 55, tzinfo=UTC)
    assert document.updated_at == STAMP
    assert "HPG" not in document.title + document.text
    assert "VNM" in document.tickers and "HPG" not in document.tickers


@pytest.mark.asyncio
async def test_invalid_urls_are_rejected_without_attempting_empty_batch():
    result = await LiveNewsCollector().collect_urls(["http://example.invalid/article"])
    assert result[0] == [] and result.stats["rejected_articles"] == 1
    assert result.stats.get("article_requests", 0) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["/chu-de/thi-truong", "/tin-moi.html?utm_source=feed"])
async def test_validate_and_use_final_publisher_redirect(target):
    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if str(request.url) == URL:
            return httpx.Response(302, headers={"Location": target})
        return _article()

    reader = LiveNewsCollector(transport=httpx.MockTransport(handle), dns_resolver=_dns)
    result = await reader.collect_urls([URL])
    if target.startswith("/chu-de/"):
        assert result[0] == [] and result.stats["rejected_articles"] == 1
    else:
        assert [doc.canonical_url for doc in result[0]] == ["https://vnexpress.net/tin-moi.html"]


@pytest.mark.asyncio
async def test_tracking_parameters_and_simultaneous_queries_share_one_http_read():
    hits = []

    async def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        hits.append(str(request.url))
        await asyncio.sleep(0.05)
        return _article()

    transport = httpx.MockTransport(handle)
    first = LiveNewsCollector(transport=transport, dns_resolver=_dns)
    second = LiveNewsCollector(transport=transport, dns_resolver=_dns)
    a, b = await asyncio.gather(
        first.collect_urls([URL + "?utm_medium=news", URL + "?fbclid=click"]),
        second.collect_urls([URL]),
    )
    assert hits == [URL]
    assert len(a[0]) == len(b[0]) == 1
    assert a[0][0].id == b[0][0].id
    assert sum(row.stats.get("reused_inflight", 0) for row in [a, b]) == 1
    assert all(row.stats["article_extracted"] == 1 for row in [a, b])
    assert not providers._ARTICLE_REQUESTS[asyncio.get_running_loop()]


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_owner", [True, False])
async def test_cancellation_does_not_leak_or_poison_shared_download(cancel_owner):
    entered, release = asyncio.Event(), asyncio.Event()

    async def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        entered.set()
        await release.wait()
        return _article()

    reader = LiveNewsCollector(transport=httpx.MockTransport(handle), dns_resolver=_dns)
    owner = asyncio.create_task(reader.collect_urls([URL]))
    await asyncio.wait_for(entered.wait(), timeout=3)
    follower = asyncio.create_task(reader.collect_urls([URL]))
    await asyncio.sleep(0.01)
    aborted, survivor = (owner, follower) if cancel_owner else (follower, owner)
    aborted.cancel()
    with pytest.raises(asyncio.CancelledError):
        await aborted
    release.set()
    result = await asyncio.wait_for(survivor, timeout=3)
    assert [doc.canonical_url for doc in result[0]] == [URL]
    assert not providers._ARTICLE_REQUESTS[asyncio.get_running_loop()]


@pytest.mark.asyncio
@pytest.mark.parametrize("recovered", [True, False])
async def test_article_read_timeout_is_retried_once(recovered):
    attempts = []

    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        attempts.append(request.url.path)
        if len(attempts) == 1 or not recovered:
            raise httpx.ReadTimeout("publisher timed out", request=request)
        return _article()

    reader = LiveNewsCollector(transport=httpx.MockTransport(handle), dns_resolver=_dns)
    result = await reader.collect_urls([URL])
    assert result.stats["article_requests"] == len(attempts) == 2
    assert result.stats["article_retries"] == 1
    assert bool(result[0]) == recovered
    assert result.stats.get("article_failures", 0) == int(not recovered)


@pytest.mark.asyncio
async def test_correction_creates_one_new_revision_and_old_snapshot_stays_readable(tmp_path):
    now = STAMP

    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        body = _article().text
        if now > STAMP:
            body = body.replace("trong tháng tới", "trong tháng sau, theo thông báo đính chính")
            body = body.replace("17:30:00", "17:35:00")
        return httpx.Response(200, text=body)

    reader = LiveNewsCollector(
        transport=httpx.MockTransport(handle),
        dns_resolver=_dns,
        now_factory=lambda: now,
        cache_root=tmp_path,
    )
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        repository = SqlAlchemyNewsRepository(session, artifact_root=tmp_path)
        first, _ = await reader.collect_urls([URL])
        repository.save_documents(first)
        snapshot = repository.freeze_snapshot(now)
        session.commit()
        now += timedelta(minutes=6)
        corrected, _ = await reader.collect_urls(
            [URL + "?utm_source=feed"],
            existing_documents=repository.load_documents(),
        )
        repository.save_documents(corrected)
        assert repository.last_save_stats["new_versions"] == 1
        assert repository.last_save_stats["new_urls"] == 0
        session.commit()
        before, after = repository.load_documents()
        assert after.supersedes == [before.id]
        assert before.canonical_url == after.canonical_url == URL
        assert before.first_seen_at == after.first_seen_at == STAMP
        assert before.published_at == after.published_at
        assert before.updated_at < after.updated_at
        assert "đính chính" in after.text
        [old] = repository.load_documents(snapshot)
        assert old.content_hash == before.content_hash != after.content_hash
        assert "đính chính" not in old.text
    engine.dispose()
