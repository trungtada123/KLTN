"""Conversational request framing must not become mandatory article vocabulary."""

from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.planner import _search_intent_text, plan_news_query
from app.contexts.news.application.service import NewsService
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.retrieval import _query_terms

AS_OF = datetime(2026, 11, 7, 15, tzinfo=UTC)


@pytest.mark.parametrize(
    ("question", "ticker"),
    [
        ("cho tui những tin tức mới nhất của fpt", "FPT"),
        ("cho tui những tin tức mới nhất của FPT", "FPT"),
        ("cho tôi những tin tức mới nhất của FPT", "FPT"),
        ("Bạn cho mình tin FPT mới nhất nhé", "FPT"),
        ("Bạn ơi, cho tui tin FPT mới nhất nhé", "FPT"),
        ("Bạn ơi: tìm giúp mình tin HPG mới nhất nhé", "HPG"),
        ("Bạn tìm giúp mình tin mới của HPG nhé", "HPG"),
        ("Vui lòng gửi em các tin mới nhất của TCB ạ", "TCB"),
        ("Tui muốn xem những bài mới nhất của HPG", "HPG"),
        ("Cho tui những bài báo mới nhất của TCB nhé", "TCB"),
        ("Cho tôi các bài viết gần đây về FPT", "FPT"),
        ("Cho tôi biết thông tin mới nhất của TCB", "TCB"),
    ],
)
def test_news_recipient_words_do_not_exclude_an_issuer_article(question, ticker):
    query = plan_news_query(question, context_as_of=AS_OF, mode="live")
    assert query.tickers == [ticker]
    assert _query_terms(query) == set()
    assert query.question == question
    document = NewsDocument(
        id=f"framing-{ticker}", source_id="cafef", source_name="CafeF",
        source_type="media", canonical_url=f"https://cafef.vn/framing-{ticker}.chn",
        title=f"{ticker} công bố kết quả kinh doanh",
        text=f"{ticker} công bố kết quả kinh doanh trong báo cáo đã đăng.",
        published_at=AS_OF - timedelta(hours=2), first_seen_at=AS_OF - timedelta(hours=1),
        ingested_at=AS_OF - timedelta(hours=1), available_at=AS_OF - timedelta(hours=1),
        tickers=[ticker], retention="excerpt",
    )
    result = NewsService().answer(query, [document])
    assert result["status"] == "success"
    assert {claim["ticker"] for claim in result["claims"]} == {ticker}


@pytest.mark.parametrize(
    ("question", "retained"),
    [
        ("Cho tui tin FPT về cổ tức mới nhất nhé", {"tuc"}),
        ("Bạn cho tôi tin FPT về người mua cổ phiếu nhé", {"nguoi", "mua"}),
        ("Bạn cho mình tin TCB về ngân hàng cho vay nhé", {"vay"}),
        ("Cho tôi tin HPG về bán thép nhé", {"ban"}),
        ("Cho tôi tin FPT về nguồn vốn. Còn hợp đồng ZZX?", {"nguon", "von", "hop", "dong", "zzx"}),
        ("Cho tôi tin FPT về bài toán nhân sự nhé", {"bai", "toan", "nhan"}),
        ("Cho tui những bài toán mới của FPT nhé", {"bai", "toan"}),
        ("Bạn ơi, cho tui những bài về hợp đồng ZZX của FPT nhé", {"hop", "dong", "zzx"}),
        ("Bán cho tôi cổ phiếu FPT", {"ban", "toi"}),
        ("Tin FPT về dự án A", {"du"}),
    ],
)
def test_conversational_cleanup_retains_topics_and_substantive_requests(question, retained):
    assert retained <= _query_terms(plan_news_query(question, context_as_of=AS_OF))


def test_conversational_cleanup_preserves_canonical_sector_and_sale_action():
    question = "Cho tôi tin HPG về bán thép nhé"
    query = plan_news_query(question, context_as_of=AS_OF)
    assert "materials" in query.topics
    assert {"ban", "thep"} <= set(_search_intent_text(question).split())
    assert "ban" in _query_terms(query)


def test_conversational_framing_keeps_period_company_and_new_constraint():
    question = "Cho tui tin HPG ngày 01/01/1990. Chỉ lấy bài về hợp đồng ZZX nhé"
    query = plan_news_query(question, context_as_of=AS_OF)
    assert query.tickers == ["HPG"]
    assert query.explicit_window and query.window_end.year == 1990
    assert {"hop", "dong", "zzx"} <= _query_terms(query)
    assert "01/01/1990" in _search_intent_text(question) or "1990" in _search_intent_text(question)
