"""Natural summary phrasing must not hide a relevant issuer article."""

from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.application.service import NewsService
from app.contexts.news.domain.models import NewsDocument

NOW = datetime(2026, 10, 8, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    "framing",
    [
        "có gì đáng chú ý",
        "có điểm nổi bật nào",
        "có điều cần lưu ý gì",
        "có gì đáng chú ý và có thể ảnh hưởng như thế nào",
        "và ảnh hưởng cần theo dõi",
    ],
)
def test_summary_framing_does_not_require_an_article_to_say_noteworthy(framing):
    document = NewsDocument(
        id="news_vcb_intent",
        source_id="cafef",
        source_name="CafeF",
        source_type="media",
        canonical_url="https://cafef.vn/vietcombank-dieu-chinh-von.chn",
        title="Vietcombank công bố điều chỉnh vốn điều lệ",
        text="Vietcombank công bố điều chỉnh vốn điều lệ trong báo cáo của ngân hàng.",
        published_at=NOW - timedelta(hours=2),
        first_seen_at=NOW - timedelta(hours=1),
        ingested_at=NOW - timedelta(hours=1),
        available_at=NOW - timedelta(hours=1),
        tickers=["VCB"],
        retention="excerpt",
    )
    query = plan_news_query(f"Tin tức VCB gần đây {framing}?", context_as_of=NOW, mode="snapshot")
    result = NewsService().answer(query, [document], snapshot_id="test-only")
    assert result["status"] == "success"
    assert result["claims"][0]["ticker"] == "VCB"
    assert result["claims"][0]["evidence"][0]["source_document_id"] == document.id
    wrong_topic = plan_news_query(
        "Tin tức VCB về hợp đồng có gì đáng chú ý?", context_as_of=NOW, mode="snapshot"
    )
    assert (
        NewsService().answer(wrong_topic, [document], snapshot_id="test-only")["status"]
        == "insufficient_evidence"
    )
