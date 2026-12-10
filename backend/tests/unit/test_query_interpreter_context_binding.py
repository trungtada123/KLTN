"""Context evidence and identity guards; simulated transport, not AI accuracy."""

import json
from copy import deepcopy

import pytest
from app.contexts.query.application.query_plan import QueryPlan, QueryTask, TimeScope
from app.contexts.query.infrastructure.query_interpreter import (
    FinancialPlanCorrection,
    InterpretationError,
    _bind_per_hundred_financial_share,
    _coalesce_financial_narratives,
    _ground_plan,
    _ground_report_content_tasks,
    _ground_opening_report_dates,
    _interpreted_plan,
    _preserve_quarter_and_year_to_date,
    _schema_error_summary,
    interpret_question,
    interpreter_context,
    resolve_plan_news_source_modes,
)

CATALOG = {
    "entities": [
        {"id": "AAA", "ticker": "AAA", "name": "Alpha", "services": ["financial", "news"]},
        {"id": "BBB", "ticker": "BBB", "name": "Beta", "services": ["financial", "news"]},
    ]
}


@pytest.mark.parametrize(("question", "selected", "provenance", "expected"), [
    ("Tổng tài sản của BBB cuối quý II/2025 so với cùng kỳ?", False, "verified_catalog", None),
    ("Tổng tài sản của BBB cuối quý II/2025 so với cùng kỳ?", False, None, None),
    ("Theo BCTC quý II/2025 của BBB, tổng tài sản so với cùng kỳ?", False, "verified_catalog", "report-bbb"),
    ("Tổng tài sản của BBB cuối quý II/2025 so với cùng kỳ?", True, "verified_catalog", "report-bbb"),
    ("Tổng tài sản của BBB cuối quý II/2025 so với cùng kỳ?", False, "confirmed_turn", "report-bbb"),
])
def test_comparison_keeps_user_pdf_choices_but_drops_automatic_catalog_pins(
    question, selected, provenance, expected,
):
    document = {"id": "report-bbb", "ticker": "BBB", "scope": "consolidated",
                "period": "Báo cáo hợp nhất quý 2 2025", "edition_end": "2025-06-30"}
    context = {**CATALOG, "documents": [document]}
    if selected:
        context["selected_report"] = {"document_id": document["id"], "metadata_status": "verified"}
    plan = QueryPlan(original_question=question, action="execute", tasks=[{
        "task_id": "assets", "service": "financial", "operation": "compare", "metrics": ["total_assets"],
        "interpreted_question": question, "entities": [{"mention": "BBB", "ticker": "BBB"}],
        "time_scope": {"kind": "comparison", "intervals": [{"date": "2025-06-30"}, {"date": "2024-06-30"}]},
        "constraints": {"document_id": document["id"], "scope": "consolidated"},
        "parameters": {"comparison": "percent_change"},
        "field_provenance": [{"field": "constraints.document_id", "source": provenance}] if provenance else [],
    }])
    [result] = _ground_plan(plan, context).tasks
    assert result.constraints.document_id == expected
    assert [period.date.isoformat() for period in result.time_scope.intervals] == ["2025-06-30", "2024-06-30"]


@pytest.mark.parametrize(("wording", "baseline"), [
    ("cùng quý năm ngoái", "2024-06-30"),
    ("cuối năm 2024", "2024-12-31"),
])
def test_balance_comparison_respects_prior_quarter_close(wording, baseline):
    question = f"Tổng tài sản BBB cuối quý II/2025 so với {wording} tăng bao nhiêu phần trăm?"
    plan = QueryPlan(original_question=question, action="execute", tasks=[{
        "task_id": "assets", "service": "financial", "operation": "calculate", "metrics": ["total_assets"],
        "interpreted_question": question, "entities": [{"mention": "BBB", "ticker": "BBB"}],
        "time_scope": {"kind": "comparison", "intervals": [{"date": "2025-06-30"}, {"date": "2024-12-31"}]},
        "parameters": {"formula": "percent_change", "comparison": "percent_change",
                       "operands": ["2025-06-30", "2024-12-31"]},
    }])
    [result] = _ground_plan(plan, CATALOG).tasks
    assert result.parameters.operands == ["2025-06-30", baseline]
    assert result.time_scope.intervals[1].date.isoformat() == baseline


@pytest.mark.parametrize(("question", "operation", "expected"), [
    ("Cho biết thông tin cơ bản của BBB từ BCTC kỳ gần nhất", "lookup", "report_overview"),
    ("Tóm tắt BCTC BBB 6 tháng 2025", "narrative", "report_overview"),
    ("Tóm tắt chính sách tồn kho trong thuyết minh BCTC BBB", "narrative", "narrative"),
])
def test_broad_financial_report_questions_use_overview_without_changing_the_requested_period(
    question, operation, expected,
):
    plan = QueryPlan(
        original_question=question, action="execute",
        tasks=[{
            "task_id": "financial", "service": "financial", "operation": operation,
            "interpreted_question": question, "entities": [{"mention": "BBB", "ticker": "BBB"}],
            "time_scope": {"kind": "date", "date": "2025-06-30"},
        }],
    )
    [result] = _ground_report_content_tasks(plan).tasks
    assert result.operation == expected
    assert result.time_scope.date.isoformat() == "2025-06-30"


@pytest.mark.parametrize(("question", "starts"), [
    ("Trong BCTC quý II/2025 của BBB, doanh thu thuần quý II/2025 và lũy kế 6 tháng 2025 là bao nhiêu?",
     ["2025-04-01", "2025-01-01"]),
    ("Doanh thu thuần lũy kế 6 tháng đầu năm 2025 và riêng quý II năm 2025 của BBB là bao nhiêu?",
     ["2025-01-01", "2025-04-01"]),
    ("Theo BCTC quý II/2025 của BBB, doanh thu thuần lũy kế 6 tháng 2025 là bao nhiêu?", []),
    ("Doanh thu thuần quý II/2025 và lũy kế 9 tháng 2025 của BBB là bao nhiêu?", []),
    ("Doanh thu thuần quý II/2025 so với lũy kế 6 tháng 2025 của BBB chênh lệch bao nhiêu?", []),
])
def test_explicit_quarter_and_ytd_survive_a_single_period_model_plan(question, starts):
    plan = QueryPlan(original_question=question, action="execute", tasks=[{
        "task_id": "q", "service": "financial", "operation": "lookup", "metrics": ["net_revenue"],
        "interpreted_question": question, "entities": [{"mention": "BBB", "ticker": "BBB"}],
        "time_scope": {"kind": "date_range", "start": "2025-04-01", "end": "2025-06-30"},
        "constraints": {"document_id": "report-bbb", "scope": "consolidated"},
    }])
    _preserve_quarter_and_year_to_date(plan)
    [result] = plan.tasks
    assert [period.start.isoformat() for period in result.time_scope.intervals] == starts
    assert all(period.end.isoformat() == "2025-06-30" for period in result.time_scope.intervals)
    assert result.constraints.document_id == "report-bbb"
    assert result.constraints.scope == "consolidated"


def _news_with_proposed_source_mode(question):
    return QueryPlan(
        original_question=question, action="execute",
        tasks=[{
            "task_id": "news", "service": "news", "operation": "latest",
            "interpreted_question": question,
            "time_scope": {"kind": "date", "date": "2026-09-25"},
            "constraints": {"source_mode": "live"},
            "field_provenance": [{"field": "constraints.source_mode", "source": "proposal"}],
        }],
    )


def test_news_source_control_is_bound_before_proposal_validation():
    cases = (
        ("Theo VnExpress, đọc tin đăng ngày 25/09/2026 về năng lượng tái tạo.",
         {"snapshot_id": "news-study-snapshot"}, "snapshot"),
        ("Theo Vietstock, đọc bài đăng ngày 25/09/2026 về chính sách tín dụng.",
         {"as_of": "2026-09-25T12:00:00+00:00"}, "snapshot"),
        ("Theo CafeF, đọc bài đăng ngày 25/09/2026 về chi phí logistics.",
         {"source_mode": "saved"}, "saved"),
    )
    for question, context, expected in cases:
        plan = _ground_plan(_news_with_proposed_source_mode(question), context)
        [task] = plan.tasks
        assert task.constraints.source_mode == expected
        assert task.time_scope.date.isoformat() == "2026-09-25"
        assert task.interpreted_question == question
        [source] = task.field_provenance
        assert source.field == "constraints.source_mode" and source.source == "explicit_user"


def test_news_source_control_does_not_confirm_other_proposals():
    question = "Tìm tin đăng ngày 25/09/2026 về thị trường vốn."
    plan = _news_with_proposed_source_mode(question)
    with pytest.raises(InterpretationError, match=r"constraints\.source_mode"):
        _ground_plan(plan.model_copy(deep=True), {"source_mode": "auto"})
    plan.tasks[0].field_provenance.append(
        plan.tasks[0].field_provenance[0].model_copy(update={"field": "time_scope"})
    )
    with pytest.raises(InterpretationError, match=r"\[time_scope\]"):
        _ground_plan(plan, {"snapshot_id": "news-study-snapshot"})


def test_news_source_can_search_web_when_saved_articles_are_only_comparison_context():
    original = "Tìm tin mới về AAA trên web, đối chiếu với bài đã lưu. Đồng thời cho xem giá AAA."
    plan = _news_with_proposed_source_mode(original)
    news = plan.tasks[0]
    news.interpreted_question = "Tìm tin mới về AAA trên web."
    plan.tasks.append(QueryTask(
        task_id="price", service="market", operation="quote", interpreted_question="Giá AAA",
    ))

    resolve_plan_news_source_modes(plan, {"source_mode": "live"})

    assert news.constraints.source_mode == "live"
    assert plan.tasks[1].constraints.source_mode == "auto"


@pytest.mark.parametrize(("question", "web_task", "ticker", "expected"), [
    (
        "Tìm trên web tin mới FPT trong 7 ngày qua. "
        "Tách riêng: chỉ trong kho tin đã lưu, tìm bài HPG đăng ngày 08/04/2025.",
        "Tìm trên web tin mới FPT trong 7 ngày qua.",
        "FPT",
        "live",
    ),
    (
        "Tìm trên web tin mới FPT trong 7 ngày qua. "
        "Tách riêng: chỉ trong kho tin đã lưu, tìm bài HPG đăng ngày 08/04/2025.",
        "Tìm trên web tin mới HPG trong 7 ngày qua.",
        "HPG",
        "saved",
    ),
    (
        "Tìm trên web tin mới FPT trong 7 ngày qua. "
        "Tách riêng: chỉ trong kho tin đã lưu, tìm bài HPG đăng ngày 08/04/2025.",
        "Tìm trên web tin mới FPT trong 7 ngày qua.",
        "HPG",
        "saved",
    ),
    (
        "Chỉ đọc kho tin đã lưu. Tìm trên web tin mới FPT trong 7 ngày qua. "
        "Tìm bài HPG đăng ngày 08/04/2025.",
        "Tìm trên web tin mới FPT trong 7 ngày qua.",
        "FPT",
        "saved",
    ),
])
def test_news_source_keeps_only_user_authorized_web_task(question, web_task, ticker, expected):
    plan = _news_with_proposed_source_mode(question)
    plan.tasks[0] = QueryTask.model_validate({
        **plan.tasks[0].model_dump(), "interpreted_question": web_task,
        "entities": [{"mention": ticker, "ticker": ticker}],
    })
    plan.tasks.append(QueryTask(
        task_id="archive", service="news", operation="latest",
        interpreted_question="Tìm bài HPG đăng ngày 08/04/2025.",
        constraints={"source_mode": "live", "refresh": True},
    ))

    resolve_plan_news_source_modes(plan, {"source_mode": "live"})

    assert [task.constraints.source_mode for task in plan.tasks] == [expected, "saved"]
    assert not plan.tasks[1].constraints.refresh


