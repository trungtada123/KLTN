"""Literal corporate report scope survives planner rewrites."""

from datetime import UTC, datetime, timedelta

import pytest

from app.contexts.news.application.planner import (
    requires_market,
    requires_news,
    resolve_news_mode,
    resolve_tickers,
)
from app.contexts.query.application.domain_requests import news_request_from_task
from app.contexts.query.application.news_routing import (
    bounded_news_plan,
    ground_disclosure_plan,
    mixed_publisher_news_clause,
    should_ground_news_request,
)
from app.contexts.query.application.query_plan import QueryPlan, QueryTask

AS_OF = datetime(2026, 11, 30, 13, 0, tzinfo=UTC)


def test_dated_publisher_lookup_uses_original_source_without_model_plan():
    question = "Theo bài CafeF ngày 29/11/2026, FPT mở văn phòng mới ở đâu? Dẫn bài gốc."
    plan = bounded_news_plan(question, {}, as_of=AS_OF, default_mode="live")
    assert plan is not None
    [task] = plan.tasks
    request = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    assert task.service == "news" and [entity.ticker for entity in task.entities] == ["FPT"]
    assert request.source_ids == ("cafef",) and request.requested_day.isoformat() == "2026-11-29"
    assert bounded_news_plan(
        "Theo CafeF ngày 29/11/2026, giá đóng cửa FPT là bao nhiêu?",
        {}, as_of=AS_OF, default_mode="live",
    ) is None
    amount_question = "Theo bài Vietstock ngày 29/11/2026, FPT đã mua lại mặt bằng với giá bao nhiêu? Dẫn bài gốc."
    amount = bounded_news_plan(amount_question, {}, as_of=AS_OF, default_mode="live")
    assert amount is not None and amount.tasks[0].service == "news"
    assert bounded_news_plan(
        "Theo Vietstock ngày 29/11/2026, sau khi FPT mua lại mặt bằng với giá bao nhiêu, "
        "cho biết giá đóng cửa cổ phiếu FPT.",
        {}, as_of=AS_OF, default_mode="live",
    ) is None


def test_publisher_survives_a_mixed_plan_that_omits_it_from_the_news_rewrite():
    task = QueryTask(
        task_id="news", service="news", operation="latest",
        interpreted_question="FPT mở văn phòng mới ở đâu và khi nào?",
        time_scope={"kind": "date", "date": "2026-11-29"},
    )
    original = (
        "Cho biết giá đóng cửa MBB phiên 27/11/2026 và theo CafeF ngày 29/11/2026, "
        "FPT mở văn phòng mới ở đâu và khi nào? Dẫn riêng nguồn giá và bài gốc."
    )
    clause = mixed_publisher_news_clause(original, task)
    assert clause == "theo CafeF ngày 29/11/2026, FPT mở văn phòng mới ở đâu và khi nào?"
    request = news_request_from_task(task, as_of=AS_OF, literal_question=clause)
    assert request.source_ids == ("cafef",) and request.requested_day.isoformat() == "2026-11-29"
    assert mixed_publisher_news_clause(original.replace("29/11", "28/11"), task) is None
    assert mixed_publisher_news_clause(
        "Theo CafeF ngày 29/11/2026, giá đóng cửa MBB là bao nhiêu? Và FPT mở văn phòng ở đâu?", task,
    ) is None


def test_generic_query_operation_keeps_saved_dividend_history_on_the_news_path():
    question = (
        "Chỉ đọc kho tin đã lưu. Hồi Hòa Phát đổi cổ tức 2024, phương án lúc đầu, "
        "phương án cuối và ngày giao dịch cổ phiếu là gì?"
    )
    literal = bounded_news_plan(question, {}, as_of=AS_OF, default_mode="live")
    assert literal is not None
    payload = literal.model_dump(mode="json")
    payload["tasks"][0]["operation"] = "query"

    grounded = ground_disclosure_plan(QueryPlan.model_validate(payload), literal)
    request = news_request_from_task(grounded.tasks[0], as_of=AS_OF, literal_question=question)

    assert request.mode == "snapshot"
    assert request.tickers == ["HPG"]
    assert request.window_start < datetime(2025, 4, 1, tzinfo=UTC)


