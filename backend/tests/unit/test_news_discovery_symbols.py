"""Discovery must not turn uppercase news-request framing into issuer filters."""

import httpx
import pytest
from datetime import UTC, datetime
from app.contexts.news.domain.models import NewsQuery
from app.contexts.news.infrastructure.providers import (
    DiscoveryResult,
    LiveNewsCollector,
    SearxNGSearchProvider,
    _query_tickers,
    _relevance,
)
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID


@pytest.mark.parametrize("question", [
    "Tìm bài viết trên CafeF đăng ngày 03/12/2026 về việc FPT mua lại tòa nhà ABC "
    "với giá bao nhiêu và cung cấp link bài gốc.",
    "Theo bài CafeF đăng ngày 03/12/2026, FPT mua lại tòa nhà ABC. Cho mình link bài gốc.",
])
def test_publisher_date_lookup_searches_the_subject_without_answer_framing(question):
    now = datetime(2026, 12, 3, 15, tzinfo=UTC)
    query = NewsQuery(
        question=question, as_of=now, window_start=now.replace(hour=0), window_end=now,
        explicit_window=True, source_ids=["cafef"], mode="live", tickers=["FPT"],
        request_operation="latest",
    )
    assert LiveNewsCollector._search_queries(query, question + " FPT fpt", []) == [
        "FPT mua lại tòa nhà ABC",
    ]


def test_publisher_impact_lookup_keeps_the_event_and_elides_redundant_ticker():
    question = (
        "Theo bài CafeF đăng ngày 03/12/2026, tìm tin về việc FPT Retail (FRT) mở trung tâm mới. "
        "Kế hoạch này ảnh hưởng gì đến khách hàng? Cho mình link bài gốc."
    )
    now = datetime(2026, 12, 3, 15, tzinfo=UTC)
    query = NewsQuery(
        question=question, as_of=now, window_start=now.replace(hour=0), window_end=now,
        explicit_window=True, source_ids=["cafef"], mode="live", tickers=["FRT"],
        request_operation="impact",
    )
    assert LiveNewsCollector._search_queries(query, question + " FRT frt", []) == [
        "FPT Retail mở trung tâm mới",
    ]


@pytest.mark.parametrize("question", [
    "TIN tức mới nhất của nvidia",
    "Tin tức mới nhất của nvidia",
    "tin tức mới nhất của nvidia",
    "TIN TUC MOI NHAT CUA NVIDIA",
    "TIN TỨC MỚI NHẤT CỦA NVIDIA",
    "ĐANG TÌM TIN VỀ NVIDIA",
])
def test_news_request_framing_does_not_become_unknown_ticker(question):
    assert _query_tickers(question) == []


@pytest.mark.parametrize("question,expected", [
    ("TIN mới nhất của NVDA", ["NVDA"]),
    ("TIN TUC MOI NHAT CUA HPG", ["HPG"]),
    ("Tin NVDA và HPG", ["NVDA", "HPG"]),
    ("TIN về AB&C", ["AB&C"]),
    ("TIN về HPG, NVDA và HPG", ["HPG", "NVDA"]),
])
def test_meaningful_known_and_unknown_symbols_remain_available(question, expected):
    assert _query_tickers(question) == expected


@pytest.mark.parametrize("prefix", ["TIN", "Tin", "tin"])
def test_caps_news_prefix_does_not_block_actual_requested_company(prefix):
    relevant = DiscoveryResult(
        source_id="vnexpress", url="https://vnexpress.net/nvidia-example.html",
        title="Nvidia công bố sản phẩm AI", summary="NVIDIA giới thiệu dòng chip mới.",
    )
    unrelated = DiscoveryResult(
        source_id="vnexpress", url="https://vnexpress.net/other-example.html",
        title="Hòa Phát công bố kết quả kinh doanh", summary="Doanh thu thép tăng trưởng.",
    )
    query = f"{prefix} tức mới nhất của nvidia"
    assert _relevance(relevant, query) > 0
    assert _relevance(unrelated, query) == 0


@pytest.mark.asyncio
async def test_search_subject_applies_to_the_whole_allowlisted_domain_disjunction():
    seen = []

    def handle(request):
        seen.append(request)
        assert request.url.host == "searxng"
        assert request.url.path == "/search"
        assert request.url.params["q"] == (
            "(site:vnexpress.net OR site:cafef.vn) (NVIDIA chip announcement)"
        )
        assert request.url.params["format"] == "json"
        assert request.url.params["categories"] == "general,news"
        assert request.url.params["safesearch"] == "1"
        return httpx.Response(200, json={"results": [
            {"url": "https://cafef.vn/nvidia-source.chn", "title": "NVIDIA chip announcement"},
            {"url": "https://unapproved.example/nvidia", "title": "Outside registry"},
            {"url": "https://vietstock.vn/nvidia.htm", "title": "Registered but not requested"},
            {"url": "http://cafef.vn/nvidia.chn", "title": "Insecure URL"},
        ]})

    provider = SearxNGSearchProvider(
        "http://searxng:8080", transport=httpx.MockTransport(handle),
    )
    results, warnings = await provider.search(
        "NVIDIA chip announcement", [SOURCE_BY_ID["vnexpress"], SOURCE_BY_ID["cafef"]],
    )
    assert not warnings
    assert len(seen) == 1
    assert [result.url for result in results] == ["https://cafef.vn/nvidia-source.chn"]
    assert results[0].published_at is None  # search metadata is not publication evidence


@pytest.mark.asyncio
async def test_search_endpoint_redirect_is_not_followed():
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(302, headers={"Location": "http://different-host/private"})

    provider = SearxNGSearchProvider(
        "http://searxng:8080", transport=httpx.MockTransport(handle),
    )
    results, warnings = await provider.search("NVIDIA", [SOURCE_BY_ID["vnexpress"]])
    assert results == []
    assert warnings == ["SearxNG discovery failed for publishers."]
    assert len(seen) == 1
    assert seen[0].url.host == "searxng"
