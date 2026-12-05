from datetime import UTC, date, datetime

import pytest
from app.contexts.news.application.planner import infer_news_mode
from app.contexts.query.application.news_routing import dated_archived_article_requested
from app.contexts.query.application.query_plan import QueryTask
from app.contexts.query.application.query_recovery import (
    bind_catalog_period_comparison,
    bind_collector_close_lookup,
    bind_dated_market_refresh,
    bind_verified_balance_lookup,
    bind_literal_news_categories,
    independent_financial_news,
    recover_company_reply,
    recover_explicit_plan,
    recover_financial_equality,
    recover_literal_financial_plan,
    recover_literal_market_quote,
    recover_market_close_comparison,
    recover_market_dated_close,
    recover_market_news_close,
    recover_market_session_range,
    recover_named_news_plan,
    recover_revenue_choice,
    recover_saved_award_plan,
    restore_missing_lookup_metrics,
)

CONTEXT = {
    "calendar_anchor": "2026-11-12T21:05:00+00:00",
    "entities": [
        {"id": ticker, "ticker": ticker, "aliases": aliases, "services": services}
        for ticker, aliases, services in (
            ("HPG", ["Hòa Phát"], ["market", "news", "financial"]),
            ("FPT", ["FPT"], ["market", "news"]),
            ("SHS", ["SHS"], ["market", "financial"]),
            ("ACB", ["ACB"], ["financial"]),
            ("TCB", ["Techcombank"], ["market", "news"]),
            ("FRT", ["FPT Retail"], ["market"]),
            ("GAS", [], ["market"]),
            ("VND", [], ["market"]),
        )
    ],
}


@pytest.mark.parametrize("scope,phrase,label,code", [
    ("separate", "riêng", "tổng cộng tài sản", "270"),
    ("consolidated", "hợp nhất", "tổng nợ phải trả", "300"),
])
def test_pinned_balance_lookup_matches_report_date_scope_and_row(scope, phrase, label, code):
    context = {
        **CONTEXT,
        "selected_report": {"document_id": "verified-pdf", "ticker": "HPG", "scope": scope,
                            "metadata_status": "verified"},
        "documents": [{"id": "verified-pdf", "edition_end": "2025-06-30"}],
    }
    question = f"Trong báo cáo tài chính {phrase} của HPG tại ngày 30/06/2025, {label} (mã số {code}) là bao nhiêu?"
    plan = bind_verified_balance_lookup(question + " Dẫn trang và đơn vị.", context)
    assert plan is not None
    [task] = plan.tasks
    assert task.constraints.document_id == "verified-pdf"
    assert task.constraints.row_code == code and task.constraints.scope == scope
    assert str(task.time_scope.date) == "2025-06-30"
    assert bind_verified_balance_lookup(question.replace("30/06", "31/12"), context) is None
    assert bind_verified_balance_lookup(question.replace(code, "999"), context) is None
    assert bind_verified_balance_lookup(question + " So sánh với kỳ trước.", context) is None
    assert bind_verified_balance_lookup(question, {**context, "selected_report": None}) is None


@pytest.mark.parametrize("question,ticker,mixed", [
    ("Giá đóng cửa FPT phiên 04/12/2026 là bao nhiêu? Nêu ngày giao dịch và nguồn dữ liệu.", "FPT", False),
    ("SHS đóng cửa ở mức nào ngày 04/12/2026? Ghi đơn vị và nguồn dữ liệu.", "SHS", False),
    ("Giá đóng cửa SHS phiên 04/12/2026 là bao nhiêu đồng mỗi cổ phiếu? Nêu nguồn.", "SHS", False),
    ("Cho biết giá đóng cửa FPT phiên 04/12/2026 và giá một mặt bằng theo CafeF ngày 03/12/2026.", "FPT", True),
    ("Xếp hạng cổ phiếu giá đóng cửa cao hơn FPT phiên 04/12/2026.", None, False),
    ("Giá đóng cửa FPT phiên 04/12/2026 và SHS phiên 04/12/2026 là bao nhiêu?", None, False),
])
def test_collector_scope_requires_literal_single_stock_close(question, ticker, mixed):
    lookup = bind_collector_close_lookup(question, CONTEXT, mixed=mixed)
    if ticker is None:
        assert lookup is None
    else:
        assert lookup.entities[0].ticker == ticker
        assert lookup.time_scope.date == date(2026, 12, 4)


def test_explicit_dated_refresh_binds_both_issuers_and_not_the_provider():
    context = {**CONTEXT, "entities": [*CONTEXT["entities"], {
        "id": "SSI", "ticker": "SSI", "aliases": ["SSI"], "services": ["market"],
    }]}
    question = "Lấy từ SSI giá đóng cửa chưa điều chỉnh của FPT và HPG ngày 27/11/2026 và 30/11/2026."
    task = QueryTask(task_id="market_question", service="market", operation="query", interpreted_question=question)
    bound = bind_dated_market_refresh(task, context)
    assert bound.interpreted_question == question and bound.operation == "query"
    assert {entity.ticker for entity in bound.entities} == {"FPT", "HPG"}
    assert bound.metrics == ["price_bars.close"]
    assert (bound.time_scope.start, bound.time_scope.end) == (date(2026, 11, 27), date(2026, 11, 30))
    rewritten = bound.model_copy(update={"interpreted_question": "Kiểm tra giá đóng cửa FPT và SSI."})
    rebound = bind_dated_market_refresh(rewritten, context, question=question)
    assert {entity.ticker for entity in rebound.entities} == {"FPT", "HPG"}
    assert rebound.interpreted_question == rewritten.interpreted_question
    assert bind_dated_market_refresh(task.model_copy(update={
        "interpreted_question": "Lấy giá đóng cửa đã điều chỉnh của FPT ngày 30/11/2026",
    }), context).entities == []


INDEPENDENT_FINANCIAL_NEWS_QUESTION = (
    "Theo BCTC riêng HPG 6 tháng đầu 2025, doanh thu thuần cung cấp dịch vụ và giá vốn lần lượt bao nhiêu; "
    "tính biên lợi nhuận gộp trên doanh thu thuần. Tách riêng: chỉ trong kho tin đã lưu, "
    "tìm bài HPG ngày 08/04/2025 nói về phương án cổ tức, cho link gốc."
)


@pytest.mark.parametrize("question", [
    "Tìm bài toán định giá HPG ngày 08/04/2025 trong kho.",
    "Tìm bài cổ tức HPG đăng ngày 08/04/2025 trong kho và tìm thêm trên web.",
    "Đừng đọc bài viết về HPG đăng ngày 08/04/2025 trong kho.",
    "Đọc bài viết về HPG trong kho.",
])
def test_dated_archive_article_requires_an_affirmative_lookup_with_an_exact_date(question):
    assert not dated_archived_article_requested(question)


def test_independent_financial_news_keeps_semicolon_inside_financial_clause():
    financial, news = independent_financial_news(
        INDEPENDENT_FINANCIAL_NEWS_QUESTION, CONTEXT,
        as_of=datetime(2026, 11, 22, tzinfo=UTC), ticker=None,
    )
    assert financial.endswith("tính biên lợi nhuận gộp trên doanh thu thuần.")
    assert "08/04/2025" not in financial and "6 tháng" not in news.interpreted_question
    assert news.entities[0].ticker == "HPG"
    assert news.time_scope.date == date(2025, 4, 8)
    assert news.constraints.source_mode == "snapshot"


@pytest.mark.parametrize("question,extra", [
    (INDEPENDENT_FINANCIAL_NEWS_QUESTION, {"selected_report": {"id": "report-a"}}),
    (INDEPENDENT_FINANCIAL_NEWS_QUESTION.replace("BCTC riêng", "BCTC"), {}),
    (INDEPENDENT_FINANCIAL_NEWS_QUESTION.replace(" Tách riêng:", " Cho biết nợ vay ngắn hạn nữa. Tách riêng:"), {}),
    (INDEPENDENT_FINANCIAL_NEWS_QUESTION + " Dựa vào bài đó, giải thích biên lãi.", {}),
    (INDEPENDENT_FINANCIAL_NEWS_QUESTION + " Từ hai thông tin, rút ra nhận xét chung.", {}),
    (INDEPENDENT_FINANCIAL_NEWS_QUESTION + " Nêu nhận xét chung.", {}),
    (INDEPENDENT_FINANCIAL_NEWS_QUESTION + " Tìm thêm trên web.", {}),
    ("Giá đóng cửa HPG ngày 20/11/2026 là bao nhiêu? Chỉ xem kho tin đã lưu, tìm bài HPG ngày 08/04/2025.", {}),
    ("BCTC riêng HPG nửa đầu 2025 ghi gì?", {}),
])
def test_independent_financial_news_declines_linked_configured_or_other_flows(question, extra):
    assert independent_financial_news(
        question, {**CONTEXT, **extra}, as_of=datetime(2026, 11, 22, tzinfo=UTC), ticker=None,
    ) is None


