"""Canonical article identity must not manufacture publisher redirect loops."""
import httpx
import pytest
from app.contexts.news.infrastructure.providers import NewsProviderError, _BoundedSourceFetcher
from app.contexts.news.infrastructure.sources import (
    SOURCE_BY_ID,
    UnapprovedNewsSourceError,
    canonicalize_url,
)


def public_dns(_host):
    return ["93.184.216.34"]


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