@pytest.mark.parametrize(("question", "ticker"), [
    (
        "Theo tin đã lưu, hồi công bố nhà máy AI với NVIDIA thì FPT dự kiến đầu tư bao nhiêu? "
        "Họ hẹn cung cấp dịch vụ từ tháng nào? Hai bài đó nêu doanh thu thực tế chưa?",
        "FPT",
    ),
    (
        "Chỉ xem kho tin đã lưu. Hồi tháng 8/2025 Hòa Phát nói Dung Quất 2 đã sẵn sàng. "
        "Lúc đó toàn dự án đã xong chưa? Sau đó công ty xác nhận hoàn thành vào lúc nào?",
        "HPG",
    ),
])
def test_saved_project_stages_share_one_search_without_defaulting_to_recent_news(question, ticker):
    context = {"entities": [{"ticker": "HPG", "aliases": ["Hòa Phát"]}]}
    literal = bounded_news_plan(question, context, as_of=AS_OF, default_mode="live")
    assert literal and should_ground_news_request(question)
    plan = QueryPlan.model_validate({"original_question": question, "action": "execute", "tasks": [
        {"task_id": f"part{index}", "service": "news", "operation": "latest",
         "interpreted_question": "Tìm tin gần đây",
         "time_scope": {"kind": "rolling", "count": 7, "unit": "calendar_days"},
         "entities": [{"mention": ticker, "ticker": ticker}], "constraints": {"source_mode": "live"}}
        for index in range(2)
    ]})
    [task] = ground_disclosure_plan(plan, literal).tasks
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    assert query.mode == "snapshot"
    assert query.window_start < AS_OF - timedelta(days=365)
    assert query.question == question
    assert query.search_focus.event_anchors
    mixed = plan.model_copy(update={"tasks": [*plan.tasks, plan.tasks[0].model_copy(update={"service": "market"})]})
    assert ground_disclosure_plan(mixed, literal) is mixed


def test_news_ownership_does_not_match_partial_market_indicator():
    question = "Thiên Long với Kokuyo đã giao dịch xong, Kokuyo nắm gián tiếp bao nhiêu phần trăm?"
    assert requires_news(question)
    assert not requires_market(question)
    assert resolve_tickers(question, user_query=True) == ["TLG"]
    assert requires_market("Cho xem P/B của TLG")
    assert not requires_news("Vốn chủ sở hữu năm 2025 trong BCTC của TLG là bao nhiêu?")


@pytest.mark.parametrize(("question", "issuer"), [
    (
        "Vụ cổ tức tiền mặt 2024 của Techcombank, chốt danh sách hôm nào, hẹn trả hôm nào? "
        "Kho tin có bài nào xác nhận đã trả tiền chưa?",
        "TCB",
    ),
    (
        "Theo tin đã lưu, PNJ đã bán xong vốn ở An Tín hay mới duyệt chủ trương? "
        "Nếu làm theo phương án thì bán bao nhiêu phần trăm?",
        "PNJ",
    ),
    (
        "Trong kho tin đã lưu, Kokuyo thực sự đã nắm gián tiếp bao nhiêu phần trăm Thiên Long? "
        "Con số hơn 65% chỉ đạt được nếu có thêm chuyện gì?",
        "TLG",
    ),
    (
        "Theo kho tin, BSR nâng mục tiêu lợi nhuận sau thuế hợp nhất năm 2026 từ bao nhiêu lên bao nhiêu? "
        "Con số mới là mục tiêu hay kết quả đã đạt?",
        "BSR",
    ),
    (
        "Theo tin đã lưu, FPT đã bán xong vốn tại một công ty con hay mới thông qua chủ trương?",
        "FPT",
    ),
])
@pytest.mark.parametrize("condition_operation", ["narrative", "impact"])
def test_archived_disclosure_grounding_drops_generated_recent_windows(
    question, issuer, condition_operation,
):
    literal = bounded_news_plan(question, {}, as_of=AS_OF, default_mode="live")
    assert literal and should_ground_news_request(question) and not requires_market(question)
    plan = QueryPlan.model_validate({
        "original_question": question, "action": "execute", "tasks": [
            {
                "task_id": f"part{n}", "service": "news",
                "operation": condition_operation if n and issuer == "TLG" else "latest",
                "interpreted_question": "Tìm tin doanh nghiệp gần đây",
                "time_scope": {"kind": "rolling", "count": 7, "unit": "calendar_days"},
                "entities": [{"mention": issuer, "ticker": issuer}],
                "constraints": {"source_mode": source},
            }
            for n, source in enumerate(("live", "saved"))
        ],
    })
    [task] = ground_disclosure_plan(plan, literal).tasks
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    assert query.question == question
    assert query.tickers == [issuer]
    assert query.mode == "snapshot"
    assert query.window_start <= AS_OF - timedelta(days=366)


