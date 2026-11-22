from copy import deepcopy
from decimal import Decimal

import pytest
from app.contexts.query.application.query_plan import FinancialExpression
from app.integrations.financial_expression import (
    FinancialExpressionError,
    evaluate_financial_expression,
)


def cell(key, label, value, end, start=None, **changes):
    return {
        "source_id": key, "ticker": "AAA", "scope": "separate", "document_id": "verified",
        "document_sha256": "f" * 64, "day": end, "period_start": start,
        "label": label, "value": str(value), "unit": "vnd", **changes,
    }


def expression(proofs, steps, unit):
    inputs = []
    for key, proof in proofs.items():
        scope = {"kind": "date", "date": proof["day"]}
        if proof["period_start"]:
            scope = {"kind": "date_range", "start": proof["period_start"], "end": proof["day"]}
        inputs.append({"id": key, "metric": proof["label"], "time_scope": scope})
    return FinancialExpression.model_validate({
        "inputs": inputs,
        "steps": [{"id": key, "op": operation, "args": args} for key, operation, args in steps],
        "result": steps[-1][0], "result_unit": unit,
    })


def test_subtracts_matching_quarter_from_ytd_using_both_proven_periods():
    proofs = {
        "ytd": cell("ytd", "Lợi nhuận sau thuế", 23714226278, "2026-09-30", "2026-01-01"),
        "q3": cell("q3", "Lợi nhuận sau thuế", 7546104911, "2026-09-30", "2026-07-01"),
    }
    plan = expression(proofs, [("h1", "period_difference", ["ytd", "q3"])], "vnd")
    result, steps = evaluate_financial_expression(plan, proofs)
    assert result == "16168121367"
    assert steps[0]["period_start"] == "2026-01-01"
    assert steps[0]["day"] == "2026-06-30"
    with pytest.raises(FinancialExpressionError, match="invalid_period_difference"):
        evaluate_financial_expression(plan, {**proofs, "q3": {**proofs["q3"], "day": "2026-09-29"}})


def test_gross_margin_difference_reuses_revenue_operands_and_returns_intermediate_rates():
    proofs = {
        "revenue": cell("revenue", "Doanh thu thuần", 1428262280758, "2025-09-30", "2025-07-01"),
        "cost": cell("cost", "Giá vốn hàng bán", 660028168772, "2025-09-30", "2025-07-01"),
        "revenue_previous": cell(
            "revenue_previous", "Doanh thu thuần", 1376401077639, "2024-09-30", "2024-07-01",
        ),
        "cost_previous": cell(
            "cost_previous", "Giá vốn hàng bán", 707165253663, "2024-09-30", "2024-07-01",
        ),
    }
    plan = expression(proofs, [
        ("profit", "subtract", ["revenue", "cost"]),
        ("profit_previous", "subtract", ["revenue_previous", "cost_previous"]),
        ("margin", "percent_of_total", ["profit", "revenue"]),
        ("margin_previous", "percent_of_total", ["profit_previous", "revenue_previous"]),
        ("change", "percentage_point_difference", ["margin", "margin_previous"]),
    ], "percentage_point")
    result, steps = evaluate_financial_expression(plan, proofs)
    assert f"{Decimal(result):.2f}" == "5.17"
    assert f"{Decimal(steps[2]['value']):.2f}" == "53.79"
    assert f"{Decimal(steps[3]['value']):.2f}" == "48.62"


def test_quarter_gross_margin_compares_to_half_year_derived_from_the_same_source_cells():
    proofs = {
        "gross_ytd": cell("gross_ytd", "Lợi nhuận gộp", 182733127939, "2026-09-30", "2026-01-01"),
        "sales_ytd": cell("sales_ytd", "Doanh thu thuần", 1913975926435, "2026-09-30", "2026-01-01"),
        "gross_q3": cell("gross_q3", "Lợi nhuận gộp", 57751003438, "2026-09-30", "2026-07-01"),
        "sales_q3": cell("sales_q3", "Doanh thu thuần", 653024336037, "2026-09-30", "2026-07-01"),
    }
    plan = expression(proofs, [
        ("gross_h1", "period_difference", ["gross_ytd", "gross_q3"]),
        ("sales_h1", "period_difference", ["sales_ytd", "sales_q3"]),
        ("q3", "percent_of_total", ["gross_q3", "sales_q3"]),
        ("h1", "percent_of_total", ["gross_h1", "sales_h1"]),
        ("change", "percentage_point_difference", ["q3", "h1"]),
    ], "percentage_point")

    value, steps = evaluate_financial_expression(plan, proofs)

    assert [step["value"] for step in steps[:2]] == ["124982124501", "1260951590398"]
    assert (steps[3]["period_start"], steps[3]["day"]) == ("2026-01-01", "2026-06-30")
    assert f"{Decimal(steps[2]['value']):.2f}" == "8.84"
    assert f"{Decimal(steps[3]['value']):.2f}" == "9.91"
    assert f"{Decimal(value):.4f}" == "-1.0681"

    unrelated = {
        "gross_h1": cell("gross_h1", "Lợi nhuận gộp", 124982124501, "2026-06-30", "2026-01-01"),
        "sales_h1": cell("sales_h1", "Doanh thu thuần", 1260951590398, "2026-06-30", "2026-01-01"),
        "gross_q3": proofs["gross_q3"],
        "sales_q3": proofs["sales_q3"],
    }
    unsupported = expression(unrelated, [
        ("q3", "percent_of_total", ["gross_q3", "sales_q3"]),
        ("h1", "percent_of_total", ["gross_h1", "sales_h1"]),
        ("change", "percentage_point_difference", ["q3", "h1"]),
    ], "percentage_point")
    with pytest.raises(FinancialExpressionError, match="incompatible_percentages"):
        evaluate_financial_expression(unsupported, unrelated)


