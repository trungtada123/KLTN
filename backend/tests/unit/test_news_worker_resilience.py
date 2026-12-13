import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from app.contexts.news.infrastructure import providers
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID
from app.db.models import Base
from app.workers import news_archive
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.mark.asyncio
async def test_pause_preserves_retry_budget_and_other_publisher_progress(tmp_path, monkeypatch):
    vn = "https://vnexpress.net/kinh-doanh-123456.html"
    cf = "https://cafef.vn/tin-18826121313493049.chn"
    now = datetime.now(UTC)
    path = tmp_path / "archive-state.json"
    news_archive._checkpoint(path, {
        "version": news_archive.CHECKPOINT_VERSION,
        "indexed_at": now.isoformat(), "window_start": (now - timedelta(days=30)).isoformat(),
        "pending": [vn, cf], "retry": [vn], "saved": 0, "already_saved": 0,
        "failed": 0, "rejected": 0, "discovered": {}, "index_errors": {},
    })
    calls = []

    async def download(collector, fetcher, url):
        calls.append(url)
        if url == vn and calls.count(vn) == 1:
            fetcher._pause_publisher("vnexpress", "600")
            return providers.PublisherCooldown("wait")
        return None

    monkeypatch.setattr(news_archive, "_download", download)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    kwargs = dict(directory=tmp_path, artifact_root=tmp_path, factory=sessionmaker(engine),
                  max_articles=1)
    first = await news_archive.refresh_archive(**kwargs)
    assert first["deferred"] == 1 and first["failed"] == 0
    assert first["next_pass_seconds"] == news_archive.CONTINUE_SECONDS
    second = await news_archive.refresh_archive(**kwargs)
    assert calls == [vn, cf] and second["next_pass_seconds"] > 590
    state = news_archive._load_checkpoint(path)
    assert state["pending"] == state["retry"] == [vn]
    state["paused_until"]["vnexpress"] = (now - timedelta(seconds=1)).isoformat()
    news_archive._checkpoint(path, state)
    last = await news_archive.refresh_archive(**kwargs)
    assert calls == [vn, cf, vn]
    assert last["status"] == "ok" and not last["failed"] and not last["pending"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 410])
async def test_missing_article_is_skipped_temporarily_without_using_next_budget(tmp_path, status):
    source = SOURCE_BY_ID["cafef"]
    url = "https://cafef.vn/tin-18826121313493049.chn"
    requests = []
    now = datetime.now(UTC)

    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        requests.append(request.url.path)
        return httpx.Response(status)

    collector = providers.LiveNewsCollector(
        scheduled_rss=True, cache_root=tmp_path, now_factory=lambda: now,
    )
    async with providers._BoundedSourceFetcher(
        timeout_seconds=2, max_concurrent=1, transport=httpx.MockTransport(handle),
        dns_resolver=lambda _: ["93.184.216.34"], fetch_cache=collector.fetch_cache,
    ) as fetcher:
        async def collect():
            warnings = []
            await collector._collect_discoveries(
                fetcher, [providers.DiscoveryResult(source.id, url, "")], "",
                providers.SearchFocus(), [], {}, set(), warnings,
                deadline=asyncio.get_running_loop().time() + 30, limit=1, scoped_query=None,
            )
            assert not warnings

        await collect()
        now += timedelta(minutes=30)
        await collect()
        assert len(requests) == 1
        now += timedelta(hours=6)
        await collect()
        assert len(requests) == 2


@pytest.mark.asyncio
async def test_transient_feed_failure_retries_once_but_rate_limit_does_not(tmp_path):
    source = SOURCE_BY_ID["vnexpress"]
    attempts = []

    async def get(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ReadTimeout("timeout")
        raise providers.PublisherCooldown("wait")

    collector = providers.LiveNewsCollector(scheduled_rss=True, cache_root=tmp_path)
    with pytest.raises(providers.PublisherCooldown):
        await collector._feed_candidates(SimpleNamespace(get=get), source, "test-feed")
    assert len(attempts) == 2


@pytest.mark.asyncio
async def test_32_rate_limited_urls_survive_restart_without_repeat_http(tmp_path, monkeypatch):
    from functools import partial

    urls = [f"https://vnexpress.net/kinh-doanh-{i}.html" for i in range(123456, 123488)]
    now = datetime.now(UTC)
    path = tmp_path / "archive-state.json"
    news_archive._checkpoint(path, {
        "version": news_archive.CHECKPOINT_VERSION, "indexed_at": now.isoformat(),
        "window_start": (now - timedelta(days=30)).isoformat(),
        "pending": urls, "retry": [], "saved": 0, "already_saved": 0,
        "failed": 0, "rejected": 0, "discovered": {}, "index_errors": {},
    })
    requests = []

    def limited(request):
        requests.append(request.url.path)
        return httpx.Response(429, headers={"Retry-After": "600"})

    monkeypatch.setattr(news_archive, "_BoundedSourceFetcher", partial(
        providers._BoundedSourceFetcher, transport=httpx.MockTransport(limited),
        dns_resolver=lambda _: ["93.184.216.34"],
    ))
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    kwargs = dict(directory=tmp_path, artifact_root=tmp_path, factory=sessionmaker(engine),
                  max_articles=16)
    for _ in range(2):
        result = await news_archive.refresh_archive(**kwargs)
        assert result["deferred"] == result["pending"] == 32
        assert result["failed"] == 0 and result["next_pass_seconds"] > 580
        state = news_archive._load_checkpoint(path)
        assert state["pending"] == urls and state["retry"] == []
    assert requests == ["/robots.txt"]


@pytest.mark.asyncio
async def test_archive_index_transient_recovery():
    from app.contexts.news.infrastructure.rolling_archive import _read_index

    calls = []

    async def get(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ReadTimeout("temporarily unavailable")
        return "ok"

    result = await _read_index(SimpleNamespace(get=get), "feed-index", SOURCE_BY_ID["cafef"])
    assert len(calls) == 2 and result == "ok"


@pytest.mark.asyncio
async def test_index_resumes_on_failed_page_and_keeps_first_publisher(tmp_path, monkeypatch):
    pages = []

    async def cafef(*args, **kwargs):
        pages.append("cafef")

    async def vnexpress(*args, next_page, save_page, **kwargs):
        pages.append(next_page)
        if next_page == 1:
            save_page({})
            return "ReadTimeout"
        return None

    monkeypatch.setattr(news_archive, "discover_vnexpress", vnexpress)
    monkeypatch.setattr(news_archive, "discover_cafef", cafef)
    kwargs = dict(directory=tmp_path, artifact_root=tmp_path, factory=None, max_articles=16)
    first = await news_archive.refresh_archive(**kwargs)
    assert first["resume_page"] == 2 and first["next_pass_seconds"] == 30
    assert first["index_errors"] == {"vnexpress": "ReadTimeout"}
    last = await news_archive.refresh_archive(**kwargs)
    assert last["status"] == "ok" and not last["index_errors"]
    assert pages == ["cafef", 1, 2]
