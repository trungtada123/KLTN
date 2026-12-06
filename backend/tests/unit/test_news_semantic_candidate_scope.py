from datetime import UTC, datetime, timedelta

from app.contexts.news.domain.models import NewsDocument, NewsQuery, NewsQueryFocus
from app.contexts.news.infrastructure import retrieval


AS_OF = datetime(2026, 11, 13, 9, tzinfo=UTC)


def article(
    label: str, *, ticker: str = "FPT", source: str = "publisher",
    posted: datetime = AS_OF - timedelta(hours=2), seen: datetime = AS_OF - timedelta(hours=1),
) -> NewsDocument:
    return NewsDocument(
        id=label,
        source_id=source,
        source_name="Controlled publisher",
        source_type="media",
        canonical_url=f"https://example.test/{label}",
        title=f"Thông tin doanh nghiệp {label}",
        text="Doanh nghiệp mở một trung tâm dữ liệu mới để đáp ứng nhu cầu của khách hàng.",
        tickers=[ticker],
        published_at=posted,
        first_seen_at=seen,
        ingested_at=seen,
        available_at=seen,
    )


def test_semantic_candidate_uses_fields_without_requiring_a_topic_phrase():
    query = NewsQuery(
        question="FPT mở rộng năng lực điện toán ở đâu?",
        tickers=["FPT"],
        source_ids=("publisher",),
        as_of=AS_OF,
        window_start=AS_OF - timedelta(days=1),
        window_end=AS_OF,
        explicit_window=True,
        search_focus=NewsQueryFocus(
            required_topic_groups=(("mở rộng năng lực điện toán",),),
            require_topic_passage=True,
        ),
        semantic_ranking=True,
    )
    matching = article("paraphrase")
    documents = [
        matching,
        article("wrong-ticker", ticker="TCB"),
        article("wrong-source", source="other"),
        article("unknown-at-cutoff", seen=AS_OF + timedelta(seconds=1)),
        article("outside-date-range", posted=AS_OF - timedelta(days=2)),
    ]

    candidates, _ = retrieval.eligible_documents(query, documents)

    assert candidates == [matching]


def test_semantic_order_and_subset_do_not_use_bm25(monkeypatch):
    query = NewsQuery(
        question="Những tin FPT mới nhất về hạ tầng?",
        tickers=["FPT"],
        as_of=AS_OF,
        window_start=AS_OF - timedelta(days=1),
        window_end=AS_OF,
        explicit_window=True,
        semantic_ranking=True,
    )
    primary = article("more-relevant", posted=AS_OF - timedelta(hours=4))
    secondary = article("less-relevant", posted=AS_OF - timedelta(hours=2))
    rejected = article("ranker-rejected", posted=AS_OF - timedelta(hours=1))

    def unexpected_bm25(*_):
        raise AssertionError("A semantic request should not compute lexical scores.")

    class Ranker:
        def rank(self, request, candidates):
            assert request == query
            assert {doc.id for doc in candidates} == {primary.id, secondary.id, rejected.id}
            return [primary, secondary]

    monkeypatch.setattr(retrieval, "_bm25_scores", unexpected_bm25)

    result = retrieval.retrieve_news(query, [rejected, secondary, primary], Ranker())

    assert result.documents == [primary, secondary]
    assert result.scores == {}
