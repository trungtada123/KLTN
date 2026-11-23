import json
from datetime import date

import pytest
from app.contexts.query.application.inventory_collateral_intent import (
    COLLATERAL_INVENTORY,
    TOTAL_INVENTORY,
    inventory_collateral_intent,
    is_inventory_collateral_difference,
)
from app.contexts.query.application.query_plan import FinancialExpression
from app.integrations.financial_inventory_collateral import _inventory_note_values

_BOX = {"xmin": 0.2, "ymin": 0.3, "xmax": 0.4, "ymax": 0.5}


def _unit(source_id, source_type, text, start, end=None, *, row=None, col=None):
    anchor = {"page": 9, "range": {"start": start, "end": end or start + len(text)}, "box": _BOX}
    result = {
        "source_unit_id": source_id, "source_document_id": "report", "page": 9,
        "text": text, "source_type": source_type, "grounding": anchor, "atomic_grounding": [anchor],
    }
    if source_type == "table_cell":
        result.update(
            block_id="table", cell_id=source_id,
            table={"table_id": "table", "row": row, "col": col},
        )
    return result


def _registry_fixture(note):
    return [
        _unit("table", "table", "<table>…</table>", 31, 319),
        *[_unit(f"cell-{i}", "table_cell", text, 45 + 25 * i, row=row, col=col)
          for i, (row, col, text) in enumerate([
              (0, 1, "30/06/2027 (VND)"), (0, 3, "01/01/2027 (VND)"),
              (1, 1, "Giá gốc"), (1, 3, "Giá gốc"), (4, 0, "Tổng cộng"),
              (4, 1, "90.000.000"), (4, 3, "80.000.000"),
          ])],
        _unit("section", "text", "7.2 Hàng tồn kho", 13),
        _unit("note", "text", note, 321),
    ]


_NOTE = (
    "Giá trị hàng tồn kho dùng để cầm cố, thế chấp các khoản vay tại ngày 30/6/2027 là "
    "27.000.000 VND\n(tại ngày 1/01/2027 là 40.000.000 VND).\n"
)


def test_collateral_uses_pinned_note_and_matched_balance_date_headers():
    values = _inventory_note_values("report", [json.dumps(row) for row in _registry_fixture(_NOTE)])
    current, opening = date(2027, 6, 30), date(2027, 1, 1)
    assert {key: val.amount for key, val in values.items()} == {
        ("total", current): 90_000_000, ("total", opening): 80_000_000,
        ("pledged", current): 27_000_000, ("pledged", opening): 40_000_000,
    }
    assert values[("total", current)].citation["source_id"] == "cell-5"
    assert values[("pledged", current)].citation["source_id"] != (
        values[("pledged", opening)].citation["source_id"]
    )
    assert values[("pledged", current)].box == _BOX


@pytest.mark.parametrize("note", [
    _NOTE.replace("1/01/2027", "31/12/2026"),
    _NOTE.replace("40.000.000 VND", "40.000.000 USD"),
    _NOTE.replace("27.000.000", "99.000.000"),
    _NOTE.replace("hàng tồn kho", "máy móc"),
])
def test_collateral_rejects_conflicting_dated_units_or_asset_context(note):
    rows = [json.dumps(row) for row in _registry_fixture(note)]
    assert not _inventory_note_values("report", rows)


def test_comparison_cannot_divide_a_pledged_amount_by_another_dates_total():
    current = {"kind": "date", "date": "2027-06-30"}
    prior = {"kind": "date", "date": "2027-01-01"}
    expression = FinancialExpression.model_validate({
        "inputs": [
            {"id": "pledged_now", "metric": COLLATERAL_INVENTORY, "time_scope": current},
            {"id": "total_now", "metric": TOTAL_INVENTORY, "time_scope": current},
            {"id": "pledged_prior", "metric": COLLATERAL_INVENTORY, "time_scope": prior},
            {"id": "total_prior", "metric": TOTAL_INVENTORY, "time_scope": prior},
        ],
        "steps": [
            {"id": "rate_now", "op": "percent_of_total", "args": ["pledged_now", "total_now"]},
            {"id": "rate_prior", "op": "percent_of_total",
             "args": ["pledged_prior", "total_prior"]},
            {"id": "delta", "op": "percentage_point_difference",
             "args": ["rate_now", "rate_prior"]},
        ],
        "result": "delta", "result_unit": "percentage_point",
    })
    assert inventory_collateral_intent("Tỷ lệ hàng tồn kho đem cầm cố thay đổi mấy điểm phần trăm?")
    assert is_inventory_collateral_difference(expression)
    expression.steps[0].args, expression.steps[1].args = (
        ["pledged_now", "total_prior"], ["pledged_prior", "total_now"],
    )
    assert not is_inventory_collateral_difference(expression)