@pytest.mark.parametrize(("question", "metrics", "related_lookups", "corrected"), [
    (
        "Cuối tháng 6/2025, cứ 100 đồng nợ phải trả của riêng ACB thì có khoảng bao nhiêu đồng "
        "là tiền khách hàng gửi vào?",
        ["Tiền gửi của khách hàng", "TỔNG NỢ PHẢI TRẢ"], True, True,
    ),
    (
        "Trong mỗi một trăm đồng tổng tài sản, có bao nhiêu đồng là hàng tồn kho?",
        ["Hàng tồn kho", "Tổng tài sản"], False, True,
    ),
    (
        "Cứ 100 đồng nợ phải trả dài hạn thì bao nhiêu đồng là tiền gửi khách hàng?",
        ["Tiền gửi của khách hàng", "TỔNG NỢ PHẢI TRẢ"], True, False,
    ),
    (
        "Lấy tiền gửi của khách hàng nhân 100 thì bao nhiêu đồng?",
        ["Tiền gửi của khách hàng"], False, False,
    ),
])
def test_explicit_per_hundred_share_grounds_numerator_and_denominator(
    question, metrics, related_lookups, corrected,
):
    common = {"service": "financial", "time_scope": {"kind": "date", "date": "2025-06-30"}}
    lookups = [
        {**common, "task_id": key, "operation": "lookup", "interpreted_question": metric,
         "metrics": [metric]}
        for key, metric in zip(["part", "base"], metrics)
    ] if related_lookups else []
    operands = [source["task_id"] for source in lookups] or metrics
    params = {"formula": "multiply", "factor": "100", "operands": operands[::-1]}
    calculation = {**common, "task_id": "share", "operation": "calculate",
                   "interpreted_question": question, "metrics": [] if lookups else metrics,
                   "parameters": params, "depends_on": [source["task_id"] for source in lookups]}
    plan = QueryPlan(action="execute", original_question=question, tasks=[*lookups, calculation])

    plan = _bind_per_hundred_financial_share(plan)

    bound = plan.tasks[-1].parameters
    assert bound.formula == ("percent_of_total" if corrected else "multiply")
    assert bound.factor == (None if corrected else "100")
    assert bound.operands == (operands if corrected else operands[::-1])


@pytest.mark.parametrize("shape", ["grouped", "lookup_only", "different_scope", "shared"])
def test_per_hundred_share_repairs_only_unambiguous_grouped_sources(shape):
    question = "Cứ 100 đồng tổng tài sản của AAA thì hàng tồn kho chiếm bao nhiêu đồng?"
    pinned = {"scope": "separate", "document_id": "aaa-report"}
    lookup = {"task_id": "read_both", "service": "financial", "operation": "lookup",
              "entities": [{"mention": "AAA", "ticker": "AAA"}],
              "interpreted_question": "Tổng tài sản và hàng tồn kho của AAA",
              "metrics": ["Tổng tài sản", "Hàng tồn kho"], "constraints": pinned,
              "time_scope": {"kind": "date", "date": "2025-06-30"}}
    calculation = {**lookup, "task_id": "share", "operation": "calculate", "metrics": [],
                   "time_scope": {"kind": "unspecified"}, "depends_on": ["read_both"],
                   "constraints": {**pinned, "unit": "percent"},
                   "parameters": {"formula": "percent_of_total", "operands": ["read_both"] * 2}}
    tasks = [lookup]
    if shape != "lookup_only":
        tasks.append(calculation)
    if shape == "different_scope":
        calculation["constraints"] = {"scope": "consolidated"}
    elif shape == "shared":
        tasks.append({**calculation, "task_id": "other_share"})
    plan = QueryPlan(action="execute", original_question=question, tasks=tasks)

    normalized = _bind_per_hundred_financial_share(plan)

    if shape not in {"grouped", "lookup_only"}:
        assert normalized == plan
        return
    [bound] = normalized.tasks
    assert bound.operation == "calculate" and not bound.depends_on
    assert bound.parameters.formula == "percent_of_total"
    assert bound.parameters.operands == ["Hàng tồn kho", "Tổng tài sản"]
    assert bound.time_scope == plan.tasks[0].time_scope
    assert bound.constraints.document_id == "aaa-report" and bound.constraints.scope == "separate"


def test_grounded_disclosures_read_one_report_once_but_keep_distinct_note_constraints():
    from app.contexts.query.application.query_plan import QueryPlan

    topic = "Tài sản và doanh thu dùng tỷ giá nào? Chênh lệch khi chuyển đổi ghi ở đâu?"
    task = {
        "task_id": "rates", "service": "financial", "operation": "narrative",
        "interpreted_question": "Tài sản và doanh thu dùng tỷ giá nào?",
        "constraints": {"document_id": "aaa-report", "scope": "consolidated"},
    }
    plan = QueryPlan.model_validate({"action": "execute", "original_question": topic, "tasks": [
        task,
        {**task, "task_id": "difference", "interpreted_question": "Chênh lệch ghi ở đâu?"},
    ]})
    merged = _coalesce_financial_narratives(plan)
    assert len(merged.tasks) == 1
    assert merged.tasks[0].interpreted_question == topic
    plan.tasks[1].constraints.section_ref = "5.16"
    assert len(_coalesce_financial_narratives(plan).tasks) == 2


def test_grounded_borrowing_and_depreciation_use_one_search_with_all_requested_aspects():
    from app.contexts.query.application.query_plan import QueryPlan

    question = "Chi phí đi vay có vốn hóa không và khi nào bắt đầu khấu hao tài sản cố định?"
    task = {
        "task_id": "interest", "service": "financial", "operation": "narrative",
        "interpreted_question": "Chi phí đi vay có vốn hóa không?",
        "constraints": {"document_id": "aaa-report", "scope": "separate"},
    }
    plan = QueryPlan(action="execute", original_question=question, tasks=[task, {
        **task, "task_id": "depreciation", "interpreted_question": "Khi nào bắt đầu khấu hao?",
    }])
    merged = _coalesce_financial_narratives(plan)
    assert [item.interpreted_question for item in merged.tasks] == [question]


