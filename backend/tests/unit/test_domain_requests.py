"""Typed handoff controls; simulated requests, not live News/PDF accuracy."""

from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.planner import query_news_focus
from app.contexts.news.application.research_intent import query_news_intent
from app.contexts.query.application.domain_requests import (
    financial_question_from_task,
    news_request_from_task,
)
from app.contexts.query.application.query_plan import QueryTask

NOW = datetime(2026, 2, 1, tzinfo=UTC)


def task(service="news", **updates):
    data = dict(
        task_id="t",
        service=service,
        operation="latest",
        interpreted_question="Tin mới AAA",
        entities=[{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}],
        constraints={"source_mode": "saved"},
    )
    data.update(updates)
    return QueryTask.model_validate(data)


def test_live_dividend_revision_search_prioritizes_a_decision_for_the_requested_year():
    question = "Cổ tức năm 2024 của FPT đã thay đổi từ tiền mặt sang cổ phiếu thế nào?"
    query = news_request_from_task(task(
        operation="evolution", interpreted_question=question,
        entities=[{"mention": "FPT", "ticker": "FPT"}],
        constraints={"source_mode": "live"},
    ), as_of=NOW, literal_question=question)

    variants = query_news_focus(query).search_queries
    assert "FPT" in variants[0] and "2024" in variants[0]
    assert "nghị quyết điều chỉnh phương án" in variants[0]
    assert len(variants) <= 3 and query.top_k == 8


@pytest.mark.parametrize(
    "operation", ["latest", "evolution", "impact", "compare_previous_read", "verify"]
)
def test_typed_news_operation_survives_prose_that_would_otherwise_choose_latest(operation):
    q = news_request_from_task(task(operation=operation), as_of=NOW)
    assert q.request_operation == operation
    intent = query_news_intent(q)
    assert intent.mode == (
        "evolution"
        if operation in {"evolution", "compare_previous_read"}
        else "impact"
        if operation == "impact"
        else "latest"
    )
    assert query_news_focus(q).verification == (operation == "verify")


@pytest.mark.parametrize(
    "mode,expected", [("live", "live"), ("saved", "snapshot"), ("snapshot", "snapshot")]
)
def test_source_policy_not_reinterpreted_from_latest_word(mode, expected):
    q = news_request_from_task(task(constraints={"source_mode": mode}), as_of=NOW)
    assert q.mode == expected


@pytest.mark.parametrize("start,end", [("2024-01-01", "2024-06-30"), ("2025-03-01", "2025-04-30")])
def test_explicit_historical_news_bounds_never_become_current_latest(start, end):
    q = news_request_from_task(
        task(time_scope={"kind": "date_range", "start": start, "end": end}), as_of=NOW
    )
    assert (
        q.window_start.astimezone(__import__("zoneinfo").ZoneInfo("Asia/Ho_Chi_Minh"))
        .date()
        .isoformat()
        == start
    )
    assert q.explicit_window


def test_named_evolution_scans_history_without_changing_saved_source_mode():
    question = (
        "Theo kho tin, Hòa Phát từng dự kiến hoàn thành Dung Quất 2 khi nào? "
        "Sau đó có công bố xác nhận hoàn thành chưa?"
    )
    base = task(operation="evolution", interpreted_question=question)
    q = news_request_from_task(base, as_of=NOW, literal_question=question)
    assert q.window_start <= NOW - timedelta(days=3 * 365)
    assert q.window_end == NOW and not q.explicit_window and q.mode == "snapshot"
    assert query_news_focus(q).event_anchors == ("Dung Quất 2",)
    for operation in ("latest", "compare_previous_read"):
        unchanged = news_request_from_task(
            base.model_copy(update={"operation": operation}), as_of=NOW, literal_question=question,
        )
        assert unchanged.window_start == NOW - timedelta(days=7)


def test_non_project_named_timeline_gets_a_historical_default():
    q = news_request_from_task(
        task(operation="evolution", constraints={"event": "FPT AI Factory với NVIDIA"}),
        as_of=NOW,
    )
    assert q.window_start <= NOW - timedelta(days=3 * 365)
    assert q.window_end == NOW and not q.explicit_window


def test_dividend_fiscal_year_sets_earliest_publication_day_not_a_closed_year():
    question = "Cổ tức tiền mặt của Techcombank cho năm 2024 là bao nhiêu và dự kiến trả ngày nào?"
    q = news_request_from_task(
        task(operation="evolution", interpreted_question=question),
        as_of=NOW, literal_question=question,
    )
    assert q.window_start == datetime(2023, 12, 31, 17, tzinfo=UTC)
    assert q.window_end == NOW and q.explicit_window
    assert ("2024",) in query_news_focus(q).required_topic_groups
    narrow = news_request_from_task(
        task(
            operation="evolution", interpreted_question=question,
            time_scope={"kind": "date_range", "start": "2025-09-01", "end": "2025-10-31"},
        ),
        as_of=NOW, literal_question=question,
    )
    assert narrow.window_start == datetime(2025, 8, 31, 17, tzinfo=UTC)
    assert narrow.window_end == datetime(2025, 10, 31, 17, tzinfo=UTC)


