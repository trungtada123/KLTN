import pytest

from app.contexts.query.application.financial_multi_point import (
    attach_financial_addendum,
    bind_multi_point_financial,
    evaluate_multi_point,
    split_financial_breakdown_addendum,
)
from app.contexts.query.application.query_plan import QueryPlan, QueryTask


@pytest.mark.parametrize("words,scope,edition,dates,formula,expected", [
    ("Cuối tháng 6 và cuối tháng 9/2026, gộp hàng tồn kho với các khoản phải thu ngắn hạn chiếm bao nhiêu phần trăm "
     "tài sản ngắn hạn của cả nhóm AAA? Tăng mấy điểm phần trăm? Dẫn cả hai báo cáo.", "consolidated", "2026-09-30",
     [], "combined_asset_share", ["2026-09-30", "2026-06-30"]),
    ("Riêng ba tháng từ tháng 7 đến hết tháng 9/2026, doanh thu thuần và lãi sau thuế AAA tăng bao nhiêu phần trăm "
     "so với cùng quý năm trước? Cứ 100 đồng doanh thu thì lãi bao nhiêu?", "combined", "2026-09-30",
     [], "growth_and_margin", ["2026-09-30", "2025-09-30"]),
    ("Cuối tháng 6/2025, cứ 100 đồng tiền gửi khách hàng thì riêng AAA có bao nhiêu đồng dư nợ cho vay khách hàng "
     "trước dự phòng? Cuối năm 2024 thì sao, chênh mấy điểm phần trăm?", "separate", "2025-06-30",
     [], "deposit_loan_ratio", ["2025-06-30", "2024-12-31"]),
    ("Theo báo cáo riêng quý III/2025, cứ 1 đồng nợ ngắn hạn AAA có bao nhiêu đồng tài sản ngắn hạn ở đầu năm và cuối tháng 9? "
     "Tài sản ngắn hạn trừ nợ ngắn hạn tăng bao nhiêu?", "separate", "2025-09-30",
     ["2024-12-31"], "liquidity_and_working_capital", ["2025-09-30", "2024-12-31"]),
])
def test_multi_point_plan_keeps_scope_periods_and_rejects_extra_source(words, scope, edition, dates, formula, expected):
    doc = {"id": "current", "ticker": "AAA", "scope": scope, "edition_end": edition, "instant_dates": dates}
    context = {"entities": [{"id": "AAA", "ticker": "AAA", "services": ["financial"]}], "documents": [
        doc, {**doc, "id": "half", "edition_end": "2026-06-30"},
    ]}
    [task] = bind_multi_point_financial(words, context).tasks
    assert task.parameters.formula == formula and task.constraints.scope == scope
    assert [(span.date or span.end).isoformat() for span in task.time_scope.intervals] == expected
    assert bind_multi_point_financial(words + " Tìm thêm tin tức trên web.", context) is None
    assert bind_multi_point_financial(words + " Thêm nữa, tiền mặt cuối kỳ là bao nhiêu?", context) is None
    assert bind_multi_point_financial(words, {**context, "selected_report": {"id": "other"}}) is None


def test_liquidity_uses_requested_dates_not_the_report_title():
    context = {
        "entities": [{"id": "OTHER", "ticker": "OTHER", "services": ["financial"]}],
        "documents": [{"id": "quarterly", "ticker": "OTHER", "scope": "consolidated",
                       "edition_end": "2026-09-30", "instant_dates": ["2025-12-31", "2026-09-30"]}],
    }
    question = (
        "Trong BCTC hợp nhất quý III/2026 của OTHER, tính hệ số thanh toán hiện hành vào 30/09/2026 "
        "so với 31/12/2025. Vốn lưu động ròng biến động bao nhiêu?"
    )
    [task] = bind_multi_point_financial(question, context).tasks
    assert task.parameters.formula == "liquidity_and_working_capital"
    assert [period.date.isoformat() for period in task.time_scope.intervals] == ["2026-09-30", "2025-12-31"]
    assert bind_multi_point_financial(question.replace("30/09/2026", "30/06/2026"), context) is None
    by_month = (
        "Theo báo cáo hợp nhất quý III/2026, đầu năm và cuối tháng 6 hệ số thanh toán hiện hành của OTHER là bao nhiêu? "
        "Vốn lưu động ròng thay đổi bao nhiêu?"
    )
    assert bind_multi_point_financial(by_month, context) is None