def test_archived_disclosure_grounding_keeps_explicit_publication_day():
    question = (
        "Chỉ xem kho tin đã lưu. Bài đăng ngày 07/11/2026 nói BSR nâng mục tiêu lợi nhuận sau thuế "
        "từ bao nhiêu lên bao nhiêu?"
    )
    literal = bounded_news_plan(question, {}, as_of=AS_OF, default_mode="live")
    assert literal
    query = news_request_from_task(literal.tasks[0], as_of=AS_OF, literal_question=question)
    assert query.explicit_window and query.window_basis == "publication"
    assert query.window_start == datetime(2026, 11, 6, 17, tzinfo=UTC)
    assert query.window_end == datetime(2026, 11, 7, 17, tzinfo=UTC)


def test_explicit_latest_business_digest_can_run_when_the_model_is_unavailable():
    question = (
        "FPT có tin kinh doanh gì đáng chú ý trong 48 giờ qua? Tìm thêm trên web, "
        "ghi ngày đăng và dẫn link từng bài. Nếu không cập nhật được, nói rõ phần nào đã kiểm được."
    )
    plan = bounded_news_plan(question, {}, as_of=AS_OF, default_mode="live")
    assert plan is not None
    [task] = plan.tasks
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    assert query.mode == "live" and query.tickers == ["FPT"]
    assert query.window_start == AS_OF - timedelta(hours=48)
    assert query.window_end == AS_OF


def test_saved_insider_trade_accepts_an_explicit_symbol_outside_the_market_catalog():
    question = (
        "Tìm trong kho tin đã lưu. Người nhà giám đốc mua bao nhiêu cổ phiếu ZZZ? "
        "Giao dịch kết thúc ngày nào và tỷ lệ sở hữu mới là bao nhiêu?"
    )
    plan = bounded_news_plan(question, {}, as_of=AS_OF, default_mode="live")
    assert plan
    [entity] = plan.tasks[0].entities
    assert entity.ticker == "ZZZ" and entity.entity_id is None
    assert plan.tasks[0].constraints.source_mode == "snapshot"
    assert not bounded_news_plan(
        "Giá đóng cửa cổ phiếu ZZZ hôm nay bao nhiêu?", {}, as_of=AS_OF, default_mode="live",
    )


def test_brand_valuation_in_archive_is_news_and_keeps_a_separate_price_request():
    question = "Chỉ đọc kho tin. Thương hiệu ACB được định giá bao nhiêu?"
    assert not requires_market(question)
    assert bounded_news_plan(question, {}, as_of=AS_OF, default_mode="live")
    assert requires_market(question + " Giá đóng cửa ACB hôm nay là bao nhiêu?")