def test_period_comparison_subtracts_the_reported_signed_expense_before_comparing():
    proofs = {
        "income": cell("income", "Doanh thu hoạt động tài chính", 126341894594,
                       "2025-09-30", "2025-07-01"),
        "expense": cell("expense", "Chi phí tài chính", 23177340000, "2025-09-30", "2025-07-01"),
        "old_income": cell("old_income", "Doanh thu hoạt động tài chính", 181502790717,
                           "2024-09-30", "2024-07-01"),
        "old_expense": cell("old_expense", "Chi phí tài chính", -19835920636,
                            "2024-09-30", "2024-07-01"),
    }
    plan = expression(proofs, [
        ("net", "subtract", ["income", "expense"]),
        ("old_net", "subtract", ["old_income", "old_expense"]),
        ("delta", "subtract", ["net", "old_net"]),
    ], "vnd")

    value, steps = evaluate_financial_expression(plan, proofs)

    assert [step["value"] for step in steps] == ["103164554594", "201338711353", "-98174156759"]
    assert value == "-98174156759"


def test_roe_aligns_period_earnings_with_open_and_close_equity():
    proofs = {
        "profit": cell(
            "profit", "Lợi nhuận sau thuế", 8080817, "2025-06-30", "2025-01-01", unit="million_vnd",
        ),
        "opening": cell("opening", "Vốn chủ sở hữu", 81052897, "2024-12-31", unit="million_vnd"),
        "closing": cell("closing", "Vốn chủ sở hữu", 84322843, "2025-06-30", unit="million_vnd"),
    }
    plan = expression(proofs, [
        ("equity", "mean", ["opening", "closing"]),
        ("roe", "percent_of_total", ["profit", "equity"]),
    ], "percent")
    result, steps = evaluate_financial_expression(plan, proofs)
    assert Decimal(steps[0]["value"]) == Decimal("82687870000000")
    assert f"{Decimal(result):.2f}" == "9.77"
    with pytest.raises(FinancialExpressionError, match="incompatible_ratio_periods"):
        evaluate_financial_expression(plan, {
            **proofs, "opening": {**proofs["opening"], "day": "2023-12-31"},
        })


def test_cagr_enforces_direction_period_measure_and_positive_endpoints():
    proofs = {
        "latest": cell("latest", "Lợi nhuận sau thuế", 5379996188030, "2025-06-30", "2025-01-01"),
        "prior": cell("prior", "Lợi nhuận sau thuế", 5076544339486, "2024-06-30", "2024-01-01"),
    }
    plan = expression(proofs, [("growth", "cagr", ["latest", "prior"])], "percent")
    result, _ = evaluate_financial_expression(plan, proofs)
    assert f"{Decimal(result):.2f}" == "5.98"
    reversed_plan = expression(proofs, [("growth", "cagr", ["prior", "latest"])], "percent")
    with pytest.raises(FinancialExpressionError, match="incompatible_cagr_periods_or_values"):
        evaluate_financial_expression(reversed_plan, proofs)
    invalid = deepcopy(proofs)
    invalid["prior"]["value"] = "0"
    with pytest.raises(FinancialExpressionError, match="zero_denominator"):
        evaluate_financial_expression(plan, invalid)
    invalid["prior"]["document_sha256"] = "e" * 64
    with pytest.raises(FinancialExpressionError, match="incompatible_source_scope"):
        evaluate_financial_expression(plan, invalid)


def test_gross_profit_growth_uses_all_four_values_and_normalizes_mixed_scales():
    proofs = {
        "revenue": cell("revenue", "Doanh thu thuần", 1500, "2025-06-30", "2025-01-01",
                        unit="million_vnd"),
        "cost": cell("cost", "Giá vốn hàng bán", 950000000, "2025-06-30", "2025-01-01"),
        "revenue_prior": cell(
            "revenue_prior", "Doanh thu thuần", 1200, "2024-06-30", "2024-01-01",
            unit="million_vnd",
        ),
        "cost_prior": cell("cost_prior", "Giá vốn hàng bán", 800000000, "2024-06-30", "2024-01-01"),
    }
    plan = expression(proofs, [
        ("profit", "subtract", ["revenue", "cost"]),
        ("profit_prior", "subtract", ["revenue_prior", "cost_prior"]),
        ("growth", "percent_change", ["profit", "profit_prior"]),
    ], "percent")
    result, steps = evaluate_financial_expression(plan, proofs)
    assert Decimal(result) == Decimal("37.5") and len(steps) == 3
    with pytest.raises(FinancialExpressionError, match="duplicate_source_cell"):
        evaluate_financial_expression(plan, {
            **proofs, "cost_prior": {**proofs["cost_prior"], "source_id": "cost"},
        })