@pytest.mark.parametrize("window", [
    {"kind": "calendar_period", "start": "2024-01-01", "end": "2024-12-31", "expression": "năm 2024"},
    {"kind": "date_range", "start": "2024-01-01", "end": "2024-12-31"},
    {"kind": "date", "date": "2024-01-01"},
])
def test_model_fiscal_year_does_not_truncate_corpus_but_explicit_dates_do(window):
    question = (
        "Cổ tức tiền mặt Techcombank cho năm 2024 là bao nhiêu, lịch trả ngày nào? Chỉ dùng kho."
    )
    planned = task(
        interpreted_question=question,
        time_scope=window,
        constraints={"source_mode": "snapshot"},
    )
    inferred = news_request_from_task(planned, as_of=NOW, literal_question=question)
    assert inferred.window_start == datetime(2023, 12, 31, 17, tzinfo=UTC)
    assert inferred.window_end == NOW and inferred.mode == "snapshot"

    for suffix in (
        " Chỉ lấy bài đăng trong năm 2024.",
        " Chỉ lấy bài đăng từ 01/01/2024 đến 31/12/2024.",
        " Chỉ lấy bài đăng năm 2024.",
    ):
        filtered = news_request_from_task(planned, as_of=NOW, literal_question=question + suffix)
        month, day = (1, 1) if window["kind"] == "date" else (12, 31)
        expected = datetime(2024, month, day, 17, tzinfo=UTC)
        assert filtered.window_end == expected


def test_snapshot_cannot_silently_refresh_web():
    with pytest.raises(ValueError):
        news_request_from_task(
            task(constraints={"source_mode": "live"}), as_of=NOW, snapshot_id="pinned"
        )


def test_generic_news_label_is_not_a_required_article_topic():
    query = news_request_from_task(
        task(constraints={
            "source_mode": "saved",
            "topics": ["Tin tức", "hoạt động kinh doanh", "cổ tức", "latest news"],
        }),
        as_of=NOW,
    )
    assert query.topics == ["hoạt động kinh doanh", "cổ tức"]
    assert query.keywords == ["aaa", "hoạt động kinh doanh", "cổ tức"]


def test_latest_topic_without_issuer_keeps_subject_and_region_for_web():
    question = "Tìm trên web tin mới nhất về hạ tầng AI tại Việt Nam."
    query = news_request_from_task(
        task(entities=[], interpreted_question=question, constraints={
            "source_mode": "live", "topics": ["hạ tầng AI tại Việt Nam", "thuế quan"],
        }),
        as_of=NOW,
        literal_question=question,
    )
    focus = query_news_focus(query)
    assert focus.required_topic_groups == (("ha tang ai",), ("Việt Nam", "Vietnam", "VN"))
    assert focus.search_queries[0] == "hạ tầng AI Việt Nam"


def test_live_topic_matches_rights_offering_wording_and_preserves_an_unlisted_issuer():
    from app.contexts.news.application.focus_matching import focus_match

    question = "Tin mới về đợt phát hành cho cổ đông hiện hữu của An Phú Logistics?"
    query = news_request_from_task(
        task(
            interpreted_question=question, entities=[{"mention": "An Phú Logistics"}],
            constraints={"source_mode": "live", "event": "phát hành cho cổ đông hiện hữu"},
        ),
        as_of=NOW,
        literal_question=question,
    )
    focus = query_news_focus(query)
    assert focus_match(focus, "An Phú Logistics công bố tỷ lệ thực hiện quyền.")
    assert not focus_match(focus, "Minh Long Logistics công bố tỷ lệ thực hiện quyền.")
    assert not focus_match(focus, "An Phú Logistics chuẩn bị mua thêm tàu.")


def test_latest_management_change_matches_english_issuer_announcement():
    from app.contexts.news.application.focus_matching import focus_match

    question = "Có tin mới về người kế nhiệm CEO của NVIDIA không?"
    query = news_request_from_task(
        task(
            interpreted_question=question, entities=[{"mention": "NVIDIA", "entity_id": "NVIDIA"}],
            constraints={"source_mode": "live", "event": "người kế nhiệm CEO"},
        ),
        as_of=NOW,
        literal_question=question,
    )
    focus = query_news_focus(query)
    assert focus_match(focus, "NVIDIA announces CEO transition.")
    assert not focus_match(focus, "NVIDIA's CEO announces a new graphics card.")


def test_ipo_policy_keeps_first_offering_when_the_plan_only_says_listing():
    from app.contexts.news.application.focus_matching import focus_match

    question = "Tin mới về thay đổi quy định để doanh nghiệp lên sàn lần đầu ở Việt Nam?"
    query = news_request_from_task(
        task(
            entities=[], interpreted_question=question,
            constraints={"source_mode": "live", "topics": ["lên sàn", "quy định"]},
        ),
        as_of=NOW,
        literal_question=question,
    )
    focus = query_news_focus(query)
    assert focus_match(focus, "Quốc hội thông qua điều kiện chào bán cổ phiếu lần đầu.")
    assert not focus_match(focus, "Doanh nghiệp tại Việt Nam kỳ vọng IPO thành công.")


def test_rumor_amount_is_hint_not_verified_fact_and_gets_bounded_event_search():
    q = news_request_from_task(
        task(
            operation="verify",
            interpreted_question="Nvidia nghe nói mất 15 tỷ đô?",
            entities=[{"mention": "Nvidia", "entity_id": "NVIDIA"}],
            unverified_hints=["15 tỷ đô"],
        ),
        as_of=NOW,
    )
    assert q.unverified_hints == ["15 tỷ đô"]
    assert (q.as_of - q.window_start).days == 366
    assert query_news_focus(q).verification


def test_financial_handoff_keeps_table_column_period_unit_and_negative_constraint():
    t = task(
        "financial",
        operation="lookup",
        interpreted_question="Lấy số chỉ tiêu được yêu cầu",
        metrics=["customer_deposits"],
        time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={
            "table": "rủi ro tiền tệ",
            "column": "Tổng cộng",
            "scope": "separate",
            "unit": "triệu VND",
            "exclude": ["bảng cân đối"],
        },
    )
    text = financial_question_from_task(t)
    for value in [
        "rủi ro tiền tệ",
        "Tổng cộng",
        "riêng",
        "triệu VND",
        "30/06/2025",
        "Không dùng thay thế: bảng cân đối",
    ]:
        assert value in text
