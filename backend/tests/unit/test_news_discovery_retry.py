import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.domain.models import NewsDocument, NewsQuery, NewsQueryFocus
from app.contexts.news.infrastructure.providers import DiscoveryResult, LiveNewsCollector, _collection_stat

NOW = datetime(2026, 11, 13, 9, tzinfo=UTC)
PRIMARY_QUERY = "VCCI kiến nghị nghĩa vụ tái chế điện thoại"
SHORT_QUERY = "VCCI tái chế điện thoại"
EARLY_HIT = DiscoveryResult(
    "vnexpress", "https://vnexpress.net/kien-nghi-tai-che-100001.html",
    "VCCI kiến nghị về nghĩa vụ tái chế điện thoại",
)
RETRY_HIT = DiscoveryResult(
    "vnexpress", "https://vnexpress.net/ty-le-tai-che-100002.html",
    "VCCI đề xuất giảm tỷ lệ tái chế điện thoại",
)
ARTICLE_TEXT = (
    "VCCI kiến nghị giảm tỷ lệ tái chế bắt buộc đối với điện thoại từ 15% xuống 3%. "
    "Theo VCCI, quy định hiện hành khó thực hiện với thiết bị có vòng đời dài."
)


def news_query(*, short_query=SHORT_QUERY):
    return NewsQuery(
        question=f"Tìm tin mới về {PRIMARY_QUERY}.",
        as_of=NOW,
        window_start=NOW - timedelta(days=1),
        window_end=NOW,
        mode="live",
        search_focus=NewsQueryFocus(
            subject_groups=(("VCCI",),),
            required_topic_groups=(("tái chế",), ("điện thoại",)),
            search_queries=(PRIMARY_QUERY,),
            fallback_search_query=short_query,
        ),
    )


def article(candidate, *, published_at, text=ARTICLE_TEXT, title=None):
    return NewsDocument(
        id=candidate.url.rsplit("/", 1)[-1],
        source_id=candidate.source_id,
        source_name="VnExpress",
        source_type="media",
        canonical_url=candidate.url,
        title=title or candidate.title,
        text=text,
        published_at=published_at,
        first_seen_at=NOW,
        ingested_at=NOW,
        available_at=NOW,
    )


def make_collector(monkeypatch, articles, *, max_articles=5):
    searched, downloaded = [], []

    class Search:
        async def search(self, query, _sources, variants=()):
            searched.append((query, variants))
            return ([EARLY_HIT] if query == PRIMARY_QUERY else [EARLY_HIT, RETRY_HIT]), []

    collector = LiveNewsCollector(
        search_provider=Search(), max_articles=max_articles, timeout_seconds=5,
        request_timeout_seconds=0.5,
    )

    async def feeds(*_args):
        return []

    async def download(_fetcher, candidate, *_args, **_kwargs):
        downloaded.append(candidate.url)
        return articles[candidate.url]

    monkeypatch.setattr(collector, "_feed_candidates", feeds)
    monkeypatch.setattr(collector, "_download_candidate", download)
    return collector, searched, downloaded


@pytest.mark.asyncio
@pytest.mark.parametrize("evidence", ["reused_cached", "article_text_verified", None])
async def test_discovery_distinguishes_readable_articles_from_extraction_failure(monkeypatch, evidence):
    collector, _, _ = make_collector(monkeypatch, {}, max_articles=1)

    async def download(*args, **kwargs):
        _collection_stat("article_requests")
        if evidence:
            _collection_stat(evidence)
        return None

    monkeypatch.setattr(collector, "_download_candidate", download)
    documents, warnings = await collector.collect(news_query())
    assert not documents
    assert any("no permitted full article text" in warning for warning in warnings) is (evidence is None)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["unrelated_body", "out_of_window", "unknown_date"])
