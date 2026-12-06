from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.llm_ranking import prepare_semantic_news_ranker
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable

AS_OF = datetime(2026, 10, 2, 12, tzinfo=UTC)


def document(key, title, *, hours=1, source="cafef"):
    published = AS_OF - timedelta(hours=hours)
    return NewsDocument(
        id=key, source_id=source, source_name=source, source_type="media",
        canonical_url=f"https://{source}.vn/{key}", title=title, text=title,
        published_at=published, first_seen_at=published, ingested_at=published,
        available_at=published, tickers=["FPT"], retention="excerpt",
    )


class Gateway:
    def __init__(self, error):
        self.error = error

    def enabled(self):
        return True

    async def rank_news(self, *args, **kwargs):
        raise self.error


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    GeminiUnavailable("upstream unavailable", status_code=503),
    GeminiUnavailable("wrapped upstream unavailable", provider_status_codes=(503,)),
])
async def test_503_degrades_with_bm25_inside_verified_candidate_pool(error):
    query = plan_news_query("FPT dividend", context_as_of=AS_OF).model_copy(
        update={"semantic_ranking": True}
    )
    in_scope = document("candidate", "FPT dividend distribution")
    out_of_window = document("old", "FPT dividend", hours=900)
    wrong_topic = document("cloud", "FPT launches a new cloud computing platform")
    ranker, warnings, trace = await prepare_semantic_news_ranker(
        query, [in_scope, out_of_window, wrong_topic], Gateway(error), user_id="test",
        question=query.question,
    )

    assert [item.id for item in ranker.rank(query, [in_scope, out_of_window, wrong_topic])] == [
        "candidate"
    ]
    assert "news_semantic_provider_503_using_bm25" in warnings
    assert trace["status"] == "degraded_bm25"
    assert "candidate" in trace["candidate_ids"]
    assert "old" not in trace["candidate_ids"]
    assert "cloud" in trace["candidate_ids"]  # semantic pool retains paraphrase candidates


@pytest.mark.asyncio
async def test_non_503_provider_error_does_not_silently_fall_back():
    query = plan_news_query("FPT dividend", context_as_of=AS_OF).model_copy(
        update={"semantic_ranking": True}
    )
    candidate = document("candidate", "FPT dividend distribution")
    ranker, warnings, trace = await prepare_semantic_news_ranker(
        query, [candidate], Gateway(GeminiUnavailable("invalid response", status_code=400)),
        user_id="test", question=query.question,
    )
    assert ranker.rank(query, [candidate]) == []
    assert warnings == ["news_semantic_ranking_unavailable"]
    assert trace["status"] == "unavailable"


@pytest.mark.asyncio
async def test_terminal_non_503_status_wins_over_earlier_retry_status():
    query = plan_news_query("FPT dividend", context_as_of=AS_OF).model_copy(
        update={"semantic_ranking": True}
    )
    candidate = document("candidate", "FPT dividend distribution")
    error = GeminiUnavailable(
        "terminal rejection", status_code=402, provider_status_codes=(503, 402)
    )
    ranker, warnings, _ = await prepare_semantic_news_ranker(
        query, [candidate], Gateway(error), user_id="test", question=query.question
    )
    assert ranker.rank(query, [candidate]) == []
    assert warnings == ["news_semantic_ranking_unavailable"]
