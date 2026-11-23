"""Keep source body declarations after concatenated publisher recommendations."""

from datetime import UTC, datetime, timedelta

from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.retrieval import (
    document_matches_ticker,
    primary_search_text,
    retained_article_ranges,
    retrieve_news,
)

NOW = datetime(2026, 11, 12, tzinfo=UTC)


def source(text, *, country="VN"):
    return NewsDocument(
        id="source", source_id="fixture", source_name="Publisher", source_type="media",
        title="Tập đoàn công bố giao dịch chuyển nhượng", text=text,
        canonical_url="https://example.invalid/source", published_at=NOW - timedelta(days=1),
        first_seen_at=NOW, ingested_at=NOW, available_at=NOW, country=country,
    )


def test_issuer_declaration_restores_body_after_recommendation_cards():
    lead = "Tập đoàn công bố giao dịch chuyển nhượng tại công ty con."
    cards = " - 10-11-2026Tin một công ty khác - 09-11-2026Một người rời hội đồng "
    body = "Ngày 11/11, Công ty Cổ phần Thử Nghiệm (mã QXH) công bố giao dịch chuyển nhượng."
    document = source(lead + cards + body)
    ranges = retained_article_ranges(document.text)

    assert [document.text[left:right] for left, right in ranges] == [lead, body]
    assert document_matches_ticker(document, "QXH")
    assert body in primary_search_text(document)
    assert "Tin một công ty khác" not in primary_search_text(document)
    query = plan_news_query("Tin giao dịch chuyển nhượng", context_as_of=NOW, context_ticker="QXH")
    assert retrieve_news(query, [document]).documents == [document]


def test_recommendation_issuer_without_body_declaration_stays_excluded():
    document = source(
        "Một công ty khác công bố giao dịch chuyển nhượng. "
        "- 10-11-2026QXH mua công ty con - 09-11-2026QXH thay chủ tịch. "
        "Các đối tác tiếp tục thảo luận."
    )
    assert not document_matches_ticker(document, "QXH")
    assert retained_article_ranges(document.text) == ((0, len(document.text)),)


def test_explicit_domestic_listing_can_establish_unknown_country():
    domestic = source(
        "Ngân hàng TMCP Thử Nghiệm (mã chứng khoán: QXH) công bố kết quả chào bán.",
        country="unknown",
    )
    foreign = source(
        "An overseas company (NASDAQ: QXH) announced its share offering.",
        country="unknown",
    ).model_copy(update={
        "id": "foreign", "canonical_url": "https://example.invalid/foreign",
    })
    query = plan_news_query("Tin chào bán", context_as_of=NOW, context_ticker="QXH")
    assert retrieve_news(query, [domestic, foreign]).documents == [domestic]


def test_metric_plan_request_excludes_actual_result_of_a_different_measure():
    plan = source(
        "FPT điều chỉnh kế hoạch lợi nhuận sau thuế lên 80 tỷ đồng."
    ).model_copy(update={"title": "FPT điều chỉnh kế hoạch"})
    actual = source(
        "FPT ghi nhận lợi nhuận sau thuế 90 tỷ đồng. Sản lượng đạt 110% kế hoạch."
    ).model_copy(update={
        "id": "actual", "canonical_url": "https://example.invalid/actual",
        "title": "FPT công bố kết quả",
    })
    query = plan_news_query("Mục tiêu lãi sau thuế của FPT mới là bao nhiêu?", context_as_of=NOW)
    assert retrieve_news(query, [plan, actual]).documents == [plan]
    comparison = plan_news_query(
        "Mục tiêu lãi sau thuế FPT và kết quả thực tế ra sao?", context_as_of=NOW,
    )
    assert {document.id for document in retrieve_news(comparison, [plan, actual]).documents} == {
        "source", "actual",
    }


