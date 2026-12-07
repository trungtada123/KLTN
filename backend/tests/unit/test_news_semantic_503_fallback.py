from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.application.service import NewsService
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.llm_ranking import prepare_semantic_news_ranker
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable

AS_OF = datetime(2026, 10, 2, 12, tzinfo=UTC)


def document(key, title, *, hours=1, source="cafef", article_text=None):
    published = AS_OF - timedelta(hours=hours)
    return NewsDocument(
        id=key, source_id=source, source_name=source, source_type="media",
        canonical_url=f"https://{source}.vn/{key}", title=title, text=article_text or title,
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


class RecordingGateway:
    def __init__(self, relevant, fail_first=False):
        self.relevant = relevant
        self.fail_first = fail_first
        self.calls = []

    def enabled(self):
        return True

    async def rank_news(self, _question, candidates, **_kwargs):
        self.calls.append(candidates)
        if self.fail_first and len(self.calls) == 1:
            raise GeminiUnavailable("temporary", status_code=503)
        return [item["id"] for item in candidates if item["title"] in self.relevant]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_first", [False, True])
async def test_semantic_prefilter_rescues_relevant_old_article_before_32_slots(fail_first):
    query = plan_news_query("FPT phân phối phần lãi cho người sở hữu thế nào?", context_as_of=AS_OF)
    query = query.model_copy(update={"semantic_ranking": True, "tickers": ["FPT"]})
    documents = [document(f"new-{i}", f"FPT cập nhật dịch vụ số tại địa phương {i}", hours=i + 1)
                 for i in range(36)]
    old = document("relevant", "FPT công bố chi trả cổ tức bằng tiền mặt", hours=120)
    excluded = document("excluded", "FPT phát cổ tức", hours=850)
    gateway = RecordingGateway({old.title, excluded.title}, fail_first=fail_first)

    ranker, warnings, trace = await prepare_semantic_news_ranker(
        query, [*documents, old, excluded], gateway, user_id="test", question=query.question,
    )
    assert trace["eligible_count"] == 37
    assert trace["prefilter_batches"] == 2
    assert trace["prefilter_failed_batches"] == fail_first
    assert ("news_semantic_prefilter_incomplete" in warnings) == fail_first
    assert old.id in trace["candidate_ids"]
    assert excluded.id not in trace["candidate_ids"]
    assert trace["ranked_ids"] == [old.id]
    assert all(0 < len(call) <= 32 for call in gateway.calls)
    assert [item.canonical_url for item in ranker.rank(query, [old, excluded])] == [
        old.canonical_url,
    ]


@pytest.mark.asyncio
async def test_semantic_passage_hint_keeps_the_exact_quote_for_the_requested_deal():
    query = plan_news_query(
        "Trong 30 ngày qua, FPT huy động bao nhiêu từ các tổ chức nước ngoài?",
        context_as_of=AS_OF,
    ).model_copy(update={"semantic_ranking": True, "tickers": ["FPT"]})
    fillers = [document(f"item-{i}", f"FPT ra mắt dịch vụ tại địa phương {i}", hours=i + 1)
               for i in range(34)]
    lead = "FPT huy động 120 triệu USD từ các định chế tài chính nước ngoài."
    old = document(
        "deal", "FPT tiếp cận nguồn vốn quốc tế", hours=120,
        article_text=lead + " Năm trước công ty đã huy động 450 triệu USD từ một nhóm ngân hàng.",
    )

    class PassageGateway(RecordingGateway):
        async def rank_news(self, question, candidates, **kwargs):
            if candidates[0]["id"].startswith("p"):
                self.calls.append(candidates)
                return [item["id"] for item in candidates if item["excerpt"].startswith(lead)]
            return await super().rank_news(question, candidates, **kwargs)

    ranker, _, trace = await prepare_semantic_news_ranker(
        query, [*fillers, old], PassageGateway({old.title}), user_id="test",
        question=query.question,
    )
    result = NewsService(ranker).answer(query, [*fillers, old])
    assert trace["quote_offsets"] == {old.id: (0,)}
    quotes = [item["quote"] for claim in result["claims"] for item in claim["evidence"]
              if item["source_document_id"] == old.id]
    assert quotes
    assert all("120 triệu USD" in quote and "450 triệu USD" not in quote for quote in quotes)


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