@pytest.mark.parametrize("question", [
    "Bài HPG chỉ trong kho tin đã lưu thôi à? Tìm thêm trên web.",
    "Nếu không tìm thấy bài chỉ trong kho tin, tìm thêm trên web.",
])
def test_archive_mention_in_a_clause_does_not_override_explicit_web_search(question):
    assert infer_news_mode(question, assume_news=True) == "live"


SESSION_RANGE_QUESTION = (
    "Tính trung bình của (giá cao nhất − giá thấp nhất) ÷ giá mở cửa × 100 "
    "trong 7 phiên gần nhất của HPG, tính đến hết 20/11/2026. "
    "Cho biết đã tính đủ bao nhiêu phiên."
)
SESSION_RANGE_CONTEXT = {
    **CONTEXT,
    "calendar_anchor": "2026-11-22T05:00:00+00:00",
    "entities": [
        *CONTEXT["entities"],
        {"id": "AAV", "ticker": "AAV", "aliases": [], "services": ["market"]},
    ],
}


@pytest.mark.parametrize(
    "question,ticker,count,end",
    [
        (SESSION_RANGE_QUESTION, "HPG", 7, date(2026, 11, 20)),
        (SESSION_RANGE_QUESTION.replace("HPG", "AAV"), "AAV", 7, date(2026, 11, 20)),
        (
            SESSION_RANGE_QUESTION.replace("HPG", "hòa phát"),
            "HPG", 7, date(2026, 11, 20),
        ),
        (
            SESSION_RANGE_QUESTION.replace("HPG", "techcombank (TCB)"),
            "TCB", 7, date(2026, 11, 20),
        ),
        (
            SESSION_RANGE_QUESTION.replace("−", "-").replace("÷", "/").replace("×", "*")
            .replace("7 phiên", "5 phiên").replace("HPG", "AAV")
            .replace("20/11/2026", "2026-11-20"),
            "AAV", 5, date(2026, 11, 20),
        ),
        (
            SESSION_RANGE_QUESTION.replace("HPG", "hpg")
            .replace(", tính đến hết 20/11/2026", ""),
            "HPG", 7, None,
        ),
    ],
)
def test_literal_session_range_binds_formula_identity_and_actual_session_window(
    question, ticker, count, end,
):
    plan = recover_market_session_range(question, SESSION_RANGE_CONTEXT)

    assert plan is not None and plan.action == "execute"
    assert plan.original_question == question
    [task] = plan.tasks
    assert task.service == "market" and task.operation == "aggregate"
    assert task.aggregation == "mean"
    assert task.interpreted_question == question
    assert len(task.entities) == 1 and task.entities[0].ticker == ticker
    assert task.metrics == ["session_range_percent"]
    assert task.time_scope.kind == "rolling"
    assert task.time_scope.unit == "trading_sessions"
    assert task.time_scope.count == count
    assert task.time_scope.end == end
    assert task.time_scope.start is None and task.time_scope.date is None
    assert not task.time_scope.intervals
    assert not task.depends_on and not task.missing_fields
    assert not task.constraints.refresh


@pytest.mark.parametrize(
    "question",
    [
        SESSION_RANGE_QUESTION.replace("÷ giá mở cửa", "÷ giá đóng cửa"),
        SESSION_RANGE_QUESTION.replace("÷ giá mở cửa", "÷ giá thấp nhất"),
        SESSION_RANGE_QUESTION.replace("giá cao nhất − giá thấp nhất", "giá đóng cửa − giá mở cửa"),
        SESSION_RANGE_QUESTION.replace("× 100", "× 1000"),
        SESSION_RANGE_QUESTION.replace("× 100", ""),
        SESSION_RANGE_QUESTION.replace("trung bình", "tổng"),
        SESSION_RANGE_QUESTION.replace("7 phiên gần nhất", "7 ngày gần nhất"),
        SESSION_RANGE_QUESTION.replace("7 phiên", "0 phiên"),
        SESSION_RANGE_QUESTION.replace("7 phiên", "10001 phiên"),
        SESSION_RANGE_QUESTION.replace("HPG", "XYZ"),
        SESSION_RANGE_QUESTION.replace("HPG", "ACB"),
        SESSION_RANGE_QUESTION.replace("HPG", "gas"),
        SESSION_RANGE_QUESTION.replace("HPG", "HPG và FPT"),
        SESSION_RANGE_QUESTION.replace("HPG", "FPT Retail (FPT)"),
        SESSION_RANGE_QUESTION.replace("của HPG, ", ""),
        SESSION_RANGE_QUESTION.replace("20/11/2026", "31/02/2026"),
        SESSION_RANGE_QUESTION.replace("20/11/2026", "2026-13-20"),
        SESSION_RANGE_QUESTION.replace("20/11/2026", "20/11"),
        SESSION_RANGE_QUESTION.replace("20/11/2026", "19/11/2026 và 20/11/2026"),
        SESSION_RANGE_QUESTION.replace("tính đến hết 20/11/2026", "từ 16/11/2026 đến 20/11/2026"),
        SESSION_RANGE_QUESTION + " Tìm thêm tin mới về HPG.",
        SESSION_RANGE_QUESTION + " Và giá đóng cửa FPT ngày 20/11/2026 là bao nhiêu?",
        SESSION_RANGE_QUESTION + " Vì sao HPG biến động mạnh?",
        SESSION_RANGE_QUESTION + " Dự đoán giá ngày mai.",
        SESSION_RANGE_QUESTION + " Xem tài khoản của tôi còn bao nhiêu tiền.",
        SESSION_RANGE_QUESTION + " Dẫn nguồn và cho biết tổng tài sản HPG.",
        SESSION_RANGE_QUESTION.replace(
            "Cho biết đã tính đủ bao nhiêu phiên.",
            "Cho biết đã tính đủ bao nhiêu phiên và tổng khối lượng giao dịch.",
        ),
        "Tính ATR 7 phiên của HPG đến hết 20/11/2026.",
        "Tính (trung bình giá cao nhất − trung bình giá thấp nhất) ÷ trung bình giá mở cửa "
        "× 100 trong 7 phiên gần nhất của HPG, tính đến hết 20/11/2026.",
    ],
)
def test_literal_session_range_declines_changed_formula_ambiguous_scope_and_extra_requests(
    question,
):
    assert recover_market_session_range(question, SESSION_RANGE_CONTEXT) is None


def test_literal_session_range_does_not_override_selected_financial_report():
    context = {
        **SESSION_RANGE_CONTEXT,
        "selected_report": {"document_id": "hpg-report", "ticker": "HPG"},
    }

    assert recover_market_session_range(SESSION_RANGE_QUESTION, context) is None


@pytest.mark.parametrize(
    "question,ticker,earlier,later",
    [
        (
            "So sánh giá đóng cửa FPT ngày 13/11/2026 và 16/11/2026, "
            "chênh bao nhiêu đồng và bao nhiêu phần trăm?",
            "FPT", date(2026, 11, 13), date(2026, 11, 16),
        ),
        (
            "So sánh giá đóng cửa FPT ngày 16/11/2026 và 13/11/2026?",
            "FPT", date(2026, 11, 13), date(2026, 11, 16),
        ),
        (
            "Hãy so sánh giá đóng cửa của Hòa Phát trong hai phiên "
            "2026-11-10 và 2026-11-13, chênh lệch bao nhiêu đồng/cổ phiếu và phần trăm?",
            "HPG", date(2026, 11, 10), date(2026, 11, 13),
        ),
        (
            "Giúp tui so sánh giá đóng cửa mã FPT 2 phiên 13/11/2026 và ngày 16/11/2026 nha",
            "FPT", date(2026, 11, 13), date(2026, 11, 16),
        ),
        (
            "So sánh giá đóng cửa Techcombank (TCB) phiên 2026-11-13 và phiên 2026-11-16",
            "TCB", date(2026, 11, 13), date(2026, 11, 16),
        ),
    ],
)
def test_literal_close_comparison_binds_two_exact_sessions_in_chronological_order(
    question, ticker, earlier, later,
):
    plan = recover_market_close_comparison(question, CONTEXT)

    assert plan is not None and plan.action == "execute"
    assert plan.original_question == question
    [task] = plan.tasks
    assert task.service == "market" and task.operation == "return"
    assert task.interpreted_question == question
    assert task.metrics == ["price_bars.close"] and task.quote_kind == "daily_close"
    assert len(task.entities) == 1 and task.entities[0].ticker == ticker
    assert task.time_scope.kind == "comparison"
    assert [interval.date for interval in task.time_scope.intervals] == [earlier, later]
    assert not task.depends_on and not task.missing_fields
    assert not task.constraints.refresh