@pytest.mark.parametrize("duplicate", [False, True])
def test_proposed_document_needs_a_unique_catalog_scope_and_closing_date(duplicate):
    from app.contexts.query.application.query_plan import QueryPlan

    plan = QueryPlan(action="execute", original_question="Tiền mặt của AAA ngày 30/06/2025 bản riêng.",
                     tasks=[{
                         "task_id": "cash", "service": "financial", "operation": "lookup",
                         "interpreted_question": "Tiền mặt của AAA tại 30/06/2025",
                         "entities": [{"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}],
                         "metrics": ["Tiền và các khoản tương đương tiền"],
                         "constraints": {"document_id": "report", "scope": "separate"},
                         "time_scope": {"kind": "date", "date": "2025-06-30"},
                         "field_provenance": [{"field": "constraints.document_id", "source": "proposal"}],
                     }])
    edition = {"id": "report", "ticker": "AAA", "scope": "separate", "edition_end": "2025-06-30"}
    documents = [edition, {**edition, "id": "copy"}] if duplicate else [edition]
    context = {**CATALOG, "documents": documents}
    if duplicate:
        with pytest.raises(FinancialPlanCorrection, match="constraints.document_id"):
            _ground_plan(plan, context)
    else:
        grounded = _ground_plan(plan, context)
        assert grounded.tasks[0].field_provenance[0].source == "verified_catalog"


@pytest.mark.parametrize("compatible_sources", [True, False])
def test_compact_financial_comparison_drops_only_covered_subcalculations(compatible_sources):
    current, prior = "2025-06-30", "2024-12-31"
    metrics = ["Tiền và tương đương tiền", "Hàng tồn kho"]
    common = {
        "service": "financial",
        "entities": [{"mention": "AAA", "ticker": "AAA"}],
        "interpreted_question": "So hai khoản qua hai kỳ",
        "time_scope": {"kind": "comparison", "intervals": [{"date": current}, {"date": prior}]},
        "constraints": {"scope": "separate", "document_id": "the-report"},
    }
    first = {
        **common, "task_id": "one", "operation": "calculate", "metrics": metrics[:1],
        "parameters": {"formula": "subtract", "operands": [current, prior]},
    }
    if not compatible_sources:
        first["constraints"] = {"scope": "consolidated", "document_id": "another-report"}
    grouped = {
        **common, "task_id": "both", "operation": "compare", "metrics": metrics, "depends_on": ["one"],
        "parameters": {"formula": "compare_absolute_changes", "comparison": "difference",
                       "operands": [current, prior]},
    }
    raw = json.dumps({"action": "execute", "tasks": [first, grouped]})
    question = "Từ đầu năm đến cuối tháng 6, tiền và hàng tồn của AAA đổi ra sao? Khoản nào đổi nhiều hơn?"
    if compatible_sources:
        plan = _interpreted_plan(raw, question, None, financial_request=True)
        assert len(plan.tasks) == 1
        assert plan.tasks[0].operation == "calculate"
        assert plan.tasks[0].depends_on == []
        assert plan.tasks[0].parameters.operands == metrics
    else:
        with pytest.raises(FinancialPlanCorrection, match="two ordered metrics"):
            _interpreted_plan(raw, question, None, financial_request=True)


def test_reserve_uses_explicit_gross_basis_and_magnitude():
    current, prior = "2025-06-30", "2024-12-31"
    metrics = ["Dự phòng rủi ro cho vay khách hàng", "Cho vay khách hàng"]
    task = {
        "task_id": "rates", "operation": "calculate", "service": "financial",
        "interpreted_question": "Đối chiếu hai tỷ lệ dự phòng",
        "metrics": metrics,
        "parameters": {"formula": "percent_of_total_change", "operands": [current, prior]},
        "time_scope": {"kind": "comparison", "intervals": [{"date": prior}, {"date": current}]},
    }
    plan = _interpreted_plan(
        json.dumps({"action": "execute", "tasks": [task]}),
        "Dự phòng bằng bao nhiêu phần trăm dư nợ trước khi trừ dự phòng, đổi mấy điểm phần trăm?",
        None, financial_request=True,
    )
    assert plan.tasks[0].parameters.formula == "magnitude_share_change"
    assert plan.tasks[0].metrics == [metrics[0], "gross_customer_loans"]
    assert plan.tasks[0].time_scope.intervals[0].date.isoformat() == current


@pytest.mark.parametrize("source_dates,question,expected", [
    (["2025-12-31", "2026-06-30"], "Còn đầu năm thì sao?", "2025-12-31"),
    (["2026-01-01", "2026-06-30"], "Còn đầu năm thì sao?", "2026-01-01"),
    (["2025-12-31", "2026-06-30"], "Đầu năm đúng ngày 01/01/2026 thì sao?", "2026-01-01"),
])
def test_opening_balance_reference_uses_only_registered_dates(source_dates, question, expected):
    from app.contexts.query.application.query_plan import QueryPlan

    plan = QueryPlan(action="execute", original_question=question, tasks=[{
        "task_id": "cash", "service": "financial", "operation": "lookup",
        "interpreted_question": question,
        "constraints": {"document_id": "test"},
        "time_scope": {"kind": "date", "date": "2026-01-01"},
    }])
    _ground_opening_report_dates(plan, {"test": {"instant_dates": source_dates}})
    assert plan.tasks[0].time_scope.date.isoformat() == expected


@pytest.mark.parametrize("followup", [False, True])
def test_verified_opening_date_is_preserved_in_the_dependent_calculation(followup):
    from app.contexts.query.application.query_plan import QueryPlan

    original = "Từ đầu 2026 đến cuối tháng 9, tài sản dài hạn của cả nhóm AAA đổi bao nhiêu?"
    question = "Còn chỉ tính công ty mẹ thì sao?" if followup else original
    first, closing = "2026-01-01", "2026-09-30"
    common = {"service": "financial", "interpreted_question": question,
              "constraints": {"document_id": "report"}}
    leaves = [
        {**common, "task_id": key, "operation": "lookup", "time_scope": {"kind": "date", "date": day}}
        for key, day in (("opening", first), ("closing", closing))
    ]
    calculation = {**common, "task_id": "delta", "operation": "calculate",
                   "depends_on": ["opening", "closing"],
                   "time_scope": {"kind": "comparison", "intervals": [{"date": closing}, {"date": first}]}}
    plan = QueryPlan(action="execute", original_question=question, tasks=[*leaves, calculation])
    documents = {"report": {"ticker": "AAA", "instant_dates": ["2025-12-31", closing]},
                 "prior": {"ticker": "AAA"}}
    history = [{"question": original, "financial_report_id": "prior"}] if followup else []
    _ground_opening_report_dates(plan, documents, history)
    opening, close, result = plan.tasks
    assert opening.time_scope.date.isoformat() == "2025-12-31"
    assert [entry.date for entry in result.time_scope.intervals] == [
        close.time_scope.date, opening.time_scope.date,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("question", "expected"), [
    ("Cổ tức năm 2025 của AAA đã đổi thế nào từ tiền mặt sang cổ phiếu?", "evolution"),
    ("Mức cổ tức năm 2025 của AAA cuối cùng bao nhiêu?", "latest"),
])
async def test_explicit_dividend_revision_is_grounded_as_history(question, expected):
    gateway = Gateway({
        "task_id": "news", "service": "news", "operation": "latest",
        "interpreted_question": question,
        "entities": [{"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}],
        "constraints": {"source_mode": "saved", "event": "cổ tức năm 2025"},
    })
    plan = await interpret_question(question, CATALOG, "test", gateway)
    assert plan.tasks[0].operation == expected
    if expected == "evolution":
        assert any(item.field == "operation" and item.evidence == question
                   for item in plan.tasks[0].field_provenance)


def test_prompt_finds_symbols_beyond_old_500_limit_without_sending_full_market():
    entities=[{'id':f'X{i:04}','ticker':f'X{i:04}','name':f'Company {i}',
        'aliases':[f'X{i:04}'],'services':['market']} for i in range(2200)]
    context={'entities':entities,'history':[]}
    projected=interpreter_context(context,'So sánh giá X2199 và X1500')
    assert {e['id'] for e in projected['entities']}=={'X2199','X1500'}
    assert projected['entity_catalog_count']==2200
    assert len(json.dumps(projected))<2000


class Gateway:
    def __init__(self, *tasks):
        self.tasks = tasks

    def _allow(self, *_args, **_kwargs):
        pass

    async def _generate(self, *_args, **_kwargs):
        return json.dumps(
            {"version": "finagent-query-plan-v1", "action": "execute", "tasks": self.tasks}
        )


class CorrectionGateway(Gateway):
    def __init__(self, *attempts):
        self.attempts = iter(attempts)
        self.inputs = []
        self.debits = []

    def _allow(self, user_id, calls=1):
        self.debits.append((user_id, calls))

    async def _generate(self, prompt, **_kwargs):
        self.inputs.append(json.loads(prompt.split("\nINPUT_DATA_JSON:\n", 1)[1]))
        attempt = next(self.attempts)
        if isinstance(attempt, str):
            return attempt
        self.tasks = [attempt]
        return await super()._generate()


async def test_market_query_does_not_need_ticker_or_fixed_metric_slots():
    task = {"task_id": "screen", "service": "market", "operation": "query",
            "interpreted_question": "Lọc 10 mã có khối lượng tăng mạnh và biên độ lớn", "entities": [],
            "metrics": ["volume_growth", "high_minus_low"]}
    result = await interpret_question("Lọc 10 mã có khối lượng tăng mạnh và biên độ lớn", CATALOG,
                                       "owner", Gateway(task))
    assert result.action == "execute"
    assert result.tasks[0].operation == "query"
    assert result.tasks[0].missing_fields == []


async def test_orchestrator_provider_contract_does_not_force_market_dsl_fields():
    proposal = {"task_id": "screen", "service": "market", "operation": "query",
                "interpreted_question": "Xếp hạng cổ phiếu theo công thức mới", "missing_fields": [], "depends_on": []}

    class MinimalGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            required = kwargs["response_schema"]["properties"]["tasks"]["items"]["required"]
            assert "metrics" not in required and "time_scope" not in required
            assert "Mỗi task Market chỉ có một metric" not in prompt
            return await super()._generate(prompt, **kwargs)

    result = await interpret_question("Xếp hạng cổ phiếu theo công thức mới", CATALOG,
                                       "owner", MinimalGateway(proposal))
    assert result.tasks[0].operation == "query"


async def test_market_query_ignores_legacy_slot_gates_but_keeps_full_natural_request():
    question = "Lọc tất cả mã có tỷ lệ tăng khối lượng, biên độ và các phép tính theo yêu cầu"
    proposal = {"task_id": "screen", "service": "market", "operation": "query",
        "interpreted_question": question,
        "entities": [{"mention": "model hint", "entity_id": "UNKNOWN_MODEL_ID"}]*20,
        "metrics": ["computed_measure_"+str(i) for i in range(20)],
        "time_scope": {"kind": "date_range", "start": "2026-11-01"},
        "field_provenance": [{"field": "metric", "source": "proposal"}],
        "constraints": {"document_id": "UNRELATED_PRIVATE_DOCUMENT"}}
    result = await interpret_question(question, CATALOG, "owner", Gateway(proposal))
    assert result.action == "execute"
    assert result.tasks[0].interpreted_question == question
    assert result.tasks[0].time_scope.kind == "unspecified"
    assert result.tasks[0].constraints.document_id is None


async def test_month_start_return_resolves_calendar_boundary_not_nontrading_exact_date():
    proposal = dict(task_id="m", service="market", operation="return",
                    interpreted_question="Biến động giá AAA",
                    entities=[dict(mention="AAA", ticker="AAA")], metrics=["price_bars.close"],
                    time_scope={"kind": "comparison", "intervals": [
                        {"date": "2026-11-01"}, {"date": "2026-11-17"}]})
    result = await interpret_question(
        "Giá của AAA hôm nay so với đầu tháng đã biến động bao nhiêu rồi",
        {**CATALOG, "calendar_anchor": "2026-11-17T19:00:00+07:00"}, "owner", Gateway(proposal))
    actual = result.tasks[0]
    assert actual.time_scope.kind == "calendar_period"
    assert str(actual.time_scope.start) == "2026-11-01"
    assert str(actual.time_scope.end) == "2026-11-17"
    assert actual.parameters.baseline == "interval_start"


def financial_task(entities):
    return {
        "task_id": "statement",
        "service": "financial",
        "operation": "lookup",
        "interpreted_question": "Tra lợi nhuận trước thuế của công ty được yêu cầu",
        "entities": entities,
        "metrics": ["pretax_profit"],
        "time_scope": {"kind": "date_range", "start": "2024-01-01", "end": "2024-06-30"},
        "constraints": {"scope": "separate", "unit": "VND"},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("metric", "rewrite", "expected"),
    [
        (
            "Tiền gửi NHNN",
            "  Tiền gửi tại Ngân hàng Nhà nước  ",
            "Tiền gửi tại Ngân hàng Nhà nước",
        ),
        ("Tiền gửi NHNN", "Tiền gửi Ngân hàng Nhà nước tại 30/06/2025 của AAA", None),
        ("Tiền gửi NHNN", "Tiền gửi Ngân hàng Nhà nước của BBB", None),
        ("Tiền gửi NHNN", "Tiền gửi Ngân hàng Nhà nước từ báo cáo hợp nhất", None),
        ("Chứng khoản đầu tư sẵn sàng để bán", "Chứng khoán đầu tư", None),
    ],
)
async def test_financial_search_rewrite_preserves_grounded_request(metric, rewrite, expected):
    entity = {"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}
    question = f"{metric} tại 30/06/2024 của AAA trong báo cáo riêng"
    task = financial_task([entity])
    task.update(
        interpreted_question=question,
        financial_search_query=rewrite,
        metrics=[metric],
    )
    plan = await interpret_question(question, CATALOG, "owner", Gateway(task))
    assert plan.original_question == question
    actual = plan.tasks[0]
    assert actual.financial_search_query == expected
    assert actual.interpreted_question == question
    assert actual.metrics == [metric]
    assert actual.constraints.scope == "separate"
    assert actual.time_scope.end.isoformat() == "2024-06-30"


def test_oversized_or_non_financial_rewrite_does_not_break_plan():
    task = financial_task([{"mention": "AAA"}])
    task["financial_search_query"] = "x" * 301
    assert QueryTask.model_validate(task).financial_search_query is None
    task.update(service="news", operation="latest", financial_search_query="Tiền gửi")
    assert QueryTask.model_validate(task).financial_search_query is None


@pytest.mark.parametrize("word,ticker", [("Alpha", "AAA"), ("bbb", "BBB"), ("AAA", "AAA")])
def test_recent_entity_context_comes_from_actual_user_mentions(word, ticker):
    context = {**CATALOG, "history": [{"question": f"Lợi nhuận {word} bao nhiêu?"}]}
    evidence = interpreter_context(context)["recent_user_entities"]
    assert [item["ticker"] for item in evidence[0]["entities"]] == [ticker]


def test_model_proposals_and_clarification_options_do_not_become_user_entities():
    context = {
        **CATALOG,
        "history": [
            {
                "question": "Lợi nhuận công ty đó bao nhiêu?",
                "plan": {
                    "tasks": [{"entities": [{"mention": "Alpha", "entity_id": "AAA"}]}],
                    "clarification": {"options": [{"label": "Beta", "value": "BBB"}]},
                },
            }
        ],
    }
    assert interpreter_context(context)["recent_user_entities"] == []


def test_context_keeps_multiple_entities_and_their_turn_order_without_picking_one():
    evidence = interpreter_context(
        {
            **CATALOG,
            "history": [{"question": "So Alpha với Beta"}, {"question": "Giờ xem BBB"}],
        }
    )["recent_user_entities"]
    assert [[item["ticker"] for item in turn["entities"]] for turn in evidence] == [
        ["AAA", "BBB"],
        ["BBB"],
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("mention", ["báo cáo riêng", "sáu tháng", "Công ty chưa đăng ký"])
async def test_report_request_cannot_execute_with_scope_or_period_as_company(mention):
    task = financial_task([{"mention": mention}])
    result = await interpret_question(
        f"Lợi nhuận trước thuế {mention}?", CATALOG, "owner", Gateway(task)
    )
    assert result.action == "clarify"
    assert "entity" in result.clarification.fields
    assert result.tasks[0].time_scope.start.isoformat() == "2024-01-01"
    assert result.tasks[0].constraints.scope == "separate"
    assert result.tasks[0].constraints.unit == "VND"


@pytest.mark.asyncio
async def test_model_cannot_ask_for_the_same_company_it_already_resolved():
    task = financial_task([{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}])
    task["missing_fields"] = ["entity"]

    class ClarifyingGateway(Gateway):
        async def _generate(self, *_args, **_kwargs):
            return json.dumps({
                "action": "clarify",
                "tasks": self.tasks,
                "clarification": {
                    "fields": ["entity"], "question": "Công ty nào?",
                    "task_ids": ["statement"], "options": [],
                },
            })

    result = await interpret_question(
        "Lợi nhuận trước thuế AAA sáu tháng đầu năm 2024",
        CATALOG, "owner", ClarifyingGateway(task),
    )
    assert result.action == "execute"
    assert result.clarification is None and not result.tasks[0].missing_fields


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker", ["AAA", "BBB"])
async def test_explicit_company_survives_clarification_without_reasking_identity(ticker):
    task = financial_task([{"mention": ticker, "entity_id": ticker, "ticker": ticker}])
    context = {**CATALOG, "history": [{"question": f"{ticker} lời bao nhiêu?"}]}
    result = await interpret_question(
        "Lấy trước thuế, sáu tháng đầu năm", context, "owner", Gateway(task)
    )
    assert result.action == "execute"
    assert result.tasks[0].entities[0].provenance == "confirmed_turn"


@pytest.mark.asyncio
async def test_new_company_overrides_old_company_in_history():
    task = financial_task([{"mention": "BBB", "entity_id": "BBB", "ticker": "BBB"}])
    context = {**CATALOG, "history": [{"question": "AAA lời bao nhiêu?"}]}
    result = await interpret_question("Chuyển sang lợi nhuận BBB", context, "owner", Gateway(task))
    assert result.tasks[0].entities[0].ticker == "BBB"
    assert result.tasks[0].entities[0].provenance == "explicit_user"


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_company", [False, True])
async def test_report_scope_followup_checks_latest_cited_company(explicit_company):
    question = "Vậy quay lại cuối tháng 6, nếu chỉ lấy bản riêng thì sao?"
    if explicit_company:
        question = "Còn AAA, lấy bản riêng cuối tháng 6 thì sao?"
    stale = financial_task([{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}])
    stale["constraints"]["document_id"] = "aaa-report"
    current = financial_task([{"mention": "BBB", "entity_id": "BBB", "ticker": "BBB"}])
    current["metrics"] = ["Tổng tài sản"]
    current["constraints"]["document_id"] = "bbb-report"
    context = {
        **CATALOG,
        "documents": [
            {"id": "aaa-report", "ticker": "AAA", "scope": "separate"},
            {"id": "bbb-report", "ticker": "BBB", "scope": "consolidated"},
        ],
        "history": [
            {"question": "Lợi nhuận AAA hết tháng 6 là bao nhiêu?"},
            {"question": "Tổng tài sản hợp nhất của BBB cuối tháng 6/2024?",
             "financial_report_id": "bbb-report"},
            {"question": "Còn cuối năm trước? Tăng thêm bao nhiêu tiền?",
             "financial_report_id": "bbb-report"},
        ],
    }
    gateway = CorrectionGateway(stale, current)

    plan = await interpret_question(question, context, "owner", gateway)

    task = plan.tasks[0]
    assert task.entities[0].ticker == ("AAA" if explicit_company else "BBB")
    assert task.constraints.scope == "separate"
    assert task.constraints.document_id == ("aaa-report" if explicit_company else None)
    assert gateway.inputs[0]["context"]["previous_financial_report"]["ticker"] == "BBB"
    if not explicit_company:
        assert task.metrics == ["Tổng tài sản"]
        assert "immediately preceding cited company BBB" in gateway.inputs[1]["plan_correction"]
    assert len(gateway.inputs) == (1 if explicit_company else 2)


@pytest.mark.parametrize("ticker", ["AAA", "BBB"])
def test_verified_selected_report_context_is_projected_from_registered_metadata(ticker):
    context = {
        **CATALOG,
        "documents": [
            {
                "id": "report",
                "ticker": ticker,
                "scope": "separate",
                "report_period": {"kind": "duration", "start": "2024-01-01", "end": "2024-06-30"},
            }
        ],
        "selected_report": {
            "document_id": "report",
            "ticker": ticker,
            "scope": "separate",
            "report_period": {"start": "2024-01-01", "end": "2024-06-30"},
            "metadata_status": "verified",
        },
    }
    assert interpreter_context(context)["selected_report"]["report_period"]["end"] == "2024-06-30"


@pytest.mark.parametrize(
    "field,value",
    [("ticker", "BBB"), ("scope", "consolidated"), ("report_period", {"start": "2030-01-01"})],
)
def test_selected_report_cannot_override_registered_identity_scope_or_period(field, value):
    context = {
        **CATALOG,
        "documents": [
            {
                "id": "report",
                "ticker": "AAA",
                "scope": "separate",
                "report_period": {"start": "2024-01-01", "end": "2024-06-30"},
            }
        ],
        "selected_report": {
            "document_id": "report",
            "ticker": "AAA",
            "scope": "separate",
            "report_period": {"start": "2024-01-01", "end": "2024-06-30"},
            "metadata_status": "verified",
            field: value,
        },
    }
    with pytest.raises(InterpretationError):
        interpreter_context(context)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unit,expression", [("quarters", "this_quarter"), ("years", "this_year"), ("months", "a_month")]
)
async def test_unbounded_calendar_guess_becomes_unresolved_period_not_confirmed_time(
    unit, expression
):
    task = financial_task([{"mention": "AAA", "entity_id": "AAA"}])
    task["time_scope"] = {"kind": "calendar_period", "unit": unit, "expression": expression}
    plan = await interpret_question("AAA kỳ này", CATALOG, "owner", Gateway(task))
    assert plan.action == "clarify"
    assert "period" in plan.clarification.fields
    assert plan.tasks[0].time_scope.kind == "unspecified"


def disclosure_task(task_id, metric, question, **updates):
    return {
        **financial_task([{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}]),
        "task_id": task_id,
        "operation": "narrative",
        "interpreted_question": question,
        "metrics": [metric],
        "constraints": {"document_id": "aaa-report", "scope": "separate"},
        **updates,
    }


DISCLOSURE_CATALOG = {
    **CATALOG,
    "documents": [{"id": "aaa-report", "ticker": "AAA", "scope": "separate"}],
}


@pytest.mark.asyncio
async def test_selected_registered_report_grounds_a_question_without_the_company_name():
    question = "Tiền và tương đương tiền cuối kỳ là bao nhiêu?"
    doc = {
        "id": "aaa-report", "ticker": "AAA", "scope": "separate",
        "report_period": {"kind": "duration", "start": "2024-01-01", "end": "2024-06-30"},
    }
    context = {
        **CATALOG, "documents": [doc],
        "selected_report": {
            "document_id": doc["id"], "ticker": "AAA", "scope": "separate",
            "report_period": doc["report_period"], "metadata_status": "verified",
        },
    }
    task = disclosure_task("cash", "Tiền và tương đương tiền", question, operation="lookup",
                           constraints={"scope": "unspecified"},
                           time_scope={"kind": "latest_available"})
    plan = await interpret_question(question, context, "owner", Gateway(task))
    assert plan.tasks[0].entities[0].ticker == "AAA"
    assert plan.tasks[0].entities[0].provenance == "confirmed_turn"
    assert plan.tasks[0].constraints.document_id == "aaa-report"
    task["service"] = "market"
    task["operation"] = "quote"
    task["metrics"] = ["price_bars.close"]
    with pytest.raises(InterpretationError, match="not grounded"):
        await interpret_question(question, context, "owner", Gateway(task))


@pytest.mark.asyncio
async def test_numbered_facets_of_one_disclosure_keep_all_requested_details():
    tasks = [
        disclosure_task(
            "recognition", "nguyên tắc ghi nhận hàng tồn kho",
            "Giải thích nguyên tắc ghi nhận hàng tồn kho từ BCTC riêng AAA.",
            financial_search_query="Nguyên tắc ghi nhận hàng tồn kho",
        ),
        disclosure_task(
            "cost", "phương pháp xác định giá gốc",
            "Giải thích phương pháp xác định giá gốc hàng tồn kho từ BCTC riêng AAA.",
            financial_search_query="Xác định giá gốc hàng tồn kho",
        ),
        disclosure_task(
            "accounting", "phương pháp hạch toán hàng tồn kho",
            "Giải thích phương pháp hạch toán hàng tồn kho từ BCTC riêng AAA.",
        ),
    ]
    plan = await interpret_question(
        "Theo thuyết minh BCTC riêng AAA sáu tháng đầu năm 2024, giải thích thành ba ý về "
        "hàng tồn kho: nguyên tắc ghi nhận, xác định giá gốc và phương pháp hạch toán.",
        DISCLOSURE_CATALOG, "owner", Gateway(*tasks),
    )
    assert [task.task_id for task in plan.tasks] == ["recognition"]
    merged = plan.tasks[0]
    assert merged.constraints.document_id == "aaa-report"
    assert merged.constraints.scope == "separate"
    assert merged.time_scope.end.isoformat() == "2024-06-30"
    assert merged.metrics == [task["metrics"][0] for task in tasks]
    assert all(task["interpreted_question"] in merged.interpreted_question for task in tasks)
    assert merged.financial_search_query is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "updates",
    [
        {"interpreted_question": "Giải thích phương pháp khấu hao từ BCTC riêng AAA."},
        {"time_scope": {"kind": "date_range", "start": "2023-01-01", "end": "2023-06-30"}},
        {"constraints": {"document_id": "other-report", "scope": "consolidated"}},
        {"depends_on": ["recognition"]},
        {"operation": "lookup"},
    ],
)
async def test_distinct_or_dependent_disclosures_stay_separate(updates):
    context = {
        **DISCLOSURE_CATALOG,
        "documents": [
            *DISCLOSURE_CATALOG["documents"],
            {"id": "other-report", "ticker": "AAA", "scope": "consolidated"},
        ],
    }
    task1 = disclosure_task(
        "recognition", "nguyên tắc ghi nhận hàng tồn kho",
        "Giải thích nguyên tắc ghi nhận hàng tồn kho.",
    )
    task2 = {
        **disclosure_task(
            "detail", "phương pháp xác định giá gốc",
            "Giải thích phương pháp xác định giá gốc hàng tồn kho.",
        ),
        **updates,
    }
    plan = await interpret_question(
        "Đọc chính sách hàng tồn kho và khấu hao trong báo cáo AAA.",
        context, "owner", Gateway(task1, task2),
    )
    assert [task.task_id for task in plan.tasks] == ["recognition", "detail"]
    assert plan.tasks[0].time_scope.unit is None
    assert plan.tasks[0].time_scope.expression is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "formula", "text", "expected_order"),
    [
        (
            "return",
            "subtract",
            "tại 31/12/2025 tăng bao nhiêu triệu đồng so với 31/12/2024",
            ["2025-12-31", "2024-12-31"],
        ),
        (
            "lookup",
            None,
            "tăng bao nhiêu triệu đồng giữa 31/12/2024 và 31/12/2025",
            ["2025-12-31", "2024-12-31"],
        ),
        (
            "calculate",
            "subtract",
            "tại 31/12/2024 trừ số dư tại 31/12/2025",
            ["2024-12-31", "2025-12-31"],
        ),
    ],
)
async def test_financial_difference_keeps_explicit_operand_dates_and_order(
    operation, formula, text, expected_order,
):
    question = f"Tiền gửi tại Ngân hàng Nhà nước từ BCTC riêng AAA {text}?"
    task = disclosure_task(
        "difference",
        "Tiền gửi tại Ngân hàng Nhà nước",
        question,
        operation=operation,
        time_scope={
            "kind": "comparison",
            "intervals": [{"date": "2024-12-31"}, {"date": "2025-12-31"}],
        },
        parameters={
            "comparison": "difference", "formula": formula,
            "operands": ["Tiền gửi tại Ngân hàng Nhà nước"] * 2,
        },
    )
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(task))

    difference = plan.tasks[0]
    assert difference.operation == "calculate"
    assert difference.parameters.formula == "subtract"
    assert difference.parameters.operands == expected_order
    assert [item.date.isoformat() for item in difference.time_scope.intervals] == expected_order
    assert difference.constraints.document_id == "aaa-report"


@pytest.mark.asyncio
@pytest.mark.parametrize("duration", [False, True])
@pytest.mark.parametrize("comparison_scope", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
async def test_dependency_period_keys_bind_to_lookup_ids_without_inferring_order(
    duration, comparison_scope, reverse,
):
    question = "Trong BCTC riêng AAA, nợ dài hạn cuối tháng 6 thay đổi thế nào so với đầu năm?"
    periods = (
        [{"start": "2025-01-01", "end": "2025-06-30"},
         {"start": "2024-01-01", "end": "2024-06-30"}]
        if duration else [{"date": "2025-06-30"}, {"date": "2025-01-01"}]
    )
    identities = ["current", "prior"]
    sources = [
        disclosure_task(
            identity, "Nợ dài hạn", question, operation="lookup",
            time_scope={"kind": "date_range" if duration else "date", **period},
        )
        for identity, period in zip(identities, periods, strict=True)
    ]
    order = [period.get("date") or period["end"] for period in periods]
    if reverse:
        order.reverse()
    calculation = disclosure_task(
        "change", "Nợ dài hạn", question, operation="calculate", depends_on=identities,
        time_scope=(
            {"kind": "comparison", "intervals": periods}
            if comparison_scope else {"kind": "unspecified"}
        ),
        parameters={"formula": "subtract", "comparison": "difference", "operands": order},
    )

    plan = await interpret_question(
        question, DISCLOSURE_CATALOG, "owner", Gateway(*sources, calculation),
    )

    assert plan.tasks[-1].parameters.operands == (identities[::-1] if reverse else identities)
    assert plan.tasks[-1].depends_on == identities
    assert [task.time_scope.model_dump(exclude_none=True) for task in plan.tasks[:2]] == [
        QueryTask.model_validate(source).time_scope.model_dump(exclude_none=True) for source in sources
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("operands", [[], ["prior", "current"]])
async def test_dependency_binding_preserves_task_ids_and_legacy_missing_order(operands):
    question = "Trong BCTC AAA, tính nợ dài hạn thay đổi giữa hai kỳ."
    sources = [
        disclosure_task(
            identity, "Nợ dài hạn", question, operation="lookup",
            time_scope={"kind": "date", "date": day},
        )
        for identity, day in (("current", "2025-06-30"), ("prior", "2025-01-01"))
    ]
    calculation = disclosure_task(
        "change", "Nợ dài hạn", question, operation="calculate", depends_on=["current", "prior"],
        time_scope={"kind": "unspecified"},
        parameters={"formula": "subtract", "operands": operands},
    )
    plan = await interpret_question(
        question, DISCLOSURE_CATALOG, "owner", Gateway(*sources, calculation),
    )
    assert plan.tasks[-1].parameters.operands == operands


@pytest.mark.asyncio
async def test_dependency_binding_leaves_ambiguous_period_keys_for_contract_rejection():
    question = "Trong BCTC AAA, đối chiếu nợ dài hạn và nợ ngắn hạn cuối tháng 6."
    sources = [
        disclosure_task(
            identity, metric, question, operation="lookup",
            time_scope={"kind": "date", "date": "2025-06-30"},
        )
        for identity, metric in (("long", "Nợ dài hạn"), ("short", "Nợ ngắn hạn"))
    ]
    order = ["2025-06-30", "2025-01-01"]
    calculation = disclosure_task(
        "change", "Nợ dài hạn", question, operation="calculate", depends_on=["long", "short"],
        time_scope={"kind": "unspecified"},
        parameters={"formula": "subtract", "operands": order},
    )
    plan = await interpret_question(
        question, DISCLOSURE_CATALOG, "owner", Gateway(*sources, calculation),
    )
    assert plan.tasks[-1].parameters.operands == order


@pytest.mark.asyncio
@pytest.mark.parametrize("duplicate_metric", [False, True])
async def test_dependency_binding_resolves_only_unique_metric_operands(duplicate_metric):
    question = "Nợ ngắn hạn chia nợ dài hạn theo BCTC AAA ngày 30/06/2025 là bao nhiêu lần?"
    source_ids = ["long", "short"]
    labels = ["Nợ dài hạn", "Nợ dài hạn" if duplicate_metric else "Nợ ngắn hạn"]
    sources = [
        disclosure_task(identity, label, question, operation="lookup",
                        time_scope={"kind": "date", "date": "2025-06-30"})
        for identity, label in zip(source_ids, labels, strict=True)
    ]
    order = ["NO NGAN HAN", "Nợ dài hạn"]
    calculation = disclosure_task(
        "ratio", labels[0], question, operation="calculate", depends_on=source_ids,
        parameters={"formula": "ratio", "operands": order},
    )

    plan = await interpret_question(
        question, DISCLOSURE_CATALOG, "owner", Gateway(*sources, calculation),
    )

    assert plan.tasks[-1].parameters.operands == (order if duplicate_metric else source_ids[::-1])


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", [
    "same_source", "monetary_units", "converted_monetary_units", "conflicting_unit",
    "conflicting_period", "conflicting_report", "shared",
])
async def test_grouped_financial_lookup_becomes_a_bound_calculation_when_private(variant):
    question = "Đến 30/09/2025 nợ ngắn hạn của riêng AAA thay đổi thế nào so với đầu năm?"
    intervals = [{"date": "2025-09-30"}, {"date": "2025-01-01"}]
    source = disclosure_task(
        "lookups", "Nợ ngắn hạn", question, operation="lookup",
        time_scope={"kind": "comparison", "intervals": intervals},
        constraints={"scope": "separate", "document_id": "aaa-report", "row_code": "310"},
    )
    calculation = disclosure_task(
        "calculation", "Nợ ngắn hạn", question, operation="calculate", metrics=[],
        depends_on=["lookups"], time_scope={"kind": "unspecified"},
        parameters={"formula": "subtract", "comparison": "difference", "operands": ["lookups"]},
        constraints={},
    )
    extra = []
    context = DISCLOSURE_CATALOG
    output_unit = None
    if variant in {"monetary_units", "converted_monetary_units", "conflicting_unit"}:
        source["constraints"]["unit"] = "VND"
        output_unit = {
            "monetary_units": "đồng", "converted_monetary_units": "triệu đồng", "conflicting_unit": "USD",
        }[variant]
        calculation["constraints"]["unit"] = output_unit
    elif variant == "conflicting_period":
        calculation["time_scope"] = {"kind": "date", "date": "2025-03-31"}
    elif variant == "conflicting_report":
        calculation["constraints"] = {"document_id": "aaa-other"}
        context = {**context, "documents": [*context["documents"], {
            "id": "aaa-other", "ticker": "AAA", "scope": "separate",
        }]}
    elif variant == "shared":
        extra = [{**calculation, "task_id": "other_calculation"}]

    plan = await interpret_question(question, context, "owner", Gateway(source, calculation, *extra))

    if variant in {"same_source", "monetary_units", "converted_monetary_units"}:
        [result] = plan.tasks
        assert result.metrics == ["Nợ ngắn hạn"]
        assert result.task_id == "calculation" and not result.depends_on
        assert result.parameters.operands == ["2025-09-30", "2025-01-01"]
        assert result.constraints.document_id == "aaa-report"
        assert result.constraints.scope == "separate" and result.constraints.row_code == "310"
        assert result.constraints.unit == output_unit
    else:
        assert plan.tasks[0].task_id == "lookups"
        assert plan.tasks[1].depends_on == ["lookups"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("operation_text", "formula", "operands", "expected"), [
    ("Nợ ngắn hạn chia cho nợ dài hạn", "ratio", [], ["Nợ ngắn hạn", "Nợ dài hạn"]),
    ("Nợ dài hạn gấp bao nhiêu lần nợ ngắn hạn", "ratio", ["Nợ ngắn hạn", "Nợ dài hạn"],
     ["Nợ dài hạn", "Nợ ngắn hạn"]),
    ("Nợ ngắn hạn chiếm bao nhiêu phần trăm của nợ dài hạn", "percent_of_total", [],
     ["Nợ ngắn hạn", "Nợ dài hạn"]),
    ("So sánh nợ ngắn hạn và nợ dài hạn", "ratio", [], []),
    ("Tính trung bình nợ ngắn hạn và nợ dài hạn", "mean", [], ["Nợ dài hạn", "Nợ ngắn hạn"]),
])
async def test_financial_same_period_operands_respect_the_explicit_operator(
    operation_text, formula, operands, expected,
):
    question = f"{operation_text} theo BCTC AAA ngày 30/09/2025?"
    calculation = disclosure_task(
        "calculation", "Nợ dài hạn", question, operation="calculate",
        metrics=["Nợ dài hạn", "Nợ ngắn hạn"],
        time_scope={"kind": "date", "date": "2025-09-30"},
        parameters={"formula": formula, "operands": operands},
    )

    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(calculation))

    assert plan.tasks[0].parameters.operands == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("numerator_variant", ["amount", "explicit_rate", "shared"])
