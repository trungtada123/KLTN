from copy import deepcopy

import pytest
from app.contexts.query.application.financial_attribution_plan import (
    bind_reported_profit_attribution,
)
from app.integrations.financial_profit_attribution import reconcile_profit_attribution

QUESTION = (
    "Vì sao lãi sau thuế lũy kế chín tháng 2025 của cổ đông công ty mẹ AAA cao hơn cả nhóm? "
    "Con số này có bằng số trong báo cáo riêng của công ty mẹ không?"
)


def test_attribution_plan_binds_equivalent_periods_and_both_accounting_scopes():
    context = {"entities": [{"ticker": "AAA", "id": "aaa", "services": ["financial"]}]}
    plan = bind_reported_profit_attribution(QUESTION, context)
    assert plan.action == "execute"
    assert len(plan.tasks) == 1
    task = plan.tasks[0]
    assert task.operation == "reported_attribution"
    assert task.constraints.scope == "consolidated"
    assert task.parameters.comparison == "side_by_side"
    assert task.time_scope.start.isoformat() == "2025-01-01"
    assert task.time_scope.end.isoformat() == "2025-09-30"
    assert bind_reported_profit_attribution(QUESTION + " Còn năm 2024?", context) is None
    assert bind_reported_profit_attribution(QUESTION.replace("AAA", "BBB"), context) is None


@pytest.fixture
def certified():
    common = {
        "document_id": "group",
        "document_sha256": "group-hash",
        "scope": "consolidated",
        "table_id": "main-income",
        "page": 7,
        "col": 5,
        "ticker": "AAA",
        "period_start": "2025-01-01",
        "day": "2025-09-30",
        "unit": "million_vnd",
    }
    return [
        {**common, "source_id": "total", "row_code": "60", "value": "105"},
        {**common, "source_id": "parent", "row_code": "61", "value": "120"},
        {**common, "source_id": "nci", "row_code": "62", "value": "-15"},
        {**common, "source_id": "solo", "row_code": "60", "value": "80000000",
         "unit": "vnd", "scope": "separate", "document_id": "solo", "document_sha256": "solo-hash"},
    ]


def test_reported_attribution_preserves_signed_partition_and_separate_amount(certified):
    text, calculation = reconcile_profit_attribution(certified)
    assert calculation["profit_attribution"] == {
        "total": "105", "parent": "120", "noncontrolling": "-15", "standalone": "80",
    }
    assert "khoản lỗ 15 triệu đồng" in text
    assert "Báo cáo riêng" in text and "80 triệu đồng" in text
    assert calculation["operand_proofs"] == certified


@pytest.mark.parametrize(("index", "override"), [
    (2, {"value": "15"}),
    (2, {"col": 4}),
    (2, {"row_code": "61"}),
    (3, {"scope": "consolidated"}),
    (3, {"period_start": "2025-07-01"}),
])
def test_reported_attribution_requires_matching_scope_and_column(certified, index, override):
    modified = deepcopy(certified)
    modified[index].update(override)
    assert reconcile_profit_attribution(modified) is None