@pytest.mark.parametrize(
    "question",
    [
        "So sánh giá đóng cửa FPT ngày 13/11/2026 và 13/11/2026?",
        "So sánh giá đóng cửa FPT ngày 2026-11-13 và 13/11/2026?",
        "So sánh giá đóng cửa FPT ngày 31/02/2026 và 16/11/2026?",
        "So sánh giá đóng cửa FPT ngày 13/11/2026 và 2026-13-16?",
        "So sánh giá đóng cửa FPT ngày 13/11 và 16/11/2026?",
        "So sánh giá đóng cửa FPT từ 13/11/2026 đến 16/11/2026?",
        "So sánh giá đóng cửa FPT ngày 13/11/2026 và 16/11/2026 và 17/11/2026?",
        "So sánh giá FPT ngày 13/11/2026 và 16/11/2026?",
        "So sánh giá mở cửa FPT ngày 13/11/2026 và 16/11/2026?",
        "So sánh giá khớp FPT ngày 13/11/2026 và 16/11/2026?",
        "So sánh giá đóng cửa và mở cửa FPT ngày 13/11/2026 và 16/11/2026?",
        "So sánh giá đóng cửa FPT điều chỉnh ngày 13/11/2026 và 16/11/2026?",
        "So sánh giá đóng cửa FPT và HPG ngày 13/11/2026 và 16/11/2026?",
        "So sánh giá đóng cửa FPT Retail (FPT) ngày 13/11/2026 và 16/11/2026?",
        "So sánh giá đóng cửa gas ngày 13/11/2026 và 16/11/2026?",
        "So sánh giá đóng cửa XYZ ngày 13/11/2026 và 16/11/2026?",
        "So sánh giá đóng cửa ngày 13/11/2026 và 16/11/2026?",
        "So sánh giá đóng cửa FPT hôm qua và hôm nay?",
        "So sánh giá đóng cửa FPT ngày 13/11/2026 và 16/11/2026, vì sao giá giảm?",
        "So sánh giá đóng cửa FPT ngày 13/11/2026 và 16/11/2026. Dự đoán giá tuần tới.",
        "So sánh giá đóng cửa FPT ngày 13/11/2026 và 16/11/2026. "
        "Cho biết tổng tài sản HPG tại 30/06/2025.",
        "So sánh giá đóng cửa FPT ngày 13/11/2026 và 16/11/2026. "
        "Trình bày riêng và cho biết tổng tài sản HPG.",
        "So sánh giá đóng cửa FPT ngày 13/11/2026 và 16/11/2026. "
        "Dẫn nguồn và xem tài khoản của tôi còn bao nhiêu tiền.",
    ],
)
def test_literal_close_comparison_declines_invalid_dates_or_changed_and_extra_requests(question):
    assert recover_market_close_comparison(question, CONTEXT) is None


def test_literal_close_comparison_does_not_override_selected_report_context():
    question = "So sánh giá đóng cửa FPT ngày 13/11/2026 và 16/11/2026?"
    context = {**CONTEXT, "selected_report": {"document_id": "hpg-report", "ticker": "HPG"}}

    assert recover_market_close_comparison(question, context) is None


@pytest.mark.parametrize(
    "price,news,price_ticker,news_ticker,price_day,news_day,reverse",
    [
        (
            "Giá đóng cửa FPT ngày 17/11/2026 là bao nhiêu?",
            "Chỉ đọc kho tin đã lưu của HPG đăng đúng ngày 08/04/2025 về phương án cổ tức.",
            "FPT", "HPG", date(2026, 11, 17), date(2025, 4, 8), False,
        ),
        (
            "Cho mình giá đóng cửa Hòa Phát vào ngày 2026-11-17 bao nhiêu đồng?",
            "Chỉ dùng kho tin FPT xuất bản vào ngày 2025-04-08 về AI Factory.",
            "HPG", "FPT", date(2026, 11, 17), date(2025, 4, 8), True,
        ),
        (
            "Giá đóng cửa HPG phiên 13/11/2026?",
            "Chỉ xem kho tin HPG đăng ngày 09/04/2025 về cổ tức.",
            "HPG", "HPG", date(2026, 11, 13), date(2025, 4, 9), False,
        ),
    ],
)
def test_dated_close_and_archived_news_keep_independent_issuers_and_publication_dates(
    price, news, price_ticker, news_ticker, price_day, news_day, reverse,
):
    question = f"{news} {price}" if reverse else f"{price} {news}"

    plan = recover_market_news_close(
        question, CONTEXT, as_of=datetime(2026, 11, 21, tzinfo=UTC), default_news_mode="live",
    )

    assert plan is not None and plan.action == "execute"
    assert plan.original_question == question
    expected_services = ["news", "market"] if reverse else ["market", "news"]
    assert [task.service for task in plan.tasks] == expected_services
    assert len({task.task_id for task in plan.tasks}) == 2
    assert all(not task.depends_on and not task.missing_fields for task in plan.tasks)
    tasks = {task.service: task for task in plan.tasks}
    market, archived = tasks["market"], tasks["news"]
    assert market.interpreted_question == price
    assert market.entities[0].ticker == price_ticker
    assert market.metrics == ["price_bars.close"]
    assert market.operation == "quote" and market.quote_kind == "daily_close"
    assert market.time_scope.kind == "date" and market.time_scope.date == price_day
    assert not market.time_scope.intervals and not market.constraints.refresh
    assert archived.interpreted_question == news
    assert archived.entities[0].ticker == news_ticker
    assert archived.constraints.source_mode == "snapshot"
    assert archived.time_scope.kind == "date" and archived.time_scope.date == news_day


@pytest.mark.parametrize("separator", [" và ", ", "])
def test_market_news_recovery_splits_independent_domains_inside_one_sentence(separator):
    price = "Giá đóng cửa FPT ngày 17/11/2026 là bao nhiêu"
    news = "chỉ đọc kho tin HPG đăng đúng ngày 08/04/2025 về phương án cổ tức"

    plan = recover_market_news_close(
        price + separator + news, CONTEXT,
        as_of=datetime(2026, 11, 21, tzinfo=UTC), default_news_mode="live",
    )

    assert plan is not None and plan.services == ["market", "news"]
    assert [task.interpreted_question for task in plan.tasks] == [price, news]
    assert [task.time_scope.date for task in plan.tasks] == [date(2026, 11, 17), date(2025, 4, 8)]


def test_market_news_recovery_accepts_a_standalone_citation_instruction():
    question = (
        "Giá đóng cửa FPT ngày 17/11/2026 là bao nhiêu? "
        "Chỉ đọc kho tin HPG đăng đúng ngày 08/04/2025 về phương án cổ tức. Dẫn nguồn."
    )

    plan = recover_market_news_close(
        question, CONTEXT, as_of=datetime(2026, 11, 21, tzinfo=UTC), default_news_mode="live",
    )

    assert plan is not None and plan.services == ["market", "news"]