async def test_rate_output_unit_is_not_a_monetary_dependency_constraint(numerator_variant):
    question = "Nợ ngắn hạn chiếm bao nhiêu phần trăm tổng nợ AAA theo BCTC ngày 30/06/2025?"
    numeral = "Tỷ lệ nợ ngắn hạn" if numerator_variant == "explicit_rate" else "Nợ ngắn hạn"
    numerator = disclosure_task(
        "numerator", numeral, numeral, operation="lookup",
        time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={"scope": "separate", "unit": "phần trăm"},
    )
    denominator = disclosure_task(
        "denominator", "Tổng nợ", "Tổng nợ", operation="lookup",
        time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={"scope": "separate", "unit": "đồng"},
    )
    calculation = disclosure_task(
        "calculation", "Tổng nợ", question, operation="calculate",
        depends_on=["numerator", "denominator"], constraints={"unit": "%"},
        parameters={"formula": "percent_of_total", "operands": ["numerator", "denominator"]},
    )
    extra = [{**calculation, "task_id": "other_calculation"}] if numerator_variant == "shared" else []

    plan = await interpret_question(
        question, DISCLOSURE_CATALOG, "owner", Gateway(numerator, denominator, calculation, *extra),
    )

    assert plan.tasks[0].constraints.unit == (None if numerator_variant == "amount" else "phần trăm")
    assert plan.tasks[1].constraints.unit == "đồng"
    assert plan.tasks[2].constraints.unit == "%"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("qualifier", "other_calculation", "target_repeats_qualifier", "expected"),
    [
        ("Tính độ lớn khoản lỗ", False, False, "loss_margin"),
        ("Dùng giá trị tuyệt đối của khoản lỗ", False, False, "loss_margin"),
        ("Giữ nguyên dấu của tỷ lệ", False, False, "percent_of_total"),
        ("Không lấy giá trị tuyệt đối của khoản lỗ", False, False, "percent_of_total"),
        ("Tính độ lớn khoản lỗ. Tỷ lệ phải có dấu", False, False, "percent_of_total"),
        ("Tính độ lớn khoản lỗ", True, False, "percent_of_total"),
        ("Tính độ lớn khoản lỗ", True, True, "loss_margin"),
    ],
)
async def test_loss_magnitude_requires_explicit_user_qualification(
    qualifier, other_calculation, target_repeats_qualifier, expected,
):
    report = "Theo BCTC AAA ngày 30/06/2025"
    loss_share = "Khoản lỗ khác chiếm bao nhiêu phần trăm doanh thu thuần?"
    debt_share = "Nợ ngắn hạn chiếm bao nhiêu phần trăm tổng nợ?"
    question = f"{report}, {loss_share} {qualifier}."
    if other_calculation:
        question += f" {debt_share}"
    sources = [
        disclosure_task(
            source_id, metric, metric, operation="lookup",
            time_scope={"kind": "date", "date": "2025-06-30"},
        )
        for source_id, metric in [("loss", "Lỗ khác"), ("revenue", "Doanh thu thuần")]
    ]
    calculation = disclosure_task(
        "loss_share", "Lỗ khác",
        f"{loss_share} {qualifier}" if target_repeats_qualifier else loss_share,
        operation="calculate", depends_on=["loss", "revenue"],
        parameters={"formula": "percent_of_total", "operands": ["loss", "revenue"]},
    )
    extra = [
        disclosure_task(
            "debt_share", "Nợ ngắn hạn", debt_share, operation="calculate",
            metrics=["Nợ ngắn hạn", "Tổng nợ"],
            parameters={"formula": "percent_of_total", "operands": ["Nợ ngắn hạn", "Tổng nợ"]},
        ),
    ] if other_calculation else []

    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(*sources, calculation, *extra))

    assert plan.tasks[2].parameters.formula == expected
    assert plan.tasks[2].parameters.operands == ["loss", "revenue"]
    if other_calculation:
        assert plan.tasks[3].parameters.formula == "percent_of_total"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("duration", "years", "expected"),
    [
        ("lũy kế 9 tháng", "2026 tăng bao nhiêu so với cùng kỳ 2025", ("2026", "2025")),
        ("lũy kế chín tháng", "2025 chênh lệch bao nhiêu so với 2026", ("2025", "2026")),
    ],
)
async def test_financial_note_calculation_binds_section_and_cumulative_operands(
    duration, years, expected,
):
    question = f"Theo mục V.24 của BCTC AAA quý III/2026, phí lãi vay {duration} năm {years}?"
    task = disclosure_task(
        "difference", "Phí lãi vay ngân hàng", question,
        operation="calculate",
        constraints={"document_id": "aaa-report", "table": "notes", "row_code": "V.24"},
        field_provenance=[{"field": "constraints.row_code", "source": "proposal"}],
        time_scope={
            "kind": "comparison",
            "intervals": [
                {"start": "2025-01-01", "end": "2025-09-30"},
                {"start": "2026-01-01", "end": "2026-09-30"},
            ],
        },
        parameters={"comparison": "difference", "formula": "subtract"},
    )
    gateway = CorrectionGateway(task)
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)

    result, = plan.tasks
    assert result.constraints.section_ref == "V.24"
    assert result.constraints.row_code is None
    assert result.constraints.document_id == "aaa-report"
    assert result.parameters.operands == [f"{year}-09-30" for year in expected]
    assert [item.start.isoformat() for item in result.time_scope.intervals] == [
        f"{year}-01-01" for year in expected
    ]
    assert result.field_provenance[0].field == "constraints.section_ref"
    assert result.field_provenance[0].source == "explicit_user"
    assert gateway.debits == [("owner", 1)]