def test_model_split_dividend_lookup_preserves_event_not_typed_publication_month():
    question = (
        "Đợt Vinamilk hẹn trả cổ tức cuối tháng 11/2026, mỗi cổ được mấy đồng, hẹn ngày nào? "
        "Tui thấy có chỗ ghi 4.350 đồng, số đó có phải của đợt này không?"
    )
    plan = QueryPlan.model_validate({
        "action": "execute",
        "original_question": question,
        "tasks": [
            {
                "task_id": "rate", "service": "news", "operation": "latest",
                "interpreted_question": "Cổ tức mỗi cổ phiếu của VNM vào cuối tháng 11",
                "entities": [{"mention": "VNM", "ticker": "VNM"}],
                "time_scope": {"kind": "date_range", "start": "2026-11-01", "end": "2026-11-30"},
            },
            {
                "task_id": "check", "service": "news", "operation": "verify",
                "interpreted_question": "Cổ tức này có phải 4.350 đồng mỗi cổ phiếu?",
                "entities": [{"mention": "VNM", "ticker": "VNM"}],
                "depends_on": ["rate"], "unverified_hints": ["4.350 đồng"],
            },
        ],
    })
    literal = bounded_news_plan(
        question, {"snapshot_id": "saved"}, as_of=AS_OF, default_mode="live",
    )
    assert literal
    corrected = ground_disclosure_plan(plan, literal)
    [task] = corrected.tasks
    assert task.interpreted_question == question
    assert task.constraints.source_mode == "snapshot"
    assert task.time_scope.kind == "unspecified"
    assert task.depends_on == []
    restored = QueryPlan.model_validate_json(corrected.model_dump_json())
    assert restored.tasks[0].time_scope == task.time_scope


def test_explicit_saved_month_is_preserved_without_invented_appointment_topics():
    question = "Theo tin ORS trong kho tháng 11/2026, ai được giao làm quyền tổng giám đốc?"
    plan = QueryPlan.model_validate({
        "action": "execute",
        "original_question": question,
        "tasks": [{
            "task_id": "people", "service": "news", "operation": "latest",
            "interpreted_question": "Ai được giao làm quyền tổng giám đốc?",
            "entities": [{"mention": "ORS", "ticker": "ORS"}],
            "constraints": {"topics": ["nhân sự", "ban điều hành"]},
            "time_scope": {"kind": "date_range", "start": "2026-11-01", "end": "2026-11-30"},
        }],
    })
    literal = bounded_news_plan(question, {}, as_of=AS_OF, default_mode="live")
    assert literal
    corrected = ground_disclosure_plan(plan, literal)
    [task] = corrected.tasks
    assert task.time_scope == plan.tasks[0].time_scope
    assert task.constraints.source_mode == "snapshot"
    assert task.constraints.topics == []


def test_news_fallback_declines_mixed_and_private_questions():
    for question in (
        "Tin của FPT và giá đóng cửa TLG hôm nay ra sao?",
        "Cổ tức VNM trả ngày nào và doanh thu trên BCTC là bao nhiêu?",
        "Tìm tin trả cổ tức của VNM và cho biết tài khoản tôi nhận bao nhiêu",
    ):
        assert bounded_news_plan(question, {}, as_of=AS_OF, default_mode="live") is None


def test_dividend_future_payment_and_publication_date_keep_different_scopes():
    as_of = datetime(2026, 11, 16, 13, tzinfo=UTC)
    for question, expected in (
        ("Cổ tức VNM dự kiến trả ngày 26/11/2026, mỗi cổ bao nhiêu?", "unspecified"),
        (
            "Bài đăng ngày 07/11/2026 nói lịch thanh toán cổ tức VNM thế nào?",
            "date",
        ),
    ):
        plan = bounded_news_plan(question, {}, as_of=as_of, default_mode="snapshot")
        assert plan and plan.tasks[0].time_scope.kind == expected
        restored = QueryPlan.model_validate_json(plan.model_dump_json())
        request = news_request_from_task(restored.tasks[0], as_of=as_of, literal_question=question)
        assert request.explicit_window is (expected == "date")
        assert request.window_basis == ("publication" if expected == "date" else "activity")


def test_explicit_saved_only_news_boundary_overrides_live_preference():
    question = "Chỉ xem kho tin đã lưu. Cổ tức VNM được trả ngày nào?"
    assert resolve_news_mode(question, requested_mode="live") == "snapshot"
    plan = bounded_news_plan(question, {"source_mode": "live"}, as_of=AS_OF, default_mode="live")
    assert plan and plan.tasks[0].constraints.source_mode == "snapshot"