@pytest.mark.parametrize(
    "price",
    [
        "Giá FPT ngày 17/11/2026 là bao nhiêu?",
        "Giá mở cửa FPT ngày 17/11/2026 là bao nhiêu?",
        "Giá khớp gần nhất FPT ngày 17/11/2026 là bao nhiêu?",
        "Giá đóng cửa FPT hôm nay là bao nhiêu?",
        "Giá đóng cửa FPT ngày 31/02/2026 là bao nhiêu?",
        "Giá đóng cửa FPT từ 16/11/2026 đến 17/11/2026 là bao nhiêu?",
        "Giá đóng cửa FPT ngày 16/11/2026 và 17/11/2026 là bao nhiêu?",
        "So sánh giá đóng cửa FPT ngày 16/11/2026 với 17/11/2026.",
        "Giá đóng cửa FPT và HPG ngày 17/11/2026 là bao nhiêu?",
        "Giá đóng cửa FPT Retail (FPT) ngày 17/11/2026 là bao nhiêu?",
        "Giá đóng cửa XYZ ngày 17/11/2026 là bao nhiêu?",
        "Giá đóng cửa gas ngày 17/11/2026 là bao nhiêu?",
    ],
)
def test_market_news_recovery_declines_ambiguous_or_non_scalar_closing_requests(price):
    question = (
        price + " Chỉ đọc kho tin HPG đăng đúng ngày 08/04/2025 về phương án cổ tức."
    )

    assert recover_market_news_close(
        question, CONTEXT, as_of=datetime(2026, 11, 21, tzinfo=UTC), default_news_mode="live",
    ) is None


@pytest.mark.parametrize(
    "news",
    [
        "Tìm trên web tin HPG đăng đúng ngày 08/04/2025 về phương án cổ tức.",
        "Tin tức HPG đăng đúng ngày 08/04/2025 về phương án cổ tức.",
        "Chỉ đọc kho tin HPG mới nhất về phương án cổ tức.",
        "Chỉ đọc kho tin HPG trả cổ tức ngày 08/04/2025.",
        "Chỉ đọc kho tin HPG đăng đúng ngày 31/02/2025 về phương án cổ tức.",
        "Chỉ đọc kho tin HPG đăng từ ngày 08/04/2025 đến 09/04/2025 về phương án cổ tức.",
        "Chỉ đọc kho tin HPG đăng ngày 08/04/2025 và 09/04/2025 về phương án cổ tức.",
        "Chỉ đọc kho tin HPG đăng đúng ngày 08/04/2025, giải thích tác động đến giá FPT.",
        "Chỉ đọc kho tin HPG đăng đúng ngày 08/04/2025 và tài khoản của tôi nhận bao nhiêu cổ tức?",
    ],
)
def test_market_news_recovery_requires_an_independent_exact_archived_publication_day(news):
    question = "Giá đóng cửa FPT ngày 17/11/2026 là bao nhiêu? " + news

    assert recover_market_news_close(
        question, CONTEXT, as_of=datetime(2026, 11, 21, tzinfo=UTC), default_news_mode="live",
    ) is None


@pytest.mark.parametrize(
    "extra",
    [
        " Tổng tài sản HPG tại 30/06/2025 là bao nhiêu?",
        " Lấy thêm giá đóng cửa SHS ngày 17/11/2026.",
        " Đánh giá xem có nên mua không?",
        " Trình bày riêng và cho biết tổng tài sản HPG tại 30/06/2025.",
        " Trình bày ngắn gọn và dự đoán giá FPT tuần tới.",
        " Dẫn nguồn và kiểm tra tài khoản của tôi nhận được bao nhiêu cổ tức.",
        " Ghi ngày phiên và giải thích vì sao giá cổ phiếu giảm.",
    ],
)
def test_market_news_recovery_does_not_drop_a_third_user_requirement(extra):
    question = (
        "Giá đóng cửa FPT ngày 17/11/2026 là bao nhiêu? "
        "Chỉ đọc kho tin HPG đăng đúng ngày 08/04/2025 về phương án cổ tức." + extra
    )

    assert recover_market_news_close(
        question, CONTEXT, as_of=datetime(2026, 11, 21, tzinfo=UTC), default_news_mode="live",
    ) is None


def test_market_news_recovery_does_not_override_a_selected_financial_report():
    question = (
        "Giá đóng cửa FPT ngày 17/11/2026 là bao nhiêu? "
        "Chỉ đọc kho tin HPG đăng đúng ngày 08/04/2025 về phương án cổ tức."
    )
    context = {**CONTEXT, "selected_report": {"document_id": "report", "ticker": "HPG"}}

    assert recover_market_news_close(
        question, context, as_of=datetime(2026, 11, 21, tzinfo=UTC), default_news_mode="live",
    ) is None

PINNED_REPORT = {
    **CONTEXT,
    "selected_report": {
        "document_id": "report", "ticker": "HPG", "scope": "separate",
        "metadata_status": "verified",
        "report_period": {"kind": "duration", "start": "2025-01-01", "end": "2025-06-30"},
    },
    "metric_ambiguities": [{
        "field": "revenue_type", "document_id": "report", "entity_id": "HPG",
        "question": "Bạn muốn xem dòng doanh thu nào?",
        "candidates": [
            {"label": name, "value": name}
            for name in ("Doanh thu cung cấp dịch vụ", "Doanh thu thuần về cung cấp dịch vụ",
                         "Doanh thu hoạt động tài chính")
        ],
    }],
}


@pytest.mark.parametrize("question,metric,table,start", [
    ("Doanh thu hoạt động tài chính so với cùng kì năm trước như thế nào?",
     "Doanh thu hoạt động tài chính", "income_statement", "2025-01-01"),
    ("Doanh thu tài chính nửa đầu năm 2025 tăng hay giảm so với cùng kỳ năm trước?",
     "Doanh thu hoạt động tài chính", "income_statement", "2025-01-01"),
    ("Bản riêng HPG nửa đầu 2025 ghi nhận doanh thu từ hoạt động tài chính tăng hay giảm "
     "so với cùng kỳ? Cỡ bao nhiêu phần trăm?",
     "Doanh thu hoạt động tài chính", "income_statement", "2025-01-01"),
    ("Doanh thu thuần của Hòa Phát so với cùng kỳ năm trước ra sao? Dẫn hai ô.",
     "Doanh thu thuần về cung cấp dịch vụ", "income_statement", "2025-01-01"),
    ("Tiền thu lãi cho vay, cổ tức và lợi nhuận được chia so với cùng kỳ năm trước thế nào?",
     "Tiền thu lãi cho vay, cổ tức và lợi nhuận được chia", "cash_flow", "2025-01-01"),
    ("Tiền thực thu từ lãi cho vay, cổ tức và lợi nhuận được chia ở công ty mẹ HPG "
     "nửa đầu 2025 tăng bao nhiêu so với cùng kỳ?",
     "Tiền thu lãi cho vay, cổ tức và lợi nhuận được chia", "cash_flow", "2025-01-01"),
    ("Lợi nhuận sau thuế quý II/2025 tăng bao nhiêu so với cùng kỳ năm trước?",
     "lợi nhuận sau thuế", "income_statement", "2025-04-01"),
])
def test_selected_report_comparison_keeps_metric_table_and_periods(question, metric, table, start):
    plan = bind_catalog_period_comparison(question, PINNED_REPORT)
    assert plan.action == "execute"
    task, = plan.tasks
    assert task.metrics == [metric]
    assert task.constraints.table == table
    assert task.constraints.document_id == "report"
    assert str(task.time_scope.intervals[0].start) == start
    assert str(task.time_scope.intervals[1].start) == "2024" + start[4:]
    assert [str(interval.end) for interval in task.time_scope.intervals] == [
        "2025-06-30", "2024-06-30",
    ]


def test_selected_report_metric_reply_preserves_both_periods_and_comparison():
    original = "Doanh thu so với cùng kì năm trước như thế nào?"
    pending = bind_catalog_period_comparison(original, PINNED_REPORT)
    assert pending.clarification.fields == ["revenue_type"]
    resumed = recover_revenue_choice("doanh thu hoat dong tai chinh", pending, PINNED_REPORT)
    assert resumed.action == "execute"
    assert resumed.original_question == original
    assert resumed.tasks[0].metrics == ["Doanh thu hoạt động tài chính"]
    assert resumed.tasks[0].time_scope == pending.tasks[0].time_scope
    assert recover_revenue_choice("nào cũng được", pending, PINNED_REPORT) is None
    changed = {**PINNED_REPORT, "selected_report": {"document_id": "another-report"}}
    assert recover_revenue_choice("Doanh thu hoạt động tài chính", pending, changed) is None


@pytest.mark.parametrize("question", [
    "Báo cáo hợp nhất, doanh thu tài chính so với cùng kỳ năm trước?",
    "Doanh thu tài chính và tiền mặt so với cùng kỳ năm trước?",
    "Doanh thu tài chính so với cùng kỳ năm trước, vì sao thay đổi?",
    "Doanh thu tài chính quý II/2025 và quý I/2025 so với cùng kỳ năm trước?",
    "Doanh thu tài chính của SHS so với cùng kỳ năm trước?",
])
def test_selected_report_recovery_declines_conflicting_or_extra_requests(question):
    assert bind_catalog_period_comparison(question, PINNED_REPORT) is None