@pytest.mark.asyncio
async def test_financial_note_keeps_explicit_distinct_row_code():
    question = "Theo mục V.26 BCTC AAA, số liệu ở mã dòng 310 là bao nhiêu?"
    task = disclosure_task(
        "note", "mã dòng 310", question, operation="lookup",
        constraints={"document_id": "aaa-report", "section_ref": "v. 26", "row_code": "310"},
    )
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(task))
    assert plan.tasks[0].constraints.section_ref == "V.26"
    assert plan.tasks[0].constraints.row_code == "310"


@pytest.mark.asyncio
@pytest.mark.parametrize(("label", "expected"), [
    ("mệnh giá cổ phiếu đang lưu hành", "narrative"),
    ("mệnh giá mỗi trái phiếu", "narrative"),
    ("tổng mệnh giá trái phiếu đang lưu hành", "lookup"),
    ("doanh thu thuần", "lookup"),
])
async def test_reported_security_denomination_uses_prose_with_edition_unchanged(label, expected):
    question = f"Theo mục V.19 của BCTC riêng AAA, {label} là bao nhiêu? Dẫn dòng nguồn."
    proposed = disclosure_task(
        "printed", label, question, operation="lookup",
        constraints={"document_id": "aaa-report", "scope": "separate", "section_ref": "V.19"},
    )
    result = (await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(proposed))).tasks[0]
    assert result.operation == expected
    assert result.constraints.document_id == "aaa-report"
    assert result.constraints.section_ref == "V.19"
    assert result.time_scope == TimeScope.model_validate(proposed["time_scope"])


@pytest.mark.asyncio
@pytest.mark.parametrize("phrase", ["mục V.26", "trong V.26", "V.26"])
async def test_financial_note_accepts_dotted_roman_reference_without_a_section_prefix(phrase):
    question = f"Các loại thuế và thuế suất {phrase} theo BCTC AAA?"
    task = disclosure_task(
        "note", "Thuế suất", question,
        constraints={"document_id": "aaa-report", "section_ref": "V.26"},
    )
    gateway = CorrectionGateway(task)
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)
    assert plan.tasks[0].constraints.section_ref == "V.26"
    assert gateway.debits == [("owner", 1)]


@pytest.mark.parametrize("phrase", ["không lấy mục V.26", "loại trừ V.26", "mã dòng V.26", "ngày 26.05.2026"])
def test_excluded_or_non_section_references_are_not_bound(phrase):
    from app.contexts.query.infrastructure.query_interpreter import _note_sections

    assert not _note_sections(phrase)


