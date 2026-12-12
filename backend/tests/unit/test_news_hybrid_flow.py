"""News mode integration on persisted evidence. Only service boundaries are doubled."""

from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.infrastructure import hybrid_dense as dense
from app.contexts.news.infrastructure.hybrid import fuse, strategy
from app.contexts.news.infrastructure.hybrid_archive import HybridArchive
from app.contexts.news.infrastructure.providers import CollectionResult
from app.core.config import Settings
from test_news_phase0 import QUESTION, article, citations
from test_news_phase0 import news as news


def search_double(monkeypatch, missing=()):
    monkeypatch.setattr(HybridArchive, "indexed", lambda _, ids: set(ids) - set(missing))
    seen = []

    def search(question, allowed):
        seen.append(set(allowed))
        return [dense.DenseHit(k, 0, 8, 0.7) for k in sorted(allowed)]

    monkeypatch.setattr(dense, "search_dense", search)
    return seen


def test_default_and_intents():
    assert Settings.model_fields["news_retrieval_mode"].default == "legacy"
    assert strategy(plan_news_query("Tin tức mới nhất của FPT là gì?")) == "broad"
    assert strategy(plan_news_query("FPT phát triển nhà máy trí tuệ nhân tạo ra sao?")) == "event"
    assert strategy(plan_news_query("mua")) == "mixed"


def test_rrf_keeps_older_event_pending_and_each_issuer():
    query = plan_news_query(QUESTION).model_copy(update={"tickers": ["FPT", "HPG"]})
    docs = [article(str(i), age=i + 1) for i in range(50)]
    docs += [article("pending"), article("other", ticker="HPG")]
    hits = [dense.DenseHit("49", 0, 10, 0.97)]
    keys = fuse(query, docs, {d.id for d in docs} - {"pending"}, hits, ["48"], 12)
    assert len(keys) == len(set(keys)) == 12
    assert {"49", "48", "pending", "other"} <= set(keys)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy", "shadow", "hybrid"])
async def test_pinned_mode_isolation(news, monkeypatch, mode):
    seen = search_double(monkeypatch)
    news.settings.news_retrieval_mode = mode
    target = article()
    news.save(target)
    stamp = datetime.now(UTC)
    snapshot = news.repo.freeze_snapshot(stamp)
    news.db.commit()
    news.save(article("outside", age=1))
    result = await news.run(dataset_snapshot_id=snapshot, options={"include_trace": True})
    assert {e["source_document_id"] for e in citations(result)} == {"target"}
    assert result["dataset_snapshot_id"] == snapshot
    news.collect.assert_not_awaited()
    assert seen == ([] if mode == "legacy" else [{"target"}])
    assert len(news.rankings) == (2 if mode == "shadow" else 1)
    trace = result["_news_ranking"]
    assert ("shadow" in trace) == (mode == "shadow")
    assert ("retrieval" in trace) == (mode == "hybrid")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["outage", "not_ready", "invalid", "timeout", "no_object"])
async def test_dense_failure_and_object_fallback(news, monkeypatch, failure):
    search_double(monkeypatch, {"target"} if failure == "not_ready" else ())
    news.settings.news_retrieval_mode = "hybrid"
    news.save(article())

    def fail(*_):
        if failure == "invalid":
            return [dense.DenseHit("target", 0, 999, 0.8)]
        if failure == "timeout":
            raise TimeoutError
        raise dense.DenseUnavailable

    if failure != "no_object":
        monkeypatch.setattr(dense, "search_dense", fail)
    result = await news.run(context={"as_of": datetime.now(UTC)}, options={"include_trace": True})
    assert citations(result)[0]["source_document_id"] == "target"
    trace = result["_news_ranking"]["retrieval"]
    if failure == "no_object":
        assert trace["postgres"] == 1
    else:
        assert "fallback" in trace
    news.collect.assert_not_awaited()


@pytest.mark.asyncio
async def test_refresh_unembedded_and_missing_issuer(news, monkeypatch):
    news.settings.news_retrieval_mode = "hybrid"
    seen = search_double(monkeypatch, {"target"})
    news.save(article("old", text="FPT ra mắt chương trình đào tạo sinh viên."))
    target = article()
    news.collect.return_value = CollectionResult([target], [], {"article_text_verified": 1})
    result = await news.run(options={"include_trace": True})
    assert news.collect.await_count == 1
    assert seen and all("target" not in batch for batch in seen)
    assert "target" in result["_news_ranking"]["retrieval"]["fused_ids"]
    assert "target" in {e["source_document_id"] for e in citations(result)}


@pytest.mark.asyncio
async def test_time_bound_excludes_late_revision(news, monkeypatch):
    seen = search_double(monkeypatch)
    news.settings.news_retrieval_mode = "hybrid"
    news.save(article(age=5), article("future", age=1))
    result = await news.run(context={"as_of": datetime.now(UTC) - timedelta(minutes=3)})
    assert seen == [{"target"}]
    assert citations(result)[0]["source_document_id"] == "target"


@pytest.mark.asyncio
async def test_shadow_never_substitutes_its_own_ranking(news, monkeypatch):
    search_double(monkeypatch)
    news.settings.news_retrieval_mode = "shadow"
    news.save(article())
    calls = []

    async def disagree(question, candidates, **kwargs):
        calls.append(question)
        return [] if len(calls) > 1 else [candidates[0]["id"]]

    monkeypatch.setattr(news, "rank_news", disagree)
    result = await news.run(context={"as_of": datetime.now(UTC)}, options={"include_trace": True})
    assert len(calls) == 2
    assert result["_news_ranking"]["shadow"]["ranked_ids"] == []
    assert citations(result)[0]["source_document_id"] == "target"


@pytest.mark.asyncio
async def test_mixed_question_keeps_planned_scope(news, monkeypatch):
    news.settings.news_retrieval_mode = "hybrid"
    seen = search_double(monkeypatch)
    news.save(article(), article("outside", ticker="HPG", text="HPG công bố kế hoạch mới."))
    planned = plan_news_query(QUESTION, context_as_of=datetime.now(UTC))
    mixed = "Giá đóng cửa FPT và " + QUESTION
    observed = []

    async def capture(question, candidates, **kwargs):
        observed.append(question)
        return [candidates[0]["id"]]

    monkeypatch.setattr(news, "rank_news", capture)
    result = await news.run(question=mixed, planned=planned, context={"as_of": planned.as_of})
    assert seen == [{"target"}]
    assert observed[0].startswith(mixed)
    assert citations(result)[0]["source_document_id"] == "target"
    news.collect.assert_not_awaited()