def test_automatic_comparison_reads_the_latest_matching_half_year_for_a_named_company():
    document = {
        "id": "bank-h1", "ticker": "ACB", "scope": "separate", "title": "Báo cáo riêng 6 tháng",
        "report_period": {"kind": "duration", "start": "2025-01-01", "end": "2025-06-30"},
    }
    other = {**document, "id": "bank-q3", "report_period": {
        "kind": "duration", "start": "2025-07-01", "end": "2025-09-30",
    }}
    context = {**CONTEXT, "documents": [document, other]}
    question = "Tiền lãi thuần của ACB giảm hay tăng so với nửa đầu năm trước?"
    task, = bind_catalog_period_comparison(question, context).tasks
    assert task.constraints.document_id == "bank-h1"
    assert task.metrics == ["Thu nhập lãi thuần"]
    assert [item.end.isoformat() for item in task.time_scope.intervals] == [
        "2025-06-30", "2024-06-30",
    ]
    assert task.field_provenance[0].source == "verified_catalog"
    assert bind_catalog_period_comparison(
        "Tiền lãi thuần của ACB nửa đầu 2026 giảm hay tăng so với cùng kỳ?", context,
    ) is None


def test_automatic_comparison_leaves_same_period_editions_ambiguous_until_scope_is_given():
    common = {"ticker": "HPG", "edition_end": "2025-06-30", "title": "6 tháng 2025"}
    context = {**CONTEXT, "documents": [
        {**common, "id": "parent", "scope": "separate"},
        {**common, "id": "group", "scope": "consolidated"},
    ]}
    question = "HPG nửa đầu 2025 doanh thu tài chính thế nào so với cùng kỳ?"
    assert bind_catalog_period_comparison(question, context) is None
    task, = bind_catalog_period_comparison("Bản riêng HPG nửa đầu 2025 doanh thu tài chính "
                                           "thay đổi thế nào so với cùng kỳ?", context).tasks
    assert task.constraints.document_id == "parent" and task.constraints.scope == "separate"


@pytest.mark.parametrize("question,ticker", [
    ("giá techcombank bao nhiêu bạn", "TCB"),
    ("Techcombank đang có giá bao nhiêu?", "TCB"),
    ("Giá của TECHCOMBANK mới nhất?", "TCB"),
    ("Giá mới nhất của Techcombank bao nhiêu, bạn ơi?", "TCB"),
    ("Giá Techcombank (TCB) bao nhiêu VND?", "TCB"),
    ("Cho tui giá Hòa Phát đi bạn", "HPG"),
    ("Giá cổ phiếu FPT Retail bao nhiêu?", "FRT"),
    ("Giá GAS gần nhất?", "GAS"),
    ("Giá cổ phiếu gas?", "GAS"),
    ("Giá cổ phiếu VND bao nhiêu VND?", "VND"),
])
def test_unqualified_price_uses_the_latest_daily_close_for_one_registered_company(question, ticker):
    plan = recover_literal_market_quote(question, CONTEXT)
    assert plan.original_question == question
    assert plan.action == "execute"
    task, = plan.tasks
    assert task.entities[0].ticker == ticker
    assert task.quote_kind == "daily_close"
    assert task.metrics == ["price_bars.close"]
    assert task.time_scope.kind == "latest_available"


@pytest.mark.parametrize("question", [
    "Giá gas mới nhất?", "Giá bao nhiêu VND?", "Giá FPT Telecom?",
    "Giá Techcombank (FPT) bao nhiêu?", "Giá ACB?", "Giá HPG và FPT?",
    "Giá tách con ban bao nhiêu?", "Giá TCB hiện tại bao nhiêu?",
    "Giá khớp TCB bao nhiêu?", "Giá mở cửa TCB bao nhiêu?",
    "Giá TCB ngày 13/11/2026?", "Giá TCB lúc 10:30?",
    "Giá mục tiêu của TCB?", "Giá TCB bao nhiêu và tin mới của TCB?",
    "Giá TCB bao nhiêu, tính bằng USD?", "Giá TCB vì sao tăng?",
])
def test_unqualified_price_does_not_override_a_more_specific_or_ambiguous_question(question):
    assert recover_literal_market_quote(question, CONTEXT) is None


def test_unqualified_price_does_not_override_a_selected_report():
    assert recover_literal_market_quote(
        "Giá TCB bao nhiêu?", {**CONTEXT, "selected_report": {"document_id": "report"}},
    ) is None


def test_exact_past_close_keeps_ticker_and_day_without_capturing_other_market_intents():
    clock = datetime(2026, 11, 22, 12, tzinfo=UTC)
    question = "Giá đóng cửa Hòa Phát (HPG) ngày 20/11/2026 là bao nhiêu?"
    [task] = recover_market_dated_close(question, CONTEXT, as_of=clock).tasks
    assert task.entities[0].ticker == "HPG"
    assert task.time_scope.date == date(2026, 11, 20)
    assert task.operation == "quote" and task.quote_kind == "daily_close"
    for unbound in (
        question.replace("20/11", "22/11"), question.replace("20/11", "31/11"),
        question.replace("HPG", "FPT"), question.replace("đóng cửa", "mở cửa"),
        question + " Và khối lượng thì sao?", question.replace("là bao nhiêu", "đã điều chỉnh là bao nhiêu"),
    ):
        assert recover_market_dated_close(unbound, CONTEXT, as_of=clock) is None


def test_recovers_three_independent_requests_without_losing_dates_or_saved_mode():
    plan, partial = recover_explicit_plan(
        "Cho mình giá đóng cửa HPG phiên 06/11/2026, hạng mục giải thưởng của FPT AI Factory "
        "theo tin trong kho, và tổng tài sản SHS tại 30/06/2025. "
        "Trình bày từng ý và dẫn nguồn tương ứng",
        CONTEXT,
    )
    assert not partial
    assert plan.services == ["market", "news", "financial"]
    market, news, financial = plan.tasks
    assert str(market.time_scope.date) == "2026-11-06"
    assert market.quote_kind == "daily_close"
    assert news.constraints.source_mode == "snapshot"
    assert news.operation == "verify"
    assert news.constraints.event == "fpt ai factory"
    assert news.constraints.topics == ["giải thưởng", "hạng mục"]
    assert "AI Factory" in news.interpreted_question
    assert financial.constraints.row_code == "270"
    assert str(financial.time_scope.date) == "2025-06-30"
    assert all(len(task.entities) == 1 for task in plan.tasks)


def test_recovery_does_not_substitute_latest_news_for_a_specific_unresolved_question():
    plan, partial = recover_explicit_plan(
        "Giá đóng cửa HPG là bao nhiêu? Tin trong kho nói FPT AI Factory đạt hạng mục nào?",
        CONTEXT,
    )
    assert partial
    assert plan.services == ["market"]


def test_explicit_news_category_survives_a_general_latest_plan():
    explicit, _ = recover_explicit_plan(
        "Trong kho tin đã lưu, FPT AI Factory được vinh danh ở hạng mục nào tại AI Awards 2026?",
        CONTEXT,
    )
    plan = explicit.model_copy(deep=True)
    task = plan.tasks[0]
    task.operation = "latest"
    task.constraints.event = None
    task.constraints.topics = []
    assert bind_literal_news_categories(plan, explicit) == {task.task_id}
    assert task.operation == "verify"
    assert task.constraints.event == "fpt ai factory"
    assert task.constraints.topics == ["giải thưởng", "hạng mục"]


def test_saved_award_short_form_remains_an_event_lookup():
    question = "Trong kho đã lưu, FPT AI Factory được vinh danh ở hạng mục nào?"
    plan = recover_saved_award_plan(question, CONTEXT)
    [task] = plan.tasks
    assert task.operation == "verify"
    assert task.constraints.source_mode == "snapshot"
    assert task.constraints.event == "fpt ai factory"
    assert task.constraints.topics == ["giải thưởng", "hạng mục"]
    assert recover_saved_award_plan(
        question + " HPG đóng cửa bao nhiêu ở phiên gần nhất?", CONTEXT,
    ) is None
    assert recover_saved_award_plan(question.replace("kho đã lưu", "các bài mới"), CONTEXT) is None