@pytest.mark.asyncio
@pytest.mark.parametrize(("suffix", "continues"), [("", True), (" của năm 2025", False)])
async def test_short_note_followup_can_reuse_the_single_recent_cited_report(suffix, continues):
    question = "Các loại thuế và thuế suất trong V.26" + suffix
    task = disclosure_task(
        "note", "Thuế suất", question, entities=[], constraints={},
        time_scope={"kind": "unspecified"}, missing_fields=["entity"],
    )
    raw = json.dumps({"version": "finagent-query-plan-v1", "action": "clarify", "tasks": [task],
                      "clarification": {"fields": ["entity"], "question": "Công ty nào?"}})
    history = [{"question": "BCTC AAA nói gì?", "financial_report_id": "aaa-report"}]
    gateway = CorrectionGateway(raw)

    plan = await interpret_question(question, {**DISCLOSURE_CATALOG, "history": history}, "owner", gateway)

    assert plan.action == ("execute" if continues else "clarify")
    assert plan.tasks[0].constraints.document_id == ("aaa-report" if continues else None)
    assert gateway.debits == [("owner", 1)]


@pytest.mark.asyncio
@pytest.mark.parametrize("valid_retry", [True, False])
async def test_financial_material_proposal_is_sent_back_once_and_revalidated(valid_retry):
    question = "Trong BCTC AAA quý III/2026, tài sản cố định hữu hình dùng vào việc gì?"
    corrected = disclosure_task("collateral", "Tài sản cố định hữu hình", question)
    invalid = {
        **corrected,
        "constraints": {**corrected["constraints"], "table": "cash_flow"},
        "field_provenance": [{"field": "constraints.table", "source": "proposal"}],
    }
    gateway = CorrectionGateway(invalid, corrected if valid_retry else invalid)
    if valid_retry:
        plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)
        assert plan.tasks[0].operation == "narrative"
        assert plan.tasks[0].constraints.table is None
    else:
        with pytest.raises(InterpretationError, match="collateral.*constraints.table"):
            await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)
    assert len(gateway.inputs) == 2
    assert gateway.inputs[1]["question"] == question
    assert "collateral [constraints.table]" in gateway.inputs[1]["plan_correction"]
    assert gateway.debits == [("owner", 1), ("owner", 1)]


@pytest.mark.asyncio
async def test_expression_correction_requires_final_roe_and_grounds_opening_date():
    question = (
        "ROE sáu tháng 2025 của AAA là bao nhiêu, tính lãi sau thuế chia cho vốn chủ sở hữu "
        "bình quân đầu và cuối kỳ?"
    )
    context = {
        **CATALOG,
        "documents": [{
            "id": "aaa-half", "ticker": "AAA", "scope": "separate",
            "edition_end": "2025-06-30", "instant_dates": ["2024-12-31", "2025-06-30"],
        }],
    }
    lookup = {
        "task_id": "return_on_equity", "service": "financial", "operation": "lookup",
        "interpreted_question": question, "metrics": ["Lãi sau thuế"],
        "entities": [{"mention": "AAA", "ticker": "AAA"}],
        "constraints": {"document_id": "aaa-half", "scope": "separate"},
        "time_scope": {"kind": "date_range", "start": "2025-01-01", "end": "2025-06-30"},
    }
    expression = {
        "inputs": [
            {"id": key, "metric": "Vốn chủ sở hữu", "time_scope": {"kind": "date", "date": day}}
            for key, day in (("opening", "2025-01-01"), ("closing", "2025-06-30"))
        ] + [{"id": "income", "metric": "Lãi sau thuế", "time_scope": lookup["time_scope"]}],
        "steps": [
            {"id": "average", "op": "mean", "args": ["opening", "closing"]},
            {"id": "roe", "op": "percent_of_total", "args": ["income", "average"]},
        ],
        "result": "roe", "result_unit": "percent",
    }
    for leaf in expression["inputs"]:
        scope = leaf.pop("time_scope")
        leaf["period"] = scope.get("date") or f"{scope['start']}/{scope['end']}"
    first = {"scope": "separate", "expression": {
        **expression, "inputs": expression["inputs"][:2],
        "steps": expression["steps"][:1], "result": "average", "result_unit": "vnd",
    }}
    second = {"scope": "separate", "expression": expression}
    gateway = CorrectionGateway(json.dumps(first), json.dumps(second))

    plan = await interpret_question(question, context, "owner", gateway)

    assert len(gateway.inputs) == 2
    assert "mean(opening balance, closing balance)" in gateway.inputs[1]["plan_correction"]
    assert plan.tasks[0].expression.result == "roe"
    assert plan.tasks[0].expression.inputs[0].time_scope.date.isoformat() == "2024-12-31"
    assert plan.tasks[0].expression.inputs[2].time_scope.start.isoformat() == "2025-01-01"


@pytest.mark.asyncio
async def test_expression_compares_financial_income_less_signed_expenses_in_matching_quarters():
    question = (
        "Riêng quý III/2025, lấy doanh thu tài chính trừ chi phí tài chính của AAA theo báo cáo "
        "riêng thì còn bao nhiêu? So với cùng quý 2024 tăng hay giảm bao nhiêu đồng?"
    )
    context = {
        **CATALOG,
        "documents": [{"id": "aaa-q3", "ticker": "AAA", "scope": "separate",
                       "edition_end": "2025-09-30"}],
    }
    expression = {
        "inputs": [
            {"id": f"{key}{year}", "metric": metric,
             "period": f"{year}-07-01/{year}-09-30"}
            for year in (2025, 2024)
            for key, metric in (("income", "Doanh thu tài chính"), ("expense", "Chi phí tài chính"))
        ],
        "steps": [
            {"id": "current", "op": "subtract", "args": ["income2025", "expense2025"]},
            {"id": "prior", "op": "subtract", "args": ["income2024", "expense2024"]},
            {"id": "change", "op": "subtract", "args": ["current", "prior"]},
        ],
        "result": "change", "result_unit": "vnd",
    }
    wrong_period = deepcopy(expression)
    wrong_period["inputs"][2]["period"] = wrong_period["inputs"][3]["period"] = (
        "2024-01-01/2024-09-30"
    )
    gateway = CorrectionGateway(*(
        json.dumps({"scope": "separate", "expression": formula})
        for formula in (wrong_period, expression)
    ))

    plan = await interpret_question(question, context, "owner", gateway)

    assert len(gateway.inputs) == 2
    assert gateway.inputs[0]["required_periods_current_then_prior"] == [
        "2025-07-01/2025-09-30", "2024-07-01/2024-09-30",
    ]
    assert plan.tasks[0].expression.result == "change"
    assert plan.tasks[0].constraints.document_id == "aaa-q3"
    assert {leaf.table for leaf in plan.tasks[0].expression.inputs} == {"income_statement"}
    assert all(leaf.row_code is None for leaf in plan.tasks[0].expression.inputs)


@pytest.mark.asyncio
@pytest.mark.parametrize("mistake", ["same_extent", "rate_difference", "swapped", "wrong_metric"])
async def test_derived_half_year_margin_requires_source_amounts_before_ratios(mistake):
    question = (
        "Trong BCTC tổng hợp AAA quý III/2026, biên lợi nhuận gộp riêng quý III cao hơn "
        "hay thấp hơn sáu tháng đầu năm? Dùng lũy kế 9 tháng trừ quý III để suy ra sáu tháng đầu năm."
    )
    context = {
        **CATALOG,
        "documents": [
            {"id": "aaa-combined", "ticker": "AAA", "scope": "combined", "edition_end": "2026-09-30"},
            {"id": "aaa-own", "ticker": "AAA", "scope": "separate", "edition_end": "2026-09-30"},
        ],
    }
    ytd = "2026-01-01/2026-09-30"
    quarter = "2026-07-01/2026-09-30"
    expression = {
        "inputs": [
            {"id": key, "metric": metric, "period": period}
            for key, metric, period in (
                ("gross_ytd", "Lợi nhuận gộp", ytd), ("sales_ytd", "Doanh thu thuần", ytd),
                ("gross_q3", "Lợi nhuận gộp", quarter), ("sales_q3", "Doanh thu thuần", quarter),
            )
        ],
        "steps": [
            {"id": "gross_h1", "op": "period_difference", "args": ["gross_ytd", "gross_q3"]},
            {"id": "sales_h1", "op": "period_difference", "args": ["sales_ytd", "sales_q3"]},
            {"id": "quarter", "op": "percent_of_total", "args": ["gross_q3", "sales_q3"]},
            {"id": "first_half", "op": "percent_of_total", "args": ["gross_h1", "sales_h1"]},
            {"id": "delta", "op": "percentage_point_difference", "args": ["quarter", "first_half"]},
        ],
        "result": "delta", "result_unit": "percentage_point",
    }
    invalid = deepcopy(expression)
    if mistake == "same_extent":
        invalid["inputs"][0]["period"] = quarter
    elif mistake == "rate_difference":
        invalid["steps"] = [
            {"id": "quarter", "op": "percent_of_total", "args": ["gross_q3", "sales_q3"]},
            {"id": "first_half", "op": "percent_of_total", "args": ["gross_ytd", "sales_ytd"]},
            invalid["steps"][-1],
        ]
    elif mistake == "swapped":
        invalid["steps"][-1]["args"].reverse()
    else:
        invalid["inputs"][0]["metric"] = "Lợi nhuận sau thuế"
    gateway = CorrectionGateway(*(
        json.dumps({"scope": "separate", "expression": formula})
        for formula in (invalid, expression)
    ))

    plan = await interpret_question(question, context, "owner", gateway)

    assert len(gateway.inputs) == 2
    assert gateway.inputs[0]["required_input_periods_ytd_then_trailing"] == [ytd, quarter]
    assert "H1 gross profit" in gateway.inputs[1]["plan_correction"]
    [task] = plan.tasks
    assert task.constraints.document_id == "aaa-combined"
    assert {leaf.table for leaf in task.expression.inputs} == {"income_statement"}
    assert task.expression.result == "delta"


@pytest.mark.parametrize("variant", ["untrusted_value", "forward_reference", "unused_input", "script"])
def test_expression_has_only_sourced_inputs_and_connected_bounded_steps(variant):
    question = "CAGR lãi sau thuế của AAA là bao nhiêu?"
    spans = [
        {"kind": "date_range", "start": f"{year}-01-01", "end": f"{year}-06-30"}
        for year in (2024, 2025)
    ]
    expression = {
        "inputs": [
            {"id": f"p{index}", "metric": "Lãi sau thuế", "time_scope": span}
            for index, span in enumerate(spans)
        ],
        "steps": [{"id": "growth", "op": "cagr", "args": ["p1", "p0"]}],
        "result": "growth", "result_unit": "percent",
    }
    if variant == "untrusted_value":
        expression["inputs"][0]["value"] = "500"
    elif variant == "forward_reference":
        expression["steps"][0]["args"] = ["growth", "p0"]
    elif variant == "unused_input":
        expression["inputs"].append({**expression["inputs"][0], "id": "unused"})
    elif variant == "script":
        expression["steps"][0]["op"] = "(p1/p0-1)*100"
    task = {
        "task_id": "cagr", "service": "financial", "operation": "calculate",
        "interpreted_question": question, "expression": expression,
    }

    with pytest.raises(FinancialPlanCorrection, match="expression"):
        _interpreted_plan(json.dumps({"action": "execute", "tasks": [task]}), question, None,
                          financial_request=True)


@pytest.mark.asyncio
async def test_financial_duration_does_not_infer_unmatched_calendar_bounds():
    question = "Lũy kế 9 tháng 2026 phí lãi vay AAA tăng bao nhiêu so với cùng kỳ 2025?"
    invalid = disclosure_task(
        "difference", "Phí lãi vay", question, operation="calculate",
        time_scope={
            "kind": "comparison",
            "intervals": [
                {"start": "2025-07-01", "end": "2025-09-30"},
                {"start": "2026-07-01", "end": "2026-09-30"},
            ],
        },
        parameters={"comparison": "difference", "formula": "subtract"},
    )
    gateway = CorrectionGateway(invalid, invalid)
    with pytest.raises(InterpretationError, match="parameters.operands"):
        await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)
    assert len(gateway.inputs) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["calculate", "compare"])
async def test_financial_subtraction_comparison_repairs_missing_operand_order(operation):
    question = "Cuối tháng 9/2025, nợ dài hạn theo BCTC riêng AAA tăng bao nhiêu so với đầu năm?"
    original = disclosure_task(
        "difference", "Nợ dài hạn", question, operation=operation,
        time_scope={
            "kind": "comparison", "intervals": [{"date": "2025-01-01"}, {"date": "2025-09-30"}],
        },
        parameters={"comparison": "difference", "formula": "subtract"},
    )
    expected = ["2025-09-30", "2025-01-01"]
    corrected = {**original, "parameters": {**original["parameters"], "operands": expected}}
    gateway = CorrectionGateway(original, corrected)

    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)

    assert len(gateway.inputs) == 2
    assert "parameters.operands" in gateway.inputs[1]["plan_correction"]
    assert "Available interval keys are ['2025-01-01', '2025-09-30']" in (
        gateway.inputs[1]["plan_correction"]
    )
    calculation = plan.tasks[0]
    assert calculation.operation == "calculate"
    assert calculation.parameters.operands == expected
    assert [interval.date.isoformat() for interval in calculation.time_scope.intervals] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("duration", [False, True])