async def test_collector_uses_shorter_query_once_when_first_hit_cannot_answer(monkeypatch, failure):
    first = article(EARLY_HIT, published_at=NOW - timedelta(hours=3))
    if failure == "unrelated_body":
        first = first.model_copy(update={
            "title": "VCCI tổ chức diễn đàn doanh nghiệp",
            "text": "VCCI tổ chức diễn đàn để kết nối doanh nghiệp với các nhà đầu tư.",
        })
    if failure == "out_of_window":
        first = first.model_copy(update={"published_at": NOW - timedelta(days=2)})
    if failure == "unknown_date":
        first = first.model_copy(update={"published_at": None})
    wanted = article(RETRY_HIT, published_at=NOW - timedelta(hours=1))
    collector, searched, downloaded = make_collector(
        monkeypatch, {EARLY_HIT.url: first, RETRY_HIT.url: wanted},
    )

    result = await collector.collect(news_query())

    assert searched == [(PRIMARY_QUERY, []), (SHORT_QUERY, [])]
    assert downloaded == [EARLY_HIT.url, RETRY_HIT.url]
    assert result[0][-1].canonical_url == RETRY_HIT.url
    assert result.stats["topic_search_retry_attempted"] == 1
    assert result.stats["topic_search_retry_accepted"] == 1


@pytest.mark.asyncio
async def test_collector_skips_retry_when_first_article_is_verified_and_current(monkeypatch):
    first = article(EARLY_HIT, published_at=NOW - timedelta(hours=3))
    collector, searched, downloaded = make_collector(monkeypatch, {EARLY_HIT.url: first})

    result = await collector.collect(news_query())

    assert searched == [(PRIMARY_QUERY, [])]
    assert downloaded == [EARLY_HIT.url]
    assert result[0][0].canonical_url == EARLY_HIT.url
    assert "topic_search_retry_attempted" not in result.stats


@pytest.mark.asyncio
@pytest.mark.parametrize("max_articles,short_query", [(1, SHORT_QUERY), (5, PRIMARY_QUERY)])
async def test_collector_retry_respects_request_budget_and_skips_duplicate_query(
    monkeypatch, max_articles, short_query,
):
    collector, searched, downloaded = make_collector(
        monkeypatch, {EARLY_HIT.url: None}, max_articles=max_articles,
    )

    result = await collector.collect(news_query(short_query=short_query))

    assert searched == [(PRIMARY_QUERY, [])]
    assert downloaded == [EARLY_HIT.url]
    assert result[0] == []
    assert "topic_search_retry_attempted" not in result.stats


@pytest.mark.asyncio
async def test_collector_uses_public_short_query_when_configured_search_fails(monkeypatch):
    wanted = article(RETRY_HIT, published_at=NOW - timedelta(hours=1))
    collector, _, downloaded = make_collector(monkeypatch, {RETRY_HIT.url: wanted})
    public_calls, engine_calls = [], []
    engine = LiveNewsCollector("http://127.0.0.1:8888").search_provider

    async def engine_search(query, _sources, _variants=()):
        engine_calls.append(query)
        return [], ["SearxNG discovery failed for publishers."]

    async def public_search(_focus, _sources, query=None):
        public_calls.append(query)
        return ([RETRY_HIT] if query == SHORT_QUERY else []), []

    monkeypatch.setattr(engine, "search", engine_search)
    monkeypatch.setattr(collector, "_discover_public", public_search)
    collector.searxng_url = engine.base_url
    collector.search_provider = engine

    result = await collector.collect(news_query())

    assert engine_calls == [PRIMARY_QUERY]
    assert public_calls == [None, SHORT_QUERY]
    assert downloaded == [RETRY_HIT.url]
    assert result[0] == [wanted]


@pytest.mark.asyncio
async def test_collector_returns_after_short_retry_times_out(monkeypatch):
    collector, searched, downloaded = make_collector(monkeypatch, {EARLY_HIT.url: None})
    collector.timeout_seconds = 1.5
    initial_search = collector.search_provider.search

    async def search(query, sources, variants=()):
        result = await initial_search(query, sources, variants)
        if query == SHORT_QUERY:
            await asyncio.sleep(5)
        return result

    monkeypatch.setattr(collector.search_provider, "search", search)

    result = await asyncio.wait_for(collector.collect(news_query()), timeout=2)

    assert searched == [(PRIMARY_QUERY, []), (SHORT_QUERY, [])]
    assert downloaded == [EARLY_HIT.url]
    assert result[0] == []
    assert result[1] == ["Focused news search retry exceeded its time budget."]