def test_named_news_plans_distinguish_live_project_search_from_timeline():
    gunma = "Tìm trên web tin mới về trung tâm đổi mới sáng tạo của FPT ở Gunma."
    timeline = "FPT AI Factory hợp tác với NVIDIA đã thay đổi thế nào từ công bố ban đầu?"
    [latest] = recover_named_news_plan(gunma, CONTEXT).tasks
    [history] = recover_named_news_plan(timeline, CONTEXT).tasks
    assert latest.operation == "latest" and latest.constraints.source_mode == "live"
    assert latest.constraints.event.endswith("FPT ở Gunma")
    assert history.operation == "evolution" and history.entities[0].ticker == "FPT"
    assert history.constraints.event == "FPT AI Factory hợp tác với NVIDIA"
    assert recover_named_news_plan(gunma + " Giá HPG đóng cửa bao nhiêu?", CONTEXT) is None


def test_saved_news_uses_publication_range_and_keeps_dividend_year_as_event():
    question = (
        "Chỉ đọc kho. Từ tháng 3 đến tháng 4/2025, FPT công bố mức cổ tức tiền mặt "
        "năm 2024 là bao nhiêu và dự kiến trả khi nào?"
    )
    plan = recover_named_news_plan(question, CONTEXT)
    [task] = plan.tasks
    assert task.operation == "evolution"
    assert task.constraints.source_mode == "snapshot"
    assert task.constraints.event.endswith("2024")
    assert task.time_scope.start.isoformat() == "2025-03-01"
    assert task.time_scope.end.isoformat() == "2025-04-30"
    assert recover_named_news_plan(question + " Cho biết giá đóng cửa HPG?", CONTEXT) is None


@pytest.mark.parametrize("question,ticker,event,mode", [
    ("Cổ tức tiền mặt của Techcombank cho năm 2024 là bao nhiêu và dự kiến trả ngày nào?",
     "TCB", "cổ tức tiền mặt năm 2024", "auto"),
    ("Cổ tức tiền mặt Techcombank cho năm 2024 là bao nhiêu, lịch trả ngày nào? Chỉ dùng kho.",
     "TCB", "cổ tức tiền mặt năm 2024", "snapshot"),
    ("ổ tức tiền mặt Techcombank cho năm 2024 là bao nhiêu, lịch trả ngày nào? Chỉ dùng kho",
     "TCB", "cổ tức tiền mặt năm 2024", "snapshot"),
    ("Cổ tức năm tài chính 2024 của TCB bao nhiêu, trả ngày nào? Chỉ đọc kho.",
     "TCB", "cổ tức năm 2024", "snapshot"),
    ("Cổ tức tiền mặt Techcombank năm 2024 bao nhiêu và dự kiến trả ngày nào?",
     "TCB", "cổ tức tiền mặt năm 2024", "auto"),
    ("Theo kho tin, Hòa Phát từng dự kiến hoàn thành Dung Quất 2 khi nào? "
     "Sau đó có công bố xác nhận hoàn thành chưa?", "HPG", "Dung Quất 2", "snapshot"),
    ("Chỉ dùng tin đã lưu, cho mình các mốc hợp tác FPT AI Factory với NVIDIA. "
     "Sau đó hỏi “So với lần xem trước có gì mới?”",
     "FPT", "FPT AI Factory với NVIDIA", "snapshot"),
])
def test_named_news_routes_complete_event_instead_of_splitting_subquestions(
    question, ticker, event, mode,
):
    plan = recover_named_news_plan(question, CONTEXT)
    [task] = plan.tasks
    assert plan.original_question == question
    assert task.service == "news" and task.operation == "evolution"
    assert task.time_scope.kind == "unspecified"
    assert not task.constraints.compare_previous and not task.depends_on
    assert task.entities[0].ticker == ticker
    assert task.constraints.event == event and task.constraints.source_mode == mode
    assert "Sau đó hỏi" not in task.interpreted_question


def test_named_news_does_not_hide_an_independent_question_or_specific_window():
    question = "Cổ tức tiền mặt năm 2024 của Techcombank là bao nhiêu và trả ngày nào?"
    assert recover_named_news_plan(question + " EPS của TCB là bao nhiêu?", CONTEXT) is None
    assert recover_named_news_plan(question + " Chỉ lấy tin hôm nay.", CONTEXT) is None
    assert recover_named_news_plan(
        "Cổ tức tiền mặt của TCB năm 2024 và năm 2023 khác nhau thế nào?", CONTEXT,
    ) is None


def test_topical_news_does_not_replace_explicit_business_unit_with_parent():
    question = "FPT Play có tin gì mới về iContent Awards?"
    [task] = recover_named_news_plan(question, CONTEXT).tasks
    assert task.entities[0].mention == "FPT Play"
    assert task.entities[0].ticker is None
    assert task.constraints.event == "iContent Awards"
    assert recover_named_news_plan(question.replace("Awards", "Awards hôm qua"), CONTEXT) is None


def test_topical_news_keeps_uncatalogued_names_and_partners():
    question = "PGBank có tin gì mới về hợp tác với IFC?"
    [task] = recover_named_news_plan(question, CONTEXT).tasks
    assert [entity.mention for entity in task.entities] == ["PGBank", "IFC"]
    question = "TCBS có tin gì mới về việc một thành viên rời hội đồng quản trị?"
    [task] = recover_named_news_plan(question, CONTEXT).tasks
    assert [entity.mention for entity in task.entities] == ["TCBS"]
    assert task.constraints.source_mode == "live"


def test_explicit_web_article_month_keeps_both_publication_bounds():
    question = (
        "Tìm trên web tin FPT đưa máy chủ NVIDIA DGX H100 đầu tiên về Việt Nam "
        "trong tháng 5/2024. FPT công bố ngày nào?"
    )
    [task] = recover_named_news_plan(question, CONTEXT).tasks
    assert task.constraints.source_mode == "live"
    assert task.time_scope.start.isoformat() == "2024-05-01"
    assert task.time_scope.end.isoformat() == "2024-05-31"
    assert task.entities[0].ticker == "FPT"
    assert recover_named_news_plan(question + " Giá HPG mở cửa bao nhiêu?", CONTEXT) is None


@pytest.mark.parametrize("question,subject,event,scope", [
    ("Theo tin đã lưu, MB định bán riêng lẻ bao nhiêu cổ phiếu và giá chào bán là bao nhiêu?",
     "MB", "bán riêng lẻ cổ phiếu", "latest_available"),
    ("Theo kho tin, VCCI kiến nghị giảm tỷ lệ tái chế điện thoại di động "
     "từ mức nào xuống mức nào?", "VCCI", "tỷ lệ tái chế điện thoại", "latest_available"),
    ("Theo kho tin, Techcombank bị phạt bao nhiêu vì khai sai thuế ngày 13/11/2026?",
     "Techcombank", "khai sai thuế", "date"),
    ("Theo kho tin từ 01/01/2023 đến 31/01/2023, FPT công bố việc nhập máy chủ "
     "NVIDIA DGX H100 đầu tiên ngày nào?", "FPT", "dgx h100", "date_range"),
    ("Theo tin đã lưu, Samsung Wallet và ShopeePay hợp tác gì, ở những thị trường nào?",
     "Samsung Wallet", "hợp tác", "latest_available"),
])
def test_saved_event_uses_literal_subject_and_preserves_explicit_boundary(
    question, subject, event, scope,
):
    [task] = recover_named_news_plan(question, CONTEXT).tasks
    assert task.entities[0].mention == subject
    assert task.constraints.source_mode == "saved"
    assert task.constraints.event == event
    assert task.time_scope.kind == scope
    assert recover_named_news_plan(question + " Giá HPG mở cửa bao nhiêu?", CONTEXT) is None


def test_explicit_derived_comparison_recovered_for_different_company_and_operand_order():
    plan, partial = recover_explicit_plan(
        "7. Trong báo cáo hợp nhất ACB tại 31/12/2025, lấy tổng tài sản trừ vốn chủ sở hữu, "
        "kiểm tra có bằng nợ phải trả không. Dẫn cả ba ô.”\nKết hợp nhiều chức năng",
        CONTEXT,
    )
    assert not partial
    task = plan.tasks[0]
    assert task.entities[0].ticker == "ACB"
    assert task.parameters.comparison == "equals"
    assert task.parameters.operands == ["tổng cộng tài sản", "vốn chủ sở hữu", "nợ phải trả"]
    assert task.constraints.scope == "consolidated"
    assert str(task.time_scope.date) == "2025-12-31"