async def test_financial_interval_schema_correction_explains_conflict_before_retry(duration):
    question = (
        "Theo BCTC riêng AAA, lợi nhuận lũy kế chín tháng 2026 tăng bao nhiêu so với cùng kỳ 2025?"
        if duration else
        "Theo BCTC riêng AAA, nợ dài hạn cuối tháng 9/2025 tăng bao nhiêu so với đầu năm?"
    )
    intervals = (
        [{"start": "2026-01-01", "end": "2026-09-30"},
         {"start": "2025-01-01", "end": "2025-09-30"}]
        if duration else
        [{"date": "2025-09-30"}, {"date": "2025-01-01"}]
    )
    expected = [item.get("date") or item["end"] for item in intervals]
    corrected = disclosure_task(
        "difference", "Lợi nhuận" if duration else "Nợ dài hạn", question,
        operation="calculate", time_scope={"kind": "comparison", "intervals": intervals},
        parameters={"formula": "subtract", "comparison": "difference", "operands": expected},
    )
    conflicting = {"date": expected[0], "start": intervals[0].get("start", "2025-01-01"),
                   "end": expected[0]}
    invalid = {**corrected, "time_scope": {
        "kind": "comparison",
        "intervals": [conflicting, intervals[1]],
    }}
    gateway = CorrectionGateway(invalid, corrected)

    result = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)

    correction = gateway.inputs[1]["plan_correction"]
    assert "tasks.0.time_scope.intervals.0 (value_error)" in correction
    assert "Use an exact date or a date interval, not both" in correction
    assert result.tasks[0].parameters.operands == expected
    assert all((item.date is None) == duration for item in result.tasks[0].time_scope.intervals)
    assert gateway.debits == [("owner", 1), ("owner", 1)]


@pytest.mark.asyncio
async def test_invalid_news_task_gets_one_schema_correction():
    question = "Theo bài CafeF ngày 29/11/2026, FPT mở văn phòng mới ở đâu?"
    corrected = {"task_id": "news", "service": "news", "operation": "latest",
                 "interpreted_question": question, "time_scope": {"kind": "date", "date": "2026-11-29"}}
    gateway = CorrectionGateway({**corrected, "quote_kind": "daily_close"}, corrected)

    plan = await interpret_question(question, CATALOG, "owner", gateway)

    assert plan.tasks[0].service == "news" and plan.tasks[0].quote_kind == "unspecified"
    assert "Only a Market task may request a quote kind" in gateway.inputs[1]["plan_correction"]
    assert len(gateway.inputs) == 2


def test_unrecognized_schema_validator_message_is_not_exposed_to_plan_correction():
    from pydantic import ValidationError

    error = ValidationError.from_exception_data("QueryPlan", [{
        "type": "value_error", "loc": ("tasks", 0, "time_scope"),
        "input": {"date": "SENSITIVE_INPUT"},
        "ctx": {"error": ValueError("SENSITIVE_VALIDATOR_MESSAGE")},
    }])

    assert _schema_error_summary(error) == "tasks.0.time_scope (value_error)"


@pytest.mark.asyncio
async def test_financial_side_by_side_comparison_does_not_require_subtraction_operands():
    question = "Đặt cạnh nhau nợ dài hạn cuối tháng 9/2025 và đầu năm theo BCTC riêng AAA."
    comparison = disclosure_task(
        "compare", "Nợ dài hạn", question, operation="compare",
        time_scope={
            "kind": "comparison", "intervals": [{"date": "2025-09-30"}, {"date": "2025-01-01"}],
        },
        parameters={"comparison": "side_by_side"},
    )

    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(comparison))

    assert plan.tasks[0].operation == "compare"
    assert not plan.tasks[0].parameters.operands


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_output", ["json", "field"])
async def test_financial_malformed_plan_has_one_safe_repair(bad_output):
    question = "Theo BCTC AAA, thuyết minh giải thích việc gì?"
    good = disclosure_task("note", "giải thích", question)
    if bad_output == "json":
        bad = '{"tasks": ["SENSITIVE_SENTINEL"'
        expected = "invalid JSON"
    else:
        bad = {
            **good,
            "constraints": {
                **good["constraints"], "unit": ["SENSITIVE_SENTINEL"],
                "SENSITIVE_FIELD": "SENSITIVE_SENTINEL",
            },
        }
        expected = "tasks.0.constraints.unit (string_type)"
    gateway = CorrectionGateway(bad, good)

    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)

    correction = gateway.inputs[1]["plan_correction"]
    assert expected in correction
    assert "SENSITIVE" not in correction
    assert plan.original_question == question
    assert plan.tasks[0].constraints.document_id == "aaa-report"
    assert gateway.debits == [("owner", 1), ("owner", 1)]


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [True, False])
@pytest.mark.parametrize("relative_question", [True, False])
async def test_financial_subtraction_repairs_percent_flag_only_for_absolute_request(
    linked, relative_question,
):
    result_unit = " phần trăm" if relative_question else ""
    question = (
        f"Phí lãi vay lũy kế 9 tháng 2026 của AAA tăng bao nhiêu{result_unit} so với cùng kỳ 2025?"
    )
    sources = [
        disclosure_task(
            key, "Phí lãi vay", question, operation="lookup",
            time_scope={"kind": "date_range", "start": f"{year}-01-01", "end": f"{year}-09-30"},
        )
        for key, year in (("before", 2025), ("after", 2026))
    ]
    operands = ["before", "after"] if linked else ["2025-09-30", "2026-09-30"]
    calculation = disclosure_task(
        "difference", "Phí lãi vay", question, operation="calculate",
        depends_on=operands if linked else [],
        parameters={"formula": "subtract", "comparison": "percent_change", "operands": operands},
        time_scope={
            "kind": "comparison",
            "intervals": [
                {"start": "2025-01-01", "end": "2025-09-30"},
                {"start": "2026-01-01", "end": "2026-09-30"},
            ],
        },
    )
    gateway = Gateway(*(sources if linked else []), calculation)
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)
    parameters = plan.tasks[-1].parameters
    if relative_question:
        assert parameters.comparison == "percent_change"
        assert parameters.formula == "percent_change"
        assert parameters.operands == operands
    else:
        assert parameters.comparison == "difference"
        assert parameters.operands == operands[::-1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entity_id", "question", "is_rebound"),
    [
        ("aaa-report", "Trong BCTC AAA, tài sản thế chấp là gì?", True),
        ("bbb-report", "Trong BCTC AAA, tài sản thế chấp là gì?", False),
        ("aaa-report", "Trong BCTC AAA và BBB, tài sản thế chấp là gì?", False),
    ],
)
async def test_financial_report_id_rebind_requires_unique_literal_same_issuer(
    entity_id, question, is_rebound,
):
    context = {
        **DISCLOSURE_CATALOG,
        "documents": [
            *DISCLOSURE_CATALOG["documents"],
            {"id": "bbb-report", "ticker": "BBB", "scope": "separate"},
        ],
    }
    task = disclosure_task(
        "collateral", "Tài sản thế chấp", question,
        entities=[{"mention": "AAA", "entity_id": entity_id}],
    )
    gateway = CorrectionGateway(task, task)
    if is_rebound:
        plan = await interpret_question(question, context, "owner", gateway)
        assert plan.tasks[0].entities[0].entity_id == "AAA"
        assert plan.tasks[0].constraints.document_id == "aaa-report"
        assert len(gateway.inputs) == 1
    else:
        with pytest.raises(InterpretationError, match="constraints.document_id"):
            await interpret_question(question, context, "owner", gateway)
        assert len(gateway.inputs) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cause", "service"),
    [
        (
            "Báo cáo có nói rõ nguyên nhân là tăng dự trữ bắt buộc không?",
            "financial",
        ),
        ("Báo chí có giải thích nguyên nhân tăng dự trữ bắt buộc không?", "news"),
        ("BCTC này nêu rõ nguyên nhân tăng dự trữ bắt buộc không?", "financial"),
    ],
)
async def test_financial_difference_routes_cause_to_the_requested_source(cause, service):
    amount = (
        "Tiền gửi NHNN từ BCTC riêng AAA tăng bao nhiêu triệu đồng "
        "giữa 31/12/2024 và 31/12/2025?"
    )
    tasks = [
        disclosure_task(
            "difference",
            "Tiền gửi NHNN",
            amount,
            operation="lookup",
            time_scope={
                "kind": "comparison",
                "intervals": [{"date": "2024-12-31"}, {"date": "2025-12-31"}],
            },
            parameters={
                "comparison": "difference", "formula": "subtract",
                "operands": ["Tiền gửi NHNN"] * 2,
            },
        ),
        disclosure_task(
            "cause",
            "Lý do tăng tiền gửi tại Ngân hàng Nhà nước",
            cause,
            service="news",
            operation="verify",
            constraints={"source_mode": "saved"},
            time_scope={"kind": "unspecified"},
            unverified_hints=["Tăng dự trữ bắt buộc"],
        ),
    ]
    plan = await interpret_question(
        f"{amount} {cause}", DISCLOSURE_CATALOG, "owner", Gateway(*tasks),
    )

    difference, explanation = plan.tasks
    assert difference.operation == "calculate"
    assert difference.parameters.operands == ["2025-12-31", "2024-12-31"]
    assert explanation.service == service
    if service == "financial":
        assert explanation.operation == "narrative"
        assert explanation.time_scope.kind == "unspecified"
        assert explanation.constraints.document_id == "aaa-report"
        assert explanation.constraints.scope == "separate"
        assert not explanation.unverified_hints
    else:
        assert explanation.operation == "verify"
        assert explanation.constraints.source_mode == "saved"


@pytest.mark.asyncio
@pytest.mark.parametrize(("explicit_news", "anchor_operation"), [
    (False, "narrative"), (False, "lookup"), (True, "narrative"),
])
async def test_trailing_edition_selects_disclosure_source_without_losing_content(explicit_news, anchor_operation):
    content = "Giả sử tui có 1.000 cổ AAA, đợt cổ tức năm 2024 nhận thêm mấy cổ? Chốt hôm nào?"
    source = "Xem giúp tui bản công ty mẹ nửa đầu 2025."
    question = f"{content} {source}"
    if explicit_news:
        question = f"{content} Tìm tin trên web để kiểm lại. {source}"
    tasks = [
        disclosure_task("news1", "cổ tức", "Tìm đợt trả cổ tức năm 2024 của AAA",
                        service="news", operation="impact", constraints={}),
        disclosure_task("news2", "chốt danh sách", "AAA chốt danh sách ngày nào",
                        service="news", operation="latest", constraints={}),
        disclosure_task("report", "Báo cáo", "Xem bản báo cáo công ty mẹ nửa đầu 2025 của AAA",
                        operation=anchor_operation, **({"metrics": []} if anchor_operation == "lookup" else {}),
                        time_scope={"kind": "calendar_period", "start": "2025-01-01",
                                    "end": "2025-06-30", "expression": "nửa đầu 2025"}),
    ]
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(*tasks))

    if explicit_news:
        assert [task.service for task in plan.tasks] == ["news", "news", "financial"]
        return
    task, = plan.tasks
    assert (task.service, task.operation) == ("financial", "narrative")
    assert task.interpreted_question == question and "1.000 cổ" in task.financial_search_query
    assert task.constraints.document_id == "aaa-report" and task.constraints.scope == "separate"
    assert task.time_scope.end.isoformat() == "2025-06-30"


@pytest.mark.asyncio
async def test_report_directive_distinguishes_disclosure_year_from_book_period():
    question = "Cổ tức năm 2024 của AAA chốt khi nào? Xem báo cáo riêng nửa đầu 2025."
    lookup = disclosure_task("report", "cổ tức", "Cổ tức năm 2024 của AAA chốt khi nào?",
                             time_scope={"kind": "date", "date": "2024-01-01"})
    doc = {
        **DISCLOSURE_CATALOG["documents"][0], "title": "Báo cáo công ty mẹ 6 tháng 2025",
        "report_period": {"kind": "duration", "start": "2025-01-01", "end": "2025-06-30"},
    }
    context = {**DISCLOSURE_CATALOG, "documents": [doc]}
    plan = await interpret_question(question, context, "owner", Gateway(lookup))
    assert plan.tasks[0].time_scope.kind == "date_range"
    assert plan.tasks[0].time_scope.end.isoformat() == "2025-06-30"
    assert plan.tasks[0].interpreted_question == question


