"""Canonical article identity must not manufacture publisher redirect loops."""
import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from app.contexts.news.infrastructure.providers import (
    NewsProviderError,
    PublisherCooldown,
    _BoundedSourceFetcher,
    _PersistentNewsFetchCache,
)
from app.contexts.news.infrastructure.sources import (
    SOURCE_BY_ID,
    UnapprovedNewsSourceError,
    canonicalize_url,
)


def public_dns(_host):
    return ["93.184.216.34"]


@pytest.mark.asyncio
async def test_overlapping_feed_and_article_share_robots_and_respect_publisher_pace():
    source = SOURCE_BY_ID["vnexpress"]
    requests = []
    clock = asyncio.get_running_loop()

    async def respond(request):
        requests.append((request.url.path, clock.time()))
        if request.url.path == "/robots.txt":
            await asyncio.sleep(0.02)
            return httpx.Response(200, text="User-agent: *\nDisallow: /blocked", request=request)
        return httpx.Response(200, text="approved content", request=request)

    async with _BoundedSourceFetcher(timeout_seconds=2, max_concurrent=4,
                                     transport=httpx.MockTransport(respond),
                                     dns_resolver=public_dns) as fetcher:
        await asyncio.gather(*(
            fetcher.get(f"https://vnexpress.net/{path}", source, max_bytes=1024)
            for path in ("rss/kinh-doanh.rss", "article", "another-article")
        ))
        with pytest.raises(NewsProviderError, match="robots.txt disallows"):
            await fetcher.get("https://vnexpress.net/blocked", source, max_bytes=1024)

    assert [path for path, _ in requests].count("/robots.txt") == 1
    assert len(requests) == 4
    assert all(later[1] - first[1] >= 0.23 for first, later in zip(requests, requests[1:]))


@pytest.mark.asyncio
async def test_publisher_cooldown_shared_without_a_cached_robots_denial(tmp_path):
    source = SOURCE_BY_ID["vnexpress"]
    requests = []
    url = "https://vnexpress.net/article"
    cache = _PersistentNewsFetchCache(tmp_path)

    def respond(request):
        requests.append(request.url.path)
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": "60"}, request=request)
        return httpx.Response(200, text="User-agent: *\nDisallow:", request=request)

    async with _BoundedSourceFetcher(timeout_seconds=2, max_concurrent=4,
                                     transport=httpx.MockTransport(respond),
                                     dns_resolver=public_dns, fetch_cache=cache) as first, \
            _BoundedSourceFetcher(timeout_seconds=2, max_concurrent=4,
                                  transport=httpx.MockTransport(respond),
                                  dns_resolver=public_dns, fetch_cache=cache) as second:
        with pytest.raises(PublisherCooldown, match="HTTP 429"):
            await first.get(url, source, max_bytes=1024)
        with pytest.raises(PublisherCooldown, match="requested a pause"):
            await second.get(url, source, max_bytes=1024)
        assert requests == ["/robots.txt"]

        expired = datetime.now(UTC) - timedelta(minutes=1)
        cache.put("publisher_cooldown", source.id, payload={"retry_at": expired.isoformat()},
                  etag=None, last_modified=None, checked_at=expired)
        assert (await second.get(url, source, max_bytes=1024)).status_code == 200

    assert requests == ["/robots.txt", "/robots.txt", "/article"]


@pytest.mark.asyncio
async def test_follow_slash_redirect_without_changing_canonical_identity():
    source = SOURCE_BY_ID["vnexpress"]
    base = "https://vnexpress.net/article"
    paths = []

    def respond(request):
        paths.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404, request=request)
        if request.url.path == "/article":
            return httpx.Response(301, headers={"location": base + "/"}, request=request)
        assert request.url.path == "/article/"
        return httpx.Response(200, text="article body", request=request)

    async with _BoundedSourceFetcher(timeout_seconds=1, max_concurrent=1,
                                     transport=httpx.MockTransport(respond),
                                     dns_resolver=public_dns) as fetcher:
        result = await fetcher.get(base, source, max_bytes=1024)
    assert result.url == base + "/"
    assert result.body == b"article body"
    assert paths == ["/robots.txt", "/article", "/article/"]
    assert canonicalize_url(result.url) == canonicalize_url(base)


@pytest.mark.asyncio
async def test_real_redirect_loop_still_stops_within_four_hops():
    source = SOURCE_BY_ID["vnexpress"]
    requests = []

    def respond(request):
        requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404, request=request)
        return httpx.Response(301, headers={"location": "/article/"}, request=request)

    async with _BoundedSourceFetcher(timeout_seconds=1, max_concurrent=1,
                                     transport=httpx.MockTransport(respond),
                                     dns_resolver=public_dns) as fetcher:
        with pytest.raises(NewsProviderError, match="redirect limit"):
            await fetcher.get("https://vnexpress.net/article", source, max_bytes=1024)
    assert len([path for path in requests if path != "/robots.txt"]) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("location", [
    "http://vnexpress.net/article/", "https://cafef.vn/article/",
    "https://unregistered.example/article/",
])
async def test_slash_support_does_not_relax_source_or_https_policy(location):
    source = SOURCE_BY_ID["vnexpress"]
    fetched = []

    def respond(request):
        fetched.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(404, request=request)
        return httpx.Response(301, headers={"location": location}, request=request)

    async with _BoundedSourceFetcher(timeout_seconds=1, max_concurrent=1,
                                     transport=httpx.MockTransport(respond),
                                     dns_resolver=public_dns) as fetcher:
        with pytest.raises((NewsProviderError, UnapprovedNewsSourceError)):
            await fetcher.get("https://vnexpress.net/article", source, max_bytes=1024)
    assert fetched == ["https://vnexpress.net/robots.txt", "https://vnexpress.net/article"]