def test_equity_sale_query_does_not_match_commodity_price_buy_sell_words():
    sale = source(
        "FPT thông qua chủ trương chuyển nhượng 40% vốn tại công ty con."
    ).model_copy(update={"title": "FPT công bố chủ trương thoái vốn"})
    commodity = source(
        "FPT bán vàng với giá 150 triệu đồng/lượng. Giá mua không thay đổi."
    ).model_copy(update={
        "id": "commodity", "canonical_url": "https://example.invalid/commodity",
        "title": "Giá mua bán vàng tại FPT",
    })
    query = plan_news_query("FPT đã bán xong vốn tại công ty con chưa?", context_as_of=NOW)
    assert retrieve_news(query, [sale, commodity]).documents == [sale]
    ordinary = plan_news_query("Bạn có tin về FPT không?", context_as_of=NOW)
    assert retrieve_news(ordinary, [commodity]).documents == [commodity]


def test_mixed_plan_and_sale_can_use_separate_source_clauses():
    document = source(
        "FPT dự kiến chuyển nhượng 20% vốn tại công ty con. "
        "FPT đặt mục tiêu doanh thu 300 tỷ đồng."
    ).model_copy(update={"title": "FPT thông qua kế hoạch kinh doanh và tái cơ cấu"})
    query = plan_news_query(
        "FPT dự kiến bán vốn công ty con, mục tiêu doanh thu là bao nhiêu?",
        context_as_of=NOW,
    )
    assert retrieve_news(query, [document]).documents == [document]


def test_disbursement_question_excludes_other_operations_of_same_issuer():
    disbursement = source(
        "FPT đã giải ngân toàn bộ 500 tỷ đồng thu ròng từ đợt IPO."
    ).model_copy(update={"title": "FPT công bố tiến độ sử dụng vốn"})
    operations = source(
        "FPT công bố sản lượng trong tháng tăng 20% so với cùng kỳ."
    ).model_copy(update={
        "id": "operations", "title": "FPT cập nhật hoạt động kinh doanh",
        "canonical_url": "https://example.invalid/operations",
    })
    query = plan_news_query(
        "Tiền IPO của FPT giải ngân hết chưa, số thu ròng là bao nhiêu?",
        context_as_of=NOW,
    )
    assert retrieve_news(query, [disbursement, operations]).documents == [disbursement]


def test_rename_request_keeps_literal_company_and_excludes_other_renaming():
    wanted = source(
        "Mộc Lan đổi tên thành Trúc Xanh. Giao dịch tên cũ tiếp tục có hiệu lực."
    ).model_copy(update={"title": "Mộc Lan đổi tên thành Trúc Xanh"})
    other = source(
        "Sao Mai đổi tên thành Ánh Dương. Giao dịch tên cũ tiếp tục có hiệu lực."
    ).model_copy(update={
        "id": "other-name", "title": "Sao Mai đổi tên thành Ánh Dương",
        "canonical_url": "https://example.invalid/other-name",
    })
    operations = source("Mộc Lan tăng trưởng doanh thu 20% trong năm.").model_copy(update={
        "id": "operations", "title": "Mộc Lan cập nhật hoạt động",
        "canonical_url": "https://example.invalid/operations",
    })
    query = plan_news_query(
        "Mộc Lan đổi sang tên Trúc Xanh rồi thì giao dịch tên cũ còn hiệu lực không?",
        context_as_of=NOW,
    )
    assert retrieve_news(query, [other, operations, wanted]).documents == [wanted]


def test_disbursement_and_result_question_keeps_each_supported_part():
    disbursement = source("FPT đã giải ngân toàn bộ 500 tỷ đồng thu ròng.").model_copy(update={
        "title": "FPT sử dụng vốn",
    })
    plan = source("FPT đặt mục tiêu doanh thu 900 tỷ đồng.").model_copy(update={
        "id": "plan", "title": "FPT công bố kế hoạch",
        "canonical_url": "https://example.invalid/plan",
    })
    query = plan_news_query(
        "FPT giải ngân tiền IPO hết chưa, mục tiêu doanh thu năm nay bao nhiêu?",
        context_as_of=NOW,
    )
    assert {document.id for document in retrieve_news(query, [disbursement, plan]).documents} == {
        "source", "plan",
    }