@pytest.mark.asyncio
async def test_explicit_edition_does_not_require_model_to_create_separate_source_task():
    question = "Cổ tức năm 2024 của AAA chốt khi nào? Xem báo cáo riêng nửa đầu 2025."
    news = disclosure_task("date", "cổ tức", "Cổ tức năm 2024 của AAA chốt khi nào?",
                           service="news", operation="latest", constraints={}, metrics=[])
    doc = {
        **DISCLOSURE_CATALOG["documents"][0], "title": "Báo cáo công ty mẹ 6 tháng 2025",
        "report_period": {"kind": "duration", "start": "2025-01-01", "end": "2025-06-30"},
    }
    context = {**DISCLOSURE_CATALOG, "documents": [doc]}
    plan = await interpret_question(question, context, "owner", Gateway(news))
    assert (plan.tasks[0].service, plan.tasks[0].operation) == ("financial", "narrative")
    assert plan.tasks[0].constraints.document_id == "aaa-report"
    assert plan.tasks[0].interpreted_question == question


@pytest.mark.asyncio
async def test_group_comparison_uses_pinned_consolidated_scope_for_casual_group_term():
    question = "Tiền và tương đương tiền nếu tính cả nhóm AAA tại 30/06/2025 là bao nhiêu?"
    source = disclosure_task("cash", "Tiền và tương đương tiền", question, operation="lookup",
                             constraints={"scope": "combined", "document_id": "aaa-group"},
                             time_scope={"kind": "date", "date": "2025-06-30"})
    doc = {"id": "aaa-group", "ticker": "AAA", "scope": "consolidated"}
    context = {**DISCLOSURE_CATALOG, "documents": [doc]}
    plan = await interpret_question(question, context, "owner", Gateway(source))
    assert plan.tasks[0].constraints.scope == "consolidated"


@pytest.mark.asyncio
@pytest.mark.parametrize(("prefix", "expected"), [
    ("Trong bảng ở thuyết minh số 4", True),
    ("So sánh thuyết minh số 4 với thuyết minh số 5", False),
    ("Dùng thuyết minh số 4, không dùng thuyết minh số 5", False),
    ("Trong bảng", False),
])
async def test_note_lookup_grounds_proposed_section_in_unambiguous_request(prefix, expected):
    from app.contexts.query.infrastructure.query_interpreter import FinancialPlanCorrection

    question = f"{prefix} của báo cáo riêng bán niên 2026 AAA, tại 30/06/2026, tiền gửi ngân hàng là bao nhiêu?"
    task = disclosure_task(
        "note", "Tiền gửi ngân hàng", question, operation="lookup",
        time_scope={"kind": "date", "date": "2026-06-30"},
        constraints={"document_id": "aaa-report", "scope": "separate", "table": "notes", "section_ref": "6"},
    )
    if not expected:
        with pytest.raises(FinancialPlanCorrection, match="note section named"):
            await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(task))
        return
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(task))
    [actual] = plan.tasks
    assert actual.constraints.section_ref == "4"
    assert actual.constraints.document_id == "aaa-report"
    assert actual.metrics == ["Tiền gửi ngân hàng"]
    [provenance] = [item for item in actual.field_provenance if item.field == "constraints.section_ref"]
    assert (provenance.source, provenance.evidence) == ("explicit_user", "4")


@pytest.mark.asyncio
@pytest.mark.parametrize("ask_for_heading", [False, True])
async def test_numbered_note_lookup_drops_only_an_unrequested_compound_heading(ask_for_heading):
    labels = ["Tiền gửi ngân hàng", "Các khoản tương đương tiền"]
    heading = "Tiền và các khoản tương đương tiền"
    question = (
        "Trong thuyết minh 4 của BCTC riêng AAA tại 30/06/2026, "
        "Tiền gửi ngân hàng và Các khoản tương đương tiền lần lượt là bao nhiêu?"
    )
    if ask_for_heading:
        question += f" Cho biết thêm số dư của {heading}."
    task = disclosure_task(
        "note_rows", heading, "Tra bảng trong thuyết minh 4 của báo cáo riêng AAA",
        operation="lookup", metrics=[heading, *labels],
        time_scope={"kind": "date", "date": "2026-06-30"},
        constraints={"document_id": "aaa-report", "scope": "separate", "table": "notes", "section_ref": "4"},
    )
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(task))
    assert plan.tasks[0].metrics == ([heading, *labels] if ask_for_heading else labels)


@pytest.mark.asyncio
@pytest.mark.parametrize("rewritten_metric", ["Tiền và các khoản tương đương tiền", "Tiền"])
@pytest.mark.parametrize(("question", "grounded"), [
    (
        "Trong bảng ở thuyết minh số 4 của báo cáo riêng bán niên 2026 AAA, tại 30/06/2026, "
        "tiền gửi ngân hàng và các khoản tương đương tiền lần lượt là bao nhiêu?",
        ["tiền gửi ngân hàng", "các khoản tương đương tiền"],
    ),
    (
        "Từ thuyết minh 4 của BCTC riêng bán niên 2026 AAA, tra cột 30/06/2026 và trả lần lượt "
        "hai dòng Tiền gửi ngân hàng, Các khoản tương đương tiền. Ghi đơn vị đồng cho mỗi số.",
        ["Tiền gửi ngân hàng", "Các khoản tương đương tiền"],
    ),
    (
        "Từ thuyết minh 4 của BCTC riêng bán niên 2026 AAA, tra cột 30/06/2026 và trả lần lượt "
        "hai dòng Tiền và các khoản tương đương tiền, Các khoản tương đương tiền.",
        None,
    ),
    (
        "Trong thuyết minh 4 của BCTC riêng AAA tại 30/06/2026, tiền gửi ngân hàng và tiền đang chuyển "
        "và các khoản tương đương tiền lần lượt là bao nhiêu?",
        None,
    ),
    (
        "Trong thuyết minh 4 của BCTC riêng AAA tại 30/06/2026, "
        "Tiền và Các khoản tương đương tiền lần lượt là bao nhiêu?",
        None,
    ),
])
async def test_numbered_note_lookup_recovers_ordered_rows_without_replacing_literal_metrics(
    question, grounded, rewritten_metric,
):
    stale = [rewritten_metric, "Các khoản tương đương tiền"]
    planned_question = f"Tra {' và '.join(stale)} trong thuyết minh 4 của báo cáo riêng AAA"
    task = disclosure_task(
        "note_rows", stale[0], planned_question,
        operation="lookup", metrics=stale, financial_search_query=stale[0],
        time_scope={"kind": "date", "date": "2026-06-30"},
        constraints={"document_id": "aaa-report", "scope": "separate", "table": "notes", "section_ref": "4"},
    )
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(task))
    actual, = plan.tasks

    assert plan.action == "execute"
    assert actual.metrics == (grounded or stale)
    assert actual.constraints.document_id == "aaa-report"
    assert actual.constraints.scope == "separate"
    assert actual.constraints.section_ref == "4"
    assert actual.time_scope.date.isoformat() == "2026-06-30"
    if grounded:
        assert actual.interpreted_question == question
        assert actual.financial_search_query is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("question", "grounded"), [
    (
        "Theo BCTC riêng bán niên 2026 của AAA, nguyên giá tài sản cố định hữu hình "
        "tại ngày 30/06/2026 là bao nhiêu đồng?",
        True,
    ),
    (
        "Trong BCTC riêng của AAA cho sáu tháng đầu năm 2026, tra dòng Nguyên giá tài sản cố định hữu hình "
        "tại 30/06/2026 và cho biết giá trị bằng đồng.",
        True,
    ),
    (
        "Theo BCTC riêng bán niên 2026 của AAA, nguyên giá và tài sản cố định hữu hình "
        "tại ngày 30/06/2026 là bao nhiêu đồng?",
        False,
    ),
    (
        "Theo BCTC riêng bán niên 2026 của AAA, tài sản cố định hữu hình "
        "tại ngày 30/06/2026 là bao nhiêu đồng?",
        False,
    ),
])
async def test_exact_asset_cost_lookup_keeps_its_parent_as_a_qualifier(question, grounded):
    stale = ["1. Tài sản cố định hữu hình", "- Nguyên giá"]
    task = disclosure_task(
        "asset_cost", stale[0], "Tra Tài sản cố định hữu hình và Nguyên giá của AAA",
        operation="lookup", metrics=stale, financial_search_query=stale[0],
        time_scope={"kind": "date", "date": "2026-06-30"},
    )
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(task))
    actual, = plan.tasks

    assert plan.action == "execute"
    assert actual.metrics == (["Nguyên giá Tài sản cố định hữu hình"] if grounded else stale)
    assert actual.constraints.document_id == "aaa-report"
    assert actual.constraints.scope == "separate"
    assert actual.constraints.row_code is None
    assert actual.time_scope.date.isoformat() == "2026-06-30"
    if grounded:
        assert actual.interpreted_question == question
        assert actual.financial_search_query is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("retention", "expected_count"), [("none", 2), ("asked", 3), ("other_period", 3)])
async def test_asset_breakdown_followup_binds_prior_asset_and_only_does_requested_math(retention, expected_count):
    asset = "Tài sản cố định hữu hình"
    previous = f"AAA cuối tháng 6/2025, {asset} sau khi trừ hao mòn còn bao nhiêu?"
    time = {"kind": "date", "date": "2025-06-30"}
    prior = disclosure_task("net", asset, previous, operation="lookup", time_scope=time)
    context = {**DISCLOSURE_CATALOG, "history": [{
        "original_question": previous, "financial_report_id": "aaa-report", "plan": {
            "original_question": previous, "action": "execute", "tasks": [prior],
        },
    }]}
    question = "Vậy trước khi trừ thì bao nhiêu? Tới lúc đó đã trừ bao nhiêu rồi?"
    if retention == "asked":
        question += " Tính lại giá trị còn lại luôn."
    past = {"kind": "date", "date": "2024-12-31"} if retention == "other_period" else time
    tasks = [
        disclosure_task("cost", "Nguyên giá", f"Nguyên giá {asset}", operation="lookup", time_scope=time),
        disclosure_task("wear", "Hao mòn lũy kế", f"Hao mòn lũy kế {asset}", operation="lookup", time_scope=past),
        disclosure_task("net", asset, f"Tính giá trị còn lại {asset}", operation="calculate",
                        time_scope=time, parameters={"formula": "subtract", "operands": ["cost", "wear"]},
                        depends_on=["cost", "wear"]),
    ]
    plan = await interpret_question(question, context, "owner", Gateway(*tasks))

    assert len(plan.tasks) == expected_count
    labels = [task.metrics[0] for task in plan.tasks[:2]]
    assert labels == (["Nguyên giá", "Hao mòn lũy kế"] if retention == "other_period" else
                      [f"Nguyên giá {asset}", f"Hao mòn lũy kế {asset}"])


@pytest.mark.asyncio
@pytest.mark.parametrize("variation", ["parallel", "no_comparison", "wrong_period", "different_document"])
async def test_parallel_trend_requests_turn_four_same_edition_lookups_into_two_changes(variation):
    question = "Cuối tháng 9/2025 AAA vay ngắn hạn ít đi so với đầu năm. Tổng nợ cũng giảm theo đúng không?"
    if variation == "no_comparison":
        question = "Cho tui số nợ ngắn hạn và tổng nợ của AAA ở cuối tháng 9 và đầu năm 2025."
    metrics = ["Vay và nợ thuê tài chính ngắn hạn", "Nợ phải trả"]
    days = ("2025-01-01", "2025-09-30")
    tasks = [
        disclosure_task(f"lookup-{index}-{day}", metric, f"Tra {metric} của AAA {day}",
                        operation="lookup", time_scope={"kind": "date", "date": day})
        for index, metric in enumerate(metrics) for day in days
    ]
    context = DISCLOSURE_CATALOG
    if variation == "wrong_period":
        tasks[-1]["time_scope"]["date"] = "2025-06-30"
    if variation == "different_document":
        tasks[-1]["constraints"] = {"document_id": "other-edition", "scope": "separate"}
        context = {**DISCLOSURE_CATALOG, "documents": [*DISCLOSURE_CATALOG["documents"], {
            "id": "other-edition", "ticker": "AAA", "scope": "separate",
        }]}
    plan = await interpret_question(question, context, "owner", Gateway(*tasks))

    if variation != "parallel":
        assert [task.operation for task in plan.tasks] == ["lookup"] * 4
        return
    assert [task.metrics[0] for task in plan.tasks] == metrics
    for task in plan.tasks:
        assert task.operation == "calculate" and task.parameters.formula == "subtract"
        assert task.parameters.operands == list(reversed(days))
        assert task.constraints.document_id == "aaa-report"
        assert task.time_scope.kind == "comparison"
