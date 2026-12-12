"""Phase 0. Test query planning and both web search adapters with offline transports."""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from app.contexts.news.application.planner import plan_news_query, query_news_focus
from app.contexts.news.infrastructure.providers import LiveNewsCollector, SearxNGSearchProvider
from app.contexts.news.infrastructure.search_fallback import PublicNewsSearch
from app.contexts.news.infrastructure.search_trace import trace_search
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID

NOW = datetime(2026, 12, 12, 8, tzinfo=UTC)
QUESTION = (
    "Theo VnExpress trong 7 ngày qua, nhân sự số FPT giúp tập đoàn Nhật giảm "
    "bao nhiêu phần trăm sai sót? Dẫn link bài gốc."
)
TARGET = "https://vnexpress.net/thu-nghiem-12345.html"
SOURCES = [SOURCE_BY_ID["vnexpress"]]


def variants(question, *, missing=None):
    query = plan_news_query(question, mode="live", context_as_of=NOW)
    if missing:
        query = query.model_copy(update={"tickers": missing})
    other = SimpleNamespace(title="Doanh nghiệp khác xây nhà máy tại Osaka", available_at=NOW)
    return LiveNewsCollector._search_queries(query, question + " FPT fpt", [other])


def test_compact_event_terms_avoid_unverified_answers_and_other_headlines():
    generated = variants(QUESTION)
    assert 2 <= len(generated) <= 4
    assert all(q.count("FPT") == 1 and "nhân sự số" in q and "Nhật" in q for q in generated)
    for q in generated:
        assert len(q.split()) <= 12
        assert not any(
            word in q
            for word in (
                "80",
                "bao nhiêu",
                "link",
                "7 ngày",
                "VnExpress",
                "Osaka",
                "OR",
                "latest",
            )
        )


def test_topic_only_search_does_not_infer_the_project_from_the_question():
    results = variants(
        "Vietnam Airlines có kế hoạch gì liên quan đến sản phẩm lúa gạo "
        "tại Đồng bằng sông Cửu Long?"
    )
    assert len(results) >= 2
    assert "Đồng bằng sông Cửu Long" in results[0]
    assert all(
        "Vietnam Airlines" in q and "lúa gạo" in q and "nhiên liệu" not in q for q in results
    )


def test_issuer_variants_and_missing_issuer_scope():
    question = "Lợi nhuận quý IV của ACB và BID thế nào?"
    assert variants(question) == ["ACB Lợi nhuận quý IV", "BID Lợi nhuận quý IV"]
    assert variants(question, missing=["BID"]) == ["BID Lợi nhuận quý IV"]
    assert variants("Tin mới nhất về Vinamilk") == ["Vinamilk", "VNM"]
    assert variants("Hòa Phát (HPG) có mua lại 12% cổ phần không?") == [
        "Hòa Phát mua lại 12% cổ phần",
        "HPG mua lại 12% cổ phần",
    ]


def test_unverified_figure_is_optional_and_direction_literal():
    results = variants("Có đúng là NVIDIA mất 15 tỷ đô không?")
    assert any("15 tỷ đô" in q for q in results)
    assert any("15" not in q for q in results)
    assert all("mất" in q and "loss" not in q and "bốc hơi" not in q for q in results)


@pytest.mark.parametrize(
    "extra",
    [
        "email a@example.org",
        "số điện thoại 0912 345 678",
        "Bearer Abcd",
        "api_key=secret",
        "session_id: abc",
        "tài khoản 12345678",
    ],
)
def test_private_query_never_generates_external_terms(extra):
    assert variants(f"Tin ACB {extra}") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["empty", "unapproved", "wrong_event", "blocked", "http_error"])
async def test_no_relevant_hit_tries_public_rss_with_the_event_and_sanitizes_trace(mode):
    query = plan_news_query(QUESTION, context_as_of=NOW, mode="live")
    sent = []

    def respond(request):
        if request.url.host == "searxng":
            assert request.url.params["language"] == "vi-VN"
            sent.append(request.url.params["q"])
            payload = {"results": []}
            if mode == "unapproved":
                payload["results"].append({"url": "https://unknown.example/test"})
            if mode == "wrong_event":
                payload["results"].append(
                    {
                        "url": "https://vnexpress.net/stock-456.html",
                        "title": "FPT ký hợp đồng tại châu Âu",
                        "engine": "bing news",
                    }
                )
            if mode == "blocked":
                payload["unresponsive_engines"] = [
                    ["bing news", "parsing error secret-string"],
                    ["token-Abcd", "sample"],
                ]
            return httpx.Response(503 if mode == "http_error" else 200, json=payload)
        assert request.url.host == "www.bing.com"
        assert request.url.params["q"] in sent
        return httpx.Response(
            200,
            text=(
                "<rss><channel><item>"
                f"<link>{TARGET}</link><title>Nhân sự số FPT tại Nhật</title>"
                "<description>private snippet</description></item></channel></rss>"
            ),
        )

    collector = LiveNewsCollector(
        searxng_url="http://searxng:8080",
        transport=httpx.MockTransport(respond),
        dns_resolver=lambda host: ["93.184.216.34"],
    )
    with trace_search() as trace:
        results, warnings = await collector._discover(
            variants(QUESTION),
            SOURCES,
            query_news_focus(query),
        )
    assert any(item.url == TARGET for item in results)
    assert all(item.published_at is None for item in results)
    assert bool(warnings) == (mode in {"blocked", "http_error"})
    first = trace["requests"][0]
    assert (
        first["status"]
        == {
            "empty": "empty",
            "unapproved": "filtered",
            "wrong_event": "ok",
            "blocked": "failed",
            "http_error": "failed",
        }[mode]
    )
    if mode == "blocked":
        assert first["unresponsive_engines"]["bing news"] == "parse_error"
    assert trace["searxng_called"]
    assert trace["requests"][-1]["provider"] == "bing_news_rss"
    assert all("elapsed_ms" in item for item in trace["requests"])
    secrets = ("secret-string", "private snippet", "token-Abcd")
    assert not any(x in json.dumps(trace) for x in secrets)


