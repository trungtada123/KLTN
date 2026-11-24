"""A search result locates a publisher URL, never supplies source evidence."""
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import pytest
from app.contexts.news.application.planner import news_search_focus
from app.contexts.news.application.search_focus import SearchFocus
from app.contexts.news.infrastructure.operations_observations import (
    NewsObservationBatch,
    read_news_observations,
)
from app.contexts.news.infrastructure.search_fallback import PublicNewsSearch
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID


def public_dns(_host):
    return ["93.184.216.34"]


def xml_item(url, title="NVIDIA leader loses wealth"):
    wrapper = "https://www.bing.com/news/apiclick.aspx?url=" + quote(url, safe="")
    return (
        f"<item><title>{title}</title><link>{wrapper}</link>"
        "<description>NVIDIA loses 15 billion dollars.</description>"
        "<pubDate>Fri, 06 Nov 2026 09:11:00 GMT</pubDate></item>"
    )


def test_public_fallback_preserves_named_topic_with_or_without_issuer():
    query = '"Gunma" "đổi mới sáng tạo"'
    for groups, alternate in (((), "Gunma đổi mới sáng tạo"), ((("FPT",),), "FPT Gunma")):
        focus = SearchFocus(
            subject_groups=groups,
            event_anchors=("Gunma", "đổi mới sáng tạo"),
            search_queries=(query,),
        )
        assert PublicNewsSearch.queries(focus) == (query, alternate)


@pytest.mark.asyncio
async def test_public_index_decodes_only_registered_article_targets_without_fetching_wrapper(tmp_path):
    requests = []
    target = "https://cafef.vn/nvidia-leader-loses-wealth-123.chn"
    body = ("<rss><channel>" + xml_item(target)
            + xml_item("https://unregistered.invalid/example")
            + xml_item("http://cafef.vn/insecure-123.chn")
            + xml_item("https://cafef.vn/nvda.html") + "</channel></rss>")

    def handler(request):
        requests.append(request)
        return httpx.Response(200, text=body, request=request)

    provider = PublicNewsSearch(transport=httpx.MockTransport(handler), dns_resolver=public_dns)
    focus = news_search_focus("NVIDIA mất 15 tỷ đô có đúng không?")
    async with NewsObservationBatch(tmp_path, "live_rss"):
        results, warnings = await provider.search(focus, [SOURCE_BY_ID["cafef"]])
    assert warnings == [] and [r.url for r in results] == [target]
    assert results[0].published_at is None
    assert len(requests) <= 2
    assert all(r.url.host == "www.bing.com" and r.url.path == "/news/search" for r in requests)
    queries = [parse_qs(urlsplit(str(r.url)).query)["q"][0] for r in requests]
    assert all("site:cafef.vn" in q for q in queries)
    assert any("15" in q for q in queries)
    observation = read_news_observations(tmp_path)["web", "public_web"]
    assert observation["status"] == "ok"
    assert observation["checked_count"] == observation["success_count"] == len(requests)


@pytest.mark.parametrize("link", [
    "https://www.bing.com/redirect?url=https://cafef.vn/story.chn",
    "https://www.bing.com/news/apiclick.aspx?url=https://cafef.vn/one&url=https://cafef.vn/two",
    "https://user:secret@www.bing.com/news/apiclick.aspx?url=https://cafef.vn/story.chn",
])
def test_invalid_index_wrapper_not_used(link):
    assert PublicNewsSearch.target(link) is None


def test_http_spelling_of_wrapper_is_only_decoded_never_fetched():
    link = "http://www.bing.com/news/apiclick.aspx?url=https%3A%2F%2Fcafef.vn%2Fstory.chn"
    assert PublicNewsSearch.target(link) == "https://cafef.vn/story.chn"
    assert PublicNewsSearch.target("http://cafef.vn/story.chn") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("body,status", [
    ("<!DOCTYPE rss><rss/>", 200), ("invalid", 200), ("", 302),
])
async def test_index_faults_are_bounded_and_not_reinterpreted_as_verified_absence(body, status):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, text=body, request=request,
                              headers={"Location": "https://unregistered.invalid/"})

    provider = PublicNewsSearch(transport=httpx.MockTransport(handler), dns_resolver=public_dns)
    results, warnings = await provider.search(news_search_focus("NVIDIA có tin gì mới?"),
                                              [SOURCE_BY_ID["cafef"]])
    assert not results and warnings == ["Public news discovery fallback unavailable."]
    assert len(calls) == 1
