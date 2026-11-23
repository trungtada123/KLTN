from decimal import Decimal

import pytest
from app.contexts.query.application.query_plan import QueryTask
from app.integrations.financial_growth_windows import evaluate_growth_windows
from pydantic import ValidationError


@pytest.fixture
def growth_request():
    start_end = [
        ("2024-04-01", "2024-06-30"),
        ("2023-04-01", "2023-06-30"),
        ("2024-01-01", "2024-06-30"),
        ("2023-01-01", "2023-06-30"),
    ]
    return dict(
        task_id="growth",
        service="financial",
        operation="calculate",
        interpreted_question="Quý II và nửa đầu năm 2024, doanh thu tài chính đổi bao nhiêu %?",
        metrics=["Doanh thu tài chính"],
        parameters={"formula": "compare_growth_windows", "operands": ["Doanh thu tài chính"]},
        constraints={"scope": "separate", "unit": "%"},
        time_scope={
            "kind": "comparison",
            "intervals": [{"start": start, "end": end} for start, end in start_end],
        },
    )


@pytest.fixture
def certified(growth_request):
    task = QueryTask.model_validate(growth_request)
    proofs = [
        {
            "document_id": "registered",
            "document_sha256": "example-digest",
            "ticker": "XYZ",
            "scope": "separate",
            "page": 8,
            "table_id": "table-3",
            "row": 5,
            "label": "8. Doanh thu hoạt động tài chính",
            "unit": "million_vnd",
            "source_id": f"cell-{idx}",
            "period_start": span.start.isoformat(),
            "day": span.end.isoformat(),
            "value": str(value),
        }
        for idx, (span, value) in enumerate(
            zip(task.time_scope.intervals, (81, 100, 180, 200), strict=True)
        )
    ]
    return task, proofs


def test_growth_compares_each_window_with_its_own_prior_year(certified):
    task, proofs = certified
    # Compatible source scales may differ as long as every unit was independently certified.
    proofs[0].update({"value": "81000000", "unit": "vnd"})
    lines, result = evaluate_growth_windows(task, proofs)
    assert "riêng quý 2/2024: giảm 19,00%" in lines[0]
    assert "6 tháng năm 2024: giảm 10,00%" in lines[1]
    assert "sâu hơn mức giảm lũy kế 9,00 điểm phần trăm" in lines[2]
    assert Decimal(result["quarter_percent"]) == -19
    assert Decimal(result["ytd_percent"]) == -10
    assert Decimal(result["value"]) == -9


def test_growth_preserves_flat_and_positive_directions(certified):
    task, proofs = certified
    proofs[0]["value"] = "100"
    proofs[2]["value"] = "210"
    lines, result = evaluate_growth_windows(task, proofs)
    assert "giữ nguyên" in lines[0]
    assert "tăng 5,00%" in lines[1]
    assert "thấp hơn tỷ lệ lũy kế 5,00 điểm phần trăm" in lines[2]
    assert Decimal(result["value"]) == -5


@pytest.mark.parametrize(
    "index,field,value",
    [
        (2, "period_start", "2024-04-01"),
        (1, "label", "Doanh thu thuần"),
        (2, "document_id", "another-report"),
        (3, "row", 6),
        (2, "scope", "consolidated"),
        (3, "unit", None),
        (1, "value", "0"),
        (3, "value", "-200"),
        (0, "value", "Infinity"),
        (3, "source_id", "cell-2"),
    ],
)
def test_growth_requires_certified_distinct_in_period_compatible_cells(
    certified, index, field, value
):
    task, proofs = certified
    proofs[index][field] = value
    assert evaluate_growth_windows(task, proofs) is None


@pytest.mark.parametrize(
    "problem", ["swapped", "wrong_year", "non_quarter", "repeat", "different_end"]
)
def test_growth_plan_rejects_disordered_or_unmatched_periods(growth_request, problem):
    periods = growth_request["time_scope"]["intervals"]
    if problem == "swapped":
        periods[1], periods[2] = periods[2], periods[1]
    elif problem == "wrong_year":
        periods[3].update(start="2022-01-01", end="2022-06-30")
    elif problem == "non_quarter":
        periods[0]["start"] = "2024-03-01"
    elif problem == "repeat":
        periods[2] = periods[0].copy()
    else:
        periods[0]["end"] = "2024-06-29"
    with pytest.raises(ValidationError, match="four ordered quarter and YTD windows"):
        QueryTask.model_validate(growth_request)