@pytest.mark.asyncio
async def test_partial_engine_outage_keeps_the_result_without_an_extra_call():
    async def respond(request):
        assert request.url.host == "searxng"
        return httpx.Response(
            200,
            json={
                "results": [{"url": TARGET, "engine": "bing news", "title": "FPT nhân sự số Nhật"}],
                "unresponsive_engines": [["duckduckgo", "Suspended: CAPTCHA"]],
            },
        )

    query = plan_news_query(QUESTION, context_as_of=NOW, mode="live")
    collector = LiveNewsCollector("http://searxng:8080", transport=httpx.MockTransport(respond))
    with trace_search() as trace:
        results, warnings = await collector._discover(
            variants(QUESTION)[:1],
            SOURCES,
            query_news_focus(query),
        )
    assert warnings and results[0].url == TARGET
    (entry,) = trace["requests"]
    assert entry["engines_with_hits"] == ["bing news"]
    assert entry["unresponsive_engines"] == {"duckduckgo": "captcha"}
    assert entry["status"] == "partial"


@pytest.mark.asyncio
async def test_slow_sibling_request_does_not_discard_usable_rss():
    async def respond(request):
        if "site:cafef.vn" in request.url.params["q"]:
            await asyncio.sleep(3)
        return httpx.Response(
            200,
            text=(
                "<rss><channel><item>"
                f"<link>{TARGET}</link><title>ACB chia cổ tức bằng tiền</title>"
                "</item></channel></rss>"
            ),
        )

    provider = PublicNewsSearch(
        timeout_seconds=0.5,
        transport=httpx.MockTransport(respond),
        dns_resolver=lambda host: ["93.184.216.34"],
    )
    with trace_search() as trace:
        results, warnings = await provider.search(
            query_news_focus("ACB"),
            [*SOURCES, SOURCE_BY_ID["cafef"]],
            query_override="ACB",
        )
    assert results[0].url == TARGET and warnings
    assert {item["status"] for item in trace["requests"]} == {"ok", "timeout"}


@pytest.mark.asyncio
async def test_healthy_empty_search_keeps_engine_health_separate():
    provider = SearxNGSearchProvider(
        "http://searxng:8080",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": []})),
    )
    with trace_search() as trace:
        assert await provider.search("ACB", SOURCES) == ([], [])
    assert trace["requests"][0]["status"] == "empty"


@pytest.mark.asyncio
async def test_only_the_uncovered_issuer_goes_to_the_public_fallback():
    seen = []

    def respond(request):
        query = request.url.params["q"]
        if request.url.host == "searxng":
            acb = {"url": TARGET, "title": "ACB công bố lợi nhuận quý IV"}
            return httpx.Response(200, json={"results": [acb] if "ACB" in query else []})
        seen.append(query)
        return httpx.Response(
            200,
            text=(
                "<rss><channel><item><link>https://vnexpress.net/other-12345.html</link>"
                "<title>BID công bố lợi nhuận quý IV</title></item></channel></rss>"
            ),
        )

    question = "Lợi nhuận quý IV của ACB và BID thế nào?"
    query = plan_news_query(question, mode="live", context_as_of=NOW)
    collector = LiveNewsCollector(
        searxng_url="http://searxng:8080",
        transport=httpx.MockTransport(respond),
        dns_resolver=lambda host: ["93.184.216.34"],
    )
    results, warnings = await collector._discover(
        variants(question),
        SOURCES,
        query_news_focus(query),
    )
    assert not warnings
    assert {item.title[:3] for item in results} == {"ACB", "BID"}
    assert seen == ["site:vnexpress.net BID Lợi nhuận quý IV"]


@pytest.mark.asyncio
async def test_unconfigured_search_does_not_contact_public_fallback(monkeypatch):
    called = []

    async def record_call(*args):
        called.append(args)
        return [], []

    collector = LiveNewsCollector(searxng_url="")
    monkeypatch.setattr(collector, "_discover_public", record_call)
    assert await collector._discover(["ACB", "BID"], SOURCES, query_news_focus("ACB BID")) == (
        [],
        [],
    )
    assert not called