def test_growth_selects_cumulative_columns_and_defers_mixed_periods():
    context = {
        "entities": [{"id": "OTHER", "ticker": "OTHER", "services": ["financial"]}],
        "documents": [{"id": "filing", "ticker": "OTHER", "scope": "combined", "edition_end": "2026-09-30"}],
    }
    question = (
        "Lũy kế 9 tháng năm 2026 của OTHER, doanh thu thuần và lãi sau thuế thay đổi bao nhiêu phần trăm "
        "so với cùng kỳ năm trước? Biên lợi nhuận ròng của hai kỳ thế nào?"
    )
    [task] = bind_multi_point_financial(question, context).tasks
    assert [(p.start.isoformat(), p.end.isoformat()) for p in task.time_scope.intervals] == [
        ("2026-01-01", "2026-09-30"), ("2025-01-01", "2025-09-30"),
    ]
    assert bind_multi_point_financial(question + " So cả quý III/2026.", context) is None
    other_quarter = question.replace("Lũy kế 9 tháng năm", "Quý III năm") + " So quý II/2025 nữa."
    assert bind_multi_point_financial(other_quarter, context) is None


def test_supplement_plans_independent_calculations_for_both_dates():
    context = {
        "entities": [{"id": "AAA", "ticker": "AAA", "services": ["financial"]}],
        "documents": [{"id": "filing", "ticker": "AAA", "scope": "separate", "edition_end": "2026-06-30",
                       "title": "Báo cáo riêng 6 tháng 2026 của AAA", "instant_dates": ["2026-01-01"]}],
    }
    question = (
        "Cuối tháng 6/2026, nợ của AAA so với đầu năm chủ yếu do nợ ngắn hạn hay nợ dài hạn? "
        "Tính mức thay đổi mỗi khoản và kiểm xem cộng lại có ra đúng mức thay đổi của tổng nợ không. "
        "Thêm nữa, nợ ngắn hạn chiếm bao nhiêu phần trăm tổng nợ ở mỗi mốc?"
    )
    primary, expanded = split_financial_breakdown_addendum(question, context)
    assert "01/01/2026 và 30/06/2026" in expanded and "chiếm bao nhiêu phần trăm" in expanded
    assert bind_multi_point_financial(question, context) is None
    assert split_financial_breakdown_addendum(question.replace("ở mỗi mốc", "vào 31/12/2024"), context) is None
    tasks = [QueryTask(
        task_id=f"ratio_{index}", service="financial", operation="calculate", interpreted_question=expanded,
        entities=[{"mention": "AAA", "ticker": "AAA"}], metrics=["Nợ ngắn hạn", "Tổng nợ phải trả"],
        time_scope={"kind": "date", "date": day},
        parameters={"formula": "percent_of_total", "operands": ["Nợ ngắn hạn", "Tổng nợ phải trả"]},
    ) for index, day in enumerate(("2026-01-01", "2026-06-30"))]
    extra = QueryPlan(original_question=expanded, action="execute", tasks=tasks)
    merged = attach_financial_addendum(question, primary, extra)
    assert merged.original_question == question
    assert [task.constraints.document_id for task in merged.tasks] == ["filing"] * 3
    assert attach_financial_addendum(question, primary, extra.model_copy(update={"tasks": tasks[:1]})) is None


def test_cross_edition_ratio_refuses_different_scope_and_missing_comparison_source():
    proofs = [{"value": str(value), "unit": "vnd", "ticker": "AAA", "scope": "consolidated",
               "document_id": f"report-{index % 2}", "document_sha256": f"sha-{index % 2}",
               "day": "2026-06-30" if index % 2 else "2026-09-30", "source_id": f"cell-{index}"}
              for index, value in enumerate((38, 30, 25, 30, 100, 100))]
    assert "3,00 điểm phần trăm" in evaluate_multi_point("combined_asset_share", proofs)[0][0]
    assert evaluate_multi_point("combined_asset_share", proofs[:-1]) is None
    inconsistent = [{**proof, "day": "2026-09-29"} if index == 2 else proof
                    for index, proof in enumerate(proofs)]
    assert evaluate_multi_point("combined_asset_share", inconsistent) is None
    proofs[1]["scope"] = "separate"
    assert evaluate_multi_point("combined_asset_share", proofs) is None
