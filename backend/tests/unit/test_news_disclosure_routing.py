"""Literal corporate report scope survives planner rewrites."""

from datetime import UTC, datetime

from app.contexts.news.application.planner import (
    requires_market,
    requires_news,
    resolve_news_mode,
    resolve_tickers,
)
from app.contexts.query.application.news_routing import bounded_news_plan, ground_disclosure_plan
from app.contexts.query.application.query_plan import QueryPlan

AS_OF = datetime(2026, 11, 30, 13, 0, tzinfo=UTC)


def test_news_ownership_does_not_match_partial_market_indicator():
    question = "Thiên Long với Kokuyo đã giao dịch xong, Kokuyo nắm gián tiếp bao nhiêu phần trăm?"
    assert requires_news(question)
    assert not requires_market(question)
    assert resolve_tickers(question, user_query=True) == ["TLG"]
    assert requires_market("Cho xem P/B của TLG")
    assert not requires_news("Vốn chủ sở hữu năm 2025 trong BCTC của TLG là bao nhiêu?")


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


def test_explicit_saved_only_news_boundary_overrides_live_preference():
    question = "Chỉ xem kho tin đã lưu. Cổ tức VNM được trả ngày nào?"
    assert resolve_news_mode(question, requested_mode="live") == "snapshot"
    plan = bounded_news_plan(question, {"source_mode": "live"}, as_of=AS_OF, default_mode="live")
    assert plan and plan.tasks[0].constraints.source_mode == "snapshot"
