from copy import deepcopy
from decimal import Decimal
import json

import pytest

from app.contexts.query.application.financial_calculation_summary import _facts
from app.contexts.query.infrastructure.query_interpreter import (
    _combined_comparison_periods,
    _combined_metric_request,
    _fold,
    interpret_question,
)
from app.integrations.financial_expression import evaluate_financial_expression
from app.integrations.financial_publication_validator import metric_names
from test_financial_expression import cell
from test_query_interpreter_context_binding import CATALOG, CorrectionGateway


def test_combined_comparison_keeps_explicit_prior_year_and_avoids_quarter_ytd_mix():
    periods = _combined_comparison_periods("quy iii 2025 so voi cung quy nam 2023")
    assert [end.isoformat() for _, end in periods] == ["2025-09-30", "2023-09-30"]
    assert not _combined_comparison_periods("quy iii 2025 so voi luy ke cung ky")


def test_sum_request_with_scope_after_the_second_metric_preserves_the_printed_accounts():
    words = _fold("Cộng lãi thuần hoạt động dịch vụ với lãi thuần kinh doanh ngoại hối "
                  "của riêng AAA nửa đầu 2025 rồi tính phần trăm thay đổi so với nửa đầu 2024.")
    operation, (first, second) = _combined_metric_request(words)
    assert operation == "percent_change"
    assert "net_service_income" in metric_names(first)
    assert "net_foreign_exchange_trading_income" in metric_names(second)