def test_clarifies_a_missing_company_without_claiming_absent_data():
    plan, partial = recover_explicit_plan("Tổng tài sản ngày 30/06/2025 là bao nhiêu?", CONTEXT)
    assert not partial
    assert plan.action == "clarify"
    assert plan.clarification.fields == ["entity"]
    assert str(plan.tasks[0].time_scope.date) == "2025-06-30"


def test_a_price_source_format_clause_does_not_create_a_missing_task():
    plan, partial = recover_explicit_plan(
        "HPG đóng cửa bao nhiêu ở phiên gần nhất? Ghi ngày phiên và nguồn SSI.", CONTEXT,
    )
    assert not partial
    assert plan.services == ["market"]


def test_market_recovery_keeps_metric_and_operands_for_nonchronological_price_math():
    plan, partial = recover_explicit_plan(
        "Giá mở cửa HPG ngày 06/11/2026 trừ giá mở cửa ngày 12/11/2026. "
        "Chênh bao nhiêu đồng mỗi cổ phiếu? Dẫn cả hai phiên.",
        CONTEXT,
    )
    assert not partial
    [task] = plan.tasks
    assert task.operation == "calculate" and task.metrics == ["price_bars.open"]
    assert [str(item.date) for item in task.time_scope.intervals] == ["2026-11-06", "2026-11-12"]


def test_news_recovery_uses_the_explicit_live_window_without_relaxing_source_mode():
    plan, partial = recover_explicit_plan(
        "Tìm trên web xem FPT có tin gì mới trong 7 ngày qua. Dẫn link bài gốc và ngày đăng.",
        CONTEXT,
    )
    [task] = plan.tasks
    assert not partial
    assert task.constraints.source_mode == "live"
    assert task.time_scope.kind == "rolling" and task.time_scope.count == 7


def test_known_company_reply_resumes_the_saved_window_without_asking_the_model():
    pending, _ = recover_explicit_plan(
        "Khối lượng giao dịch trung bình 7 phiên kết thúc ngày 10/11/2026 là bao nhiêu?",
        CONTEXT,
    )
    assert pending.action == "clarify"
    assert recover_company_reply("FPT và HPG", pending, CONTEXT) is None
    plan = recover_company_reply("FPT.", pending, CONTEXT)
    assert plan.action == "execute"
    [task] = plan.tasks
    assert task.entities[0].ticker == "FPT"
    assert task.time_scope.count == 7 and str(task.time_scope.end) == "2026-11-10"


def test_financial_recovery_preserves_foreign_currency_table_and_exact_column():
    plan, partial = recover_explicit_plan(
        "Trong bảng rủi ro tiền tệ của báo cáo riêng ACB, tại 30/06/2025 dòng Tiền gửi của "
        "khách hàng ở riêng cột USD là bao nhiêu triệu đồng? Dẫn ô.",
        CONTEXT,
    )
    assert not partial
    [task] = plan.tasks
    assert task.metrics == ["tiền gửi của khách hàng"]
    assert task.constraints.table == "currency_risk"
    assert task.constraints.column == "USD"
    assert task.constraints.unit == "triệu đồng"


def test_report_narrative_keeps_the_full_question_and_only_binds_a_matching_cover():
    context = {**CONTEXT, "documents": [{
        "id": "hpg-first-half", "ticker": "HPG", "scope": "separate",
        "report_period": {"start": "2025-01-01", "end": "2025-06-30"},
    }]}
    question = (
        "Theo thuyết minh báo cáo riêng HPG 6 tháng đầu 2025, công ty đã trình bày giá trị "
        "hợp lý của bất động sản đầu tư tại 30/06/2025 chưa? Vì sao? Dẫn nguồn."
    )
    plan, partial = recover_explicit_plan(question, context)
    assert not partial
    [task] = plan.tasks
    assert task.operation == "narrative"
    assert task.interpreted_question == question
    assert task.constraints.document_id == "hpg-first-half"
    assert recover_explicit_plan(question.replace("30/06/2025", "31/12/2025"), context) == (
        None, False,
    )


def test_restores_a_dropped_financial_metric_only_for_same_company_and_day():
    explicit, _ = recover_explicit_plan("Tổng tài sản SHS tại 30/06/2025", CONTEXT)
    plan = explicit.model_copy(deep=True)
    task = plan.tasks[0]
    task.metrics = []
    task.constraints.table = None
    task.constraints.row_code = None
    other, _ = recover_explicit_plan("Tổng tài sản SHS tại 31/12/2025", CONTEXT)
    restore_missing_lookup_metrics(plan, other)
    assert not task.metrics
    restore_missing_lookup_metrics(plan, explicit)
    assert task.metrics == ["tổng cộng tài sản"]
    assert task.constraints.row_code == "270"


def test_partial_recovery_discloses_an_unsupported_independent_clause():
    plan, partial = recover_explicit_plan(
        "Giá đóng cửa Hòa Phát hôm nay là bao nhiêu? Liệt kê tất cả nguyên nhân biến động.",
        CONTEXT,
    )
    assert partial and plan.services == ["market"]
    assert str(plan.tasks[0].time_scope.date) == "2026-11-13"


def test_recovery_does_not_replace_an_intraday_or_complex_measure_with_close():
    for question in (
        "Giá đóng cửa và giá khớp hiện tại của HPG là bao nhiêu?",
        "So sánh giá đóng cửa FPT từ 06/11/2026 đến 11/11/2026.",
        "Giá đóng cửa và khối lượng giao dịch trung bình của HPG trong 10 phiên?",
        "Tổng tài sản và lợi nhuận ACB ngày 30/06/2025 là bao nhiêu?",
    ):
        assert recover_explicit_plan(question, CONTEXT) == (None, False)


def test_legacy_calculation_requires_equality_in_the_users_original_question():
    question = "Tại 30/06/2025, tổng tài sản HPG trừ nợ phải trả có bằng vốn chủ sở hữu không?"
    plan, _ = recover_explicit_plan(question, CONTEXT)
    task = plan.tasks[0]
    task.parameters.comparison = "none"
    task.parameters.operands = task.metrics[:2]
    plan.original_question = "Tại 30/06/2025, tổng tài sản HPG trừ nợ phải trả là bao nhiêu?"
    recover_financial_equality(plan)
    assert task.parameters.comparison == "none"
    plan.original_question = question
    recover_financial_equality(plan)
    assert task.parameters.comparison == "equals"


FINANCIAL_CONTEXT = {
    **CONTEXT,
    "entities": [
        *CONTEXT["entities"],
        {"id": "SAWACO", "ticker": "SAWACO", "aliases": [], "services": ["financial"]},
    ],
    "documents": [
        {"id": document_id, "ticker": ticker, "scope": "separate",
         "report_period": {"start": start, "end": end}}
        for document_id, ticker, start, end in (
            ("water", "SAWACO", "2025-07-01", "2025-09-30"),
            ("steel", "HPG", "2025-01-01", "2025-06-30"),
        )
    ],
}


@pytest.mark.parametrize(("question", "ticker", "code", "scope", "unit"), [
    ("Tổng tài sản của SHS là bao nhiêu?", "SHS", None, "unspecified", None),
    ("SHS tổng tài sản gần nhất bao nhiêu đồng?", "SHS", None, "unspecified", "đồng"),
    ("Cho biết tổng tài sản gần nhất của SHS?", "SHS", None, "unspecified", None),
    ("SHS có tổng tài sản bao nhiêu?", "SHS", None, "unspecified", None),
    ("Tổng nợ phải trả SHS bao nhiêu?", "SHS", None, "unspecified", None),
    ("Theo BCTC hợp nhất HPG, vốn chủ sở hữu mã 400 là bao nhiêu triệu đồng?",
     "HPG", "400", "consolidated", "triệu đồng"),
])
def test_undated_balance_lookup_selects_latest_verified_cell(question, ticker, code, scope, unit):
    plan = recover_literal_financial_plan(question, FINANCIAL_CONTEXT)

    assert plan.action == "execute"
    [task] = plan.tasks
    assert task.operation == "lookup" and task.time_scope.kind == "latest_available"
    assert task.entities[0].ticker == ticker and not task.missing_fields
    assert task.constraints.table == "statement_of_financial_position"
    assert task.constraints.row_code == code
    assert task.constraints.scope == scope and task.constraints.unit == unit


