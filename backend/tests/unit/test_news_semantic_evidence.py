from datetime import UTC, datetime, timedelta

from app.contexts.news.application.service import _select_quotes
from app.contexts.news.domain.models import NewsDocument, NewsQuery, NewsQueryFocus


AS_OF = datetime(2026, 12, 3, 15, tzinfo=UTC)
PUBLISHED = AS_OF - timedelta(hours=2)


def _article(title: str, body: str) -> NewsDocument:
    return NewsDocument(
        id="synthetic-article",
        source_id="controlled",
        source_name="Controlled publisher",
        source_type="media",
        canonical_url="https://example.test/article",
        title=title,
        text=body,
        tickers=["HPG"],
        published_at=PUBLISHED,
        first_seen_at=PUBLISHED,
        ingested_at=PUBLISHED,
        available_at=PUBLISHED,
    )


def _query(question: str, focus: NewsQueryFocus) -> NewsQuery:
    return NewsQuery(
        question=question,
        tickers=["HPG"],
        as_of=AS_OF,
        window_start=AS_OF - timedelta(days=2),
        window_end=AS_OF,
        semantic_ranking=True,
        request_operation="latest",
        search_focus=focus,
    )


def test_semantic_evidence_accepts_a_paraphrased_subject_and_keeps_exact_offsets():
    lead = "Hòa Phát chuyển một tổ máy sang dùng điện mặt trời để vận hành dây chuyền."
    article = _article("Hòa Phát sử dụng điện mặt trời", lead)
    query = _query(
        "HPG đã đổi cách cấp năng lượng cho nhà máy như thế nào?",
        NewsQueryFocus(
            subject_groups=(("HPG", "Hòa Phát"),),
            required_topic_groups=(("doi cach cap nang luong",),),
            require_topic_passage=True,
        ),
    )

    assert _select_quotes(article, query) == [(0, len(lead), lead)]
    assert not _select_quotes(article, query.model_copy(update={"semantic_ranking": False}))


def test_semantic_evidence_still_requires_the_requested_loan_amount():
    lead = "Hòa Phát hoàn tất khoản vay hợp vốn quốc tế trị giá 2,75 tỷ USD."
    old = "Kể từ khoản vay hợp vốn đầu tiên trị giá 400 triệu USD năm 2019, Hòa Phát đã mở rộng sản xuất."
    article = _article("Hòa Phát hoàn tất khoản vay hợp vốn", f"{lead} {old}")
    query = _query(
        "Theo bài của HPG, khoản vay hợp vốn trị giá bao nhiêu?",
        NewsQueryFocus(
            subject_groups=(("HPG", "Hòa Phát"),),
            required_topic_groups=(("thu xep nguon luc tai chinh",),),
            require_topic_passage=True,
        ),
    )

    assert _select_quotes(article, query) == [(0, len(lead), lead)]


def test_semantic_evidence_keeps_an_explicit_literal_phrase_constraint():
    article = _article("Tin Hòa Phát", "Hòa Phát sử dụng điện mặt trời ở nhà máy.")
    query = _query(
        "Kiểm tra tin HPG có nhắc đúng cụm từ được chỉ định.",
        NewsQueryFocus(
            subject_groups=(("HPG", "Hòa Phát"),),
            required_phrases=("cum tu duoc chi dinh",),
        ),
    )

    assert not _select_quotes(article, query)