@pytest.mark.asyncio
async def test_inventory_on_the_balance_sheet_binds_the_net_total():
    question = "Hàng tồn kho trên bảng cân đối kế toán riêng AAA tại 30/06/2025 là bao nhiêu?"
    gateway = CorrectionGateway({
        "task_id": "inventory", "service": "financial", "operation": "lookup", "metrics": ["inventory"],
        "interpreted_question": question,
        "entities": [{"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}],
        "constraints": {"scope": "separate", "table": "statement_of_financial_position"},
        "time_scope": {"kind": "date", "date": "2025-06-30"},
    })
    plan = await interpret_question(question, CATALOG, "owner", gateway)
    assert plan.tasks[0].metrics == ["inventory_net"]


@pytest.mark.asyncio
@pytest.mark.parametrize("repairable", [False, True])
async def test_financial_margin_with_an_independent_news_clause_keeps_both_tasks(repairable):
    financial = "Theo BCTC riêng AAA nửa đầu 2025, tính biên lợi nhuận gộp từ doanh thu thuần và giá vốn."
    news = "Chỉ trong kho tin đã lưu, tìm bài AAA về cổ tức đăng ngày 08/04/2025."
    question = f"{financial} {news}"
    entity = {"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}
    context = {**CATALOG, "documents": [
        {"id": "aaa-h1", "ticker": "AAA", "scope": "separate", "edition_end": "2025-06-30"},
    ]}
    finance_task = {
        "task_id": "margin", "service": "financial", "operation": "calculate",
        "interpreted_question": financial, "entities": [entity], "constraints": {"scope": "separate"},
        "expression": {"inputs": [
            {"id": key, "metric": metric, "time_scope": {
                "kind": "date_range", "start": "2025-01-01", "end": "2025-06-30",
            }} for key, metric in (("sales", "Doanh thu thuần"), ("cost", "Giá vốn hàng bán"))
        ], "steps": [
            {"id": "gross", "op": "subtract", "args": ["sales", "cost"]},
            {"id": "margin", "op": "percent_of_total", "args": ["gross", "sales"]},
        ], "result": "margin", "result_unit": "percent"},
    }
    news_task = {
        "task_id": "news", "service": "news", "operation": "latest", "interpreted_question": news,
        "entities": [entity], "constraints": {"source_mode": "saved", "event": "cổ tức"},
        "time_scope": {"kind": "date", "date": "2025-04-08"},
    }
    incomplete = {**finance_task, "expression": None, "metrics": ["Doanh thu thuần", "Giá vốn hàng bán"]}
    if repairable:
        incomplete["metrics"].append("gross_profit")
        incomplete["parameters"] = {"formula": "percent_of_total", "operands": ["gross_profit", "Doanh thu thuần"]}
        incomplete["time_scope"] = {"kind": "date_range", "start": "2025-01-01", "end": "2025-06-30"}
    gateway = CorrectionGateway(*(json.dumps({
        "version": "finagent-query-plan-v1", "action": "execute", "tasks": [item, news_task],
    }) for item in (incomplete, finance_task)))

    plan = await interpret_question(question, context, "owner", gateway)

    margin, article = plan.tasks
    assert margin.service == "financial" and margin.expression.result == "margin"
    assert article.service == "news" and article.constraints.source_mode == "saved"
    assert article.time_scope.date.isoformat() == "2025-04-08"
    if repairable:
        assert len(gateway.inputs) == 1
    else:
        assert "percent_of_total(gross_profit, same_sales)" in gateway.inputs[1]["plan_correction"]


@pytest.mark.asyncio
async def test_sum_growth_binds_each_reported_line_and_shows_both_totals():
    question = (
        "Theo BCTC riêng AAA nửa đầu 2025, cộng lãi thuần từ kinh doanh ngoại hối và lãi thuần "
        "từ mua bán chứng khoán đầu tư thì được bao nhiêu? Tổng này tăng bao nhiêu phần trăm "
        "so với nửa đầu 2024?"
    )
    context = {**CATALOG, "documents": [
        {"id": "aaa-h1", "ticker": "AAA", "scope": "separate", "edition_end": "2025-06-30"},
    ]}
    metrics = ("Lãi thuần từ hoạt động kinh doanh ngoại hối", "Lãi thuần từ mua bán chứng khoán đầu tư")
    expression = {
        "inputs": [
            {"id": f"{name}{year}", "metric": metric, "period": f"{year}-01-01/{year}-06-30"}
            for year in (2025, 2024) for name, metric in zip(("fx", "securities"), metrics, strict=True)
        ],
        "steps": [
            {"id": f"total{year}", "op": "add", "args": [f"fx{year}", f"securities{year}"]}
            for year in (2025, 2024)
        ] + [{"id": "growth", "op": "percent_change", "args": ["total2025", "total2024"]}],
        "result": "growth", "result_unit": "percent",
    }
    swapped = deepcopy(expression)
    swapped["steps"][-1]["args"].reverse()
    gateway = CorrectionGateway(*(json.dumps({"scope": "separate", "expression": item})
                                  for item in (swapped, expression)))

    plan = await interpret_question(question, context, "owner", gateway)

    assert gateway.inputs[0]["required_periods_current_then_prior"] == [
        "2025-01-01/2025-06-30", "2024-01-01/2024-06-30",
    ]
    assert "percent_change(current_total, prior_total)" in gateway.inputs[1]["plan_correction"]
    task = plan.tasks[0]
    assert task.constraints.document_id == "aaa-h1"
    proofs = {
        leaf.id: cell(leaf.id, leaf.metric, value, leaf.time_scope.end.isoformat(),
                      leaf.time_scope.start.isoformat(), unit="million_vnd")
        for leaf, value in zip(task.expression.inputs, (1145596, 444596, 659983, 190063), strict=True)
    }
    result, steps = evaluate_financial_expression(task.expression, proofs)
    assert f"{Decimal(result):.2f}" == "87.07"
    facts = _facts(question, {"service": "financial", "status": "complete", "calculation": {
        "formula": "expression", "value": result, "unit": "percent", "result": "growth",
        "steps": steps, "operand_proofs": list(proofs.values()),
    }}, 1)
    assert facts["slots"]["current1"] == "1.590.192 triệu đồng"
    assert facts["slots"]["prior1"] == "850.046 triệu đồng"
    assert facts["slots"]["result1"] == "tăng 87,07%"


@pytest.mark.asyncio
async def test_combined_expense_share_rejects_ytd_and_wrong_denominator():
    question = (
        "Theo BCTC riêng AAA, riêng quý III/2025, tổng chi phí bán hàng và chi phí quản lý "
        "doanh nghiệp chiếm bao nhiêu phần trăm doanh thu thuần? So với cùng quý năm trước "
        "chênh bao nhiêu điểm phần trăm?"
    )
    context = {**CATALOG, "documents": [
        {"id": "aaa-q3", "ticker": "AAA", "scope": "separate", "edition_end": "2025-09-30"},
    ]}
    expression = {
        "inputs": [
            {"id": f"{key}{year}", "metric": metric, "period": f"{year}-07-01/{year}-09-30"}
            for year in (2025, 2024) for key, metric in (
                ("selling", "Chi phí bán hàng"), ("admin", "Chi phí quản lý doanh nghiệp"),
                ("sales", "Doanh thu thuần"),
            )
        ],
        "steps": [
            step for year in (2025, 2024) for step in (
                {"id": f"cost{year}", "op": "add", "args": [f"selling{year}", f"admin{year}"]},
                {"id": f"share{year}", "op": "percent_of_total", "args": [f"cost{year}", f"sales{year}"]},
            )
        ] + [{"id": "change", "op": "percentage_point_difference", "args": ["share2025", "share2024"]}],
        "result": "change", "result_unit": "percentage_point",
    }
    wrong = deepcopy(expression)
    wrong["inputs"][2]["period"] = "2025-01-01/2025-09-30"
    wrong["inputs"][2]["metric"] = "Lợi nhuận thuần từ hoạt động kinh doanh"
    gateway = CorrectionGateway(*(json.dumps({"scope": "separate", "expression": item})
                                  for item in (wrong, expression)))

    plan = await interpret_question(question, context, "owner", gateway)

    assert gateway.inputs[0]["required_periods_current_then_prior"] == [
        "2025-07-01/2025-09-30", "2024-07-01/2024-09-30",
    ]
    assert "percent_of_total(expense_sum, Doanh thu thuần)" in gateway.inputs[1]["plan_correction"]
    task = plan.tasks[0]
    assert {leaf.table for leaf in task.expression.inputs} == {"income_statement"}
    values = (341186022140, 118584431222, 1428262280758, 439375335938, 173753804902, 1376401077639)
    proofs = {
        leaf.id: cell(leaf.id, leaf.metric, value, leaf.time_scope.end.isoformat(),
                      leaf.time_scope.start.isoformat())
        for leaf, value in zip(task.expression.inputs, values, strict=True)
    }
    result, steps = evaluate_financial_expression(task.expression, proofs)
    assert [f"{Decimal(steps[index]['value']):.2f}" for index in (1, 3)] == ["32.19", "44.55"]
    assert f"{Decimal(result):.2f}" == "-12.35"