def test_undated_balance_lookup_uses_only_a_matching_selected_report():
    question = "Tổng tài sản SHS là bao nhiêu?"
    context = {
        **FINANCIAL_CONTEXT,
        "selected_report": {"ticker": "SHS", "document_id": "securities"},
    }
    [task] = recover_literal_financial_plan(question, context).tasks
    assert task.constraints.document_id == "securities"

    context["selected_report"] = {"ticker": "HPG", "document_id": "steel"}
    [task] = recover_literal_financial_plan(question, context).tasks
    assert task.constraints.document_id is None


def test_undated_balance_lookup_distinguishes_unrecognized_ticker_from_missing_company():
    question = "Tổng tài sản SHF là bao nhiêu?"
    [task] = recover_literal_financial_plan(question, FINANCIAL_CONTEXT).tasks
    [entity] = task.entities
    assert entity.mention == "SHF" and entity.ticker is None and entity.entity_id is None
    assert task.time_scope.kind == "latest_available" and not task.missing_fields
    assert recover_literal_financial_plan(
        "Tổng tài sản là bao nhiêu?", FINANCIAL_CONTEXT,
    ) is None


@pytest.mark.parametrize("question", [
    "Tổng tài sản SHS năm 2025 là bao nhiêu?",
    "Tổng tài sản SHS quý gần nhất là bao nhiêu?",
    "Tổng tài sản SHS đầu kỳ là bao nhiêu?",
    "Tổng tài sản SHS tại 30/06/2025 là bao nhiêu?",
    "Tổng tài sản SHS mã 300 là bao nhiêu?",
    "Còn tổng tài sản thì sao?",
    "Tổng tài sản SHS trừ nợ phải trả là bao nhiêu?",
    "Tổng tài sản SHS là bao nhiêu và giá đóng cửa HPG hôm nay?",
])
def test_default_balance_date_does_not_override_another_request(question):
    plan = recover_literal_financial_plan(question, FINANCIAL_CONTEXT)

    assert plan is None or all(task.time_scope.kind != "latest_available" for task in plan.tasks)


def test_literal_statement_lookup_keeps_both_periods_with_same_end():
    question = ("Lợi nhuận sau thuế của SAWACO trong riêng quý III/2025 và lũy kế chín tháng "
                "đầu năm 2025 lần lượt là bao nhiêu? Ghi rõ hai kỳ và dẫn cả hai ô.")
    [task] = recover_literal_financial_plan(question, FINANCIAL_CONTEXT).tasks
    assert task.operation == "compare" and task.constraints.scope == "unspecified"
    assert task.constraints.table == "income_statement"
    assert task.metrics == ["lợi nhuận sau thuế"]
    assert [(str(p.start), str(p.end)) for p in task.time_scope.intervals] == [
        ("2025-07-01", "2025-09-30"), ("2025-01-01", "2025-09-30"),
    ]
    assert task.interpreted_question == question
    [quarter] = recover_literal_financial_plan(
        "Lợi nhuận sau thuế theo báo cáo riêng quý III/2025 của SAWACO là bao nhiêu đồng?",
        FINANCIAL_CONTEXT,
    ).tasks
    assert quarter.constraints.scope == "separate"
    assert str(quarter.time_scope.start) == "2025-07-01"


def test_literal_statement_lookup_keeps_date_row_table_and_column():
    question = ("Chi phí quản lý doanh nghiệp của HPG trong báo cáo riêng sáu tháng đầu "
                "năm 2025 là bao nhiêu đồng? Lấy dòng mã 26, cột Kỳ này.")
    [task] = recover_literal_financial_plan(question, FINANCIAL_CONTEXT).tasks
    assert str(task.time_scope.start) == "2025-01-01"
    assert str(task.time_scope.end) == "2025-06-30"
    assert task.constraints.row_code == "26"
    assert task.constraints.column == "Kỳ này"
    assert task.constraints.table == "income_statement"
    assert task.constraints.scope == "separate"
    for different_request in (
        question.replace("mã 26", "mã 27"),
        question.replace("cột Kỳ này", "cột Lũy kế"),
        question.replace("báo cáo riêng", "báo cáo lưu chuyển tiền tệ"),
        question.replace(
            "Chi phí quản lý doanh nghiệp", "Chi phí quản lý doanh nghiệp và doanh thu",
        ),
        question.replace("là bao nhiêu đồng?", "chiếm bao nhiêu phần trăm doanh thu?"),
    ):
        assert recover_literal_financial_plan(different_request, FINANCIAL_CONTEXT) is None


def test_literal_instant_uses_the_stated_day_and_requested_unit():
    question = ("Theo báo cáo tình hình tài chính riêng của ACB, chứng khoán đầu tư giữ đến "
                "ngày đáo hạn tại ngày 3 tháng 6 năm 2025 là bao nhiêu triệu đồng? "
                "Dẫn đúng ô nguồn.")
    [task] = recover_literal_financial_plan(question, FINANCIAL_CONTEXT).tasks
    assert str(task.time_scope.date) == "2025-06-03"
    assert task.constraints.unit == "triệu đồng"
    assert task.constraints.table == "statement_of_financial_position"
    assert task.constraints.scope == "separate"
    assert recover_literal_financial_plan(
        question.replace("3 tháng 6", "31 tháng 6"), FINANCIAL_CONTEXT,
    ) is None


def test_literal_disclosure_does_not_treat_an_account_as_a_balance_request():
    question = (
        "Theo thuyết minh báo cáo riêng quý III/2025 của SAWACO, khi đánh giá lại các khoản "
        "mục tiền tệ có gốc ngoại tệ cuối kỳ, công ty dùng tỷ giá nào cho tài sản, tiền gửi "
        "ngoại tệ và nợ phải trả? Dẫn đoạn nguồn"
    )
    [task] = recover_literal_financial_plan(question, FINANCIAL_CONTEXT).tasks
    assert task.operation == "narrative" and task.constraints.document_id == "water"
    assert task.interpreted_question == question
    assert recover_literal_financial_plan(
        question.replace("III/2025", "II/2025"), FINANCIAL_CONTEXT,
    ) is None
    assert recover_literal_financial_plan(
        question + ". Và giá đóng cửa HPG là bao nhiêu?", FINANCIAL_CONTEXT,
    ) is None


def test_cross_statement_interest_keeps_the_individual_source_tables():
    question = (
        "Trong báo cáo riêng HPG sáu tháng đầu năm 2025, chi phí lãi vay trên báo cáo "
        "kết quả kinh doanh và tiền lãi vay đã trả trên báo cáo lưu chuyển tiền tệ lần lượt "
        "là bao nhiêu? Dẫn từng ô và giữ dấu theo bảng"
    )
    plan = recover_literal_financial_plan(question, FINANCIAL_CONTEXT)
    assert [task.constraints.table for task in plan.tasks] == ["income_statement", "cash_flow"]
    assert [task.metrics for task in plan.tasks] == [["chi phí lãi vay"], ["tiền lãi vay đã trả"]]
    assert {str(task.time_scope.start) for task in plan.tasks} == {"2025-01-01"}
    assert {str(task.time_scope.end) for task in plan.tasks} == {"2025-06-30"}
    assert {task.constraints.scope for task in plan.tasks} == {"separate"}
    assert recover_literal_financial_plan(
        question + ". Giá đóng cửa HPG là bao nhiêu?", FINANCIAL_CONTEXT,
    ) is None


def test_same_period_subtraction_preserves_order_and_the_table_unit():
    question = (
        "Lấy thu nhập lãi thuần của ACB sáu tháng đầu năm 2025 trừ cùng kỳ 2024. "
        "Cho mình hai số gốc, chênh lệch có dấu và đơn vị của bảng"
    )
    [task] = recover_literal_financial_plan(question, FINANCIAL_CONTEXT).tasks
    assert task.operation == "calculate"
    assert task.constraints.unit is None
    assert task.parameters.operands == ["2025-06-30", "2024-06-30"]
    assert [(str(period.start), str(period.end)) for period in task.time_scope.intervals] == [
        ("2025-01-01", "2025-06-30"), ("2024-01-01", "2024-06-30"),
    ]
    assert recover_literal_financial_plan(
        question.replace("đơn vị của bảng", "đổi sang tỷ đồng"), FINANCIAL_CONTEXT,
    ) is None
