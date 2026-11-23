from copy import deepcopy

import pytest

from scripts.financial_balance_reconciliation import reconcile_balance_units


def balance_rows(document_id, *, unit, factor=1):
    table_box = {"xmin": 0.10, "ymin": 0.20, "xmax": 0.90, "ymax": 0.80}
    rows = []
    for row, (code, label, number) in enumerate([
        ("100", "TÀI SẢN NGẮN HẠN<br>(100 = 110 + 130 + 140)", 55),
        ("110", "Tiền và các khoản tương đương tiền", 13),
        ("130", "Các khoản phải thu ngắn hạn", 23),
        ("140", "Hàng tồn kho (*)", 19),
    ], start=2):
        for col, day, multiplier in (
            (3, "2026-09-30", 2), (4, "2026-01-01", 1),
        ):
            start = 0.54 if col == 3 else 0.70
            top = 0.23 + row * 0.04
            rows.append({
                "document_id": document_id,
                "scope": "consolidated",
                "ticker": "AAA",
                "code": code,
                "label": label,
                "unit": unit,
                "day": day,
                "heading": "BÁO CÁO TÌNH HÌNH TÀI CHÍNH",
                "page": 5,
                "table_id": "table-1",
                "row": row,
                "col": col,
                "source_id": f"cell-{row}-{col}",
                "quote": f"{number * multiplier * factor:,}".replace(",", "."),
                "table_box": table_box,
                "box": {"xmin": start, "ymin": top, "xmax": start + 0.14, "ymax": top + 0.035},
            })
    return rows


@pytest.mark.parametrize(("target_factor", "reference_factor", "reference_unit", "unit"), [
    (1, 1, "vnd", "vnd"),
    (1, 1_000_000, "vnd", "million_vnd"),
    (1_000_000, 1, "million_vnd", "vnd"),
])
def test_other_filing_opening_column_confirms_one_exact_scale(
    target_factor, reference_factor, reference_unit, unit,
):
    target = balance_rows("test-target", unit=None, factor=target_factor)
    reference = balance_rows("verified-reference", unit=reference_unit, factor=reference_factor)
    for row in reference:
        if row["code"] == "140":
            row["label"] = "Hàng tồn kho"
        if row["code"] == "100":
            row["label"] = "Tài sản ngắn hạn"
    for row in target:
        if row["code"] == "110":
            row["label"] = "I. " + row["label"]
        if row["code"] == "100":
            row["label"] = "A- " + row["label"]
    untouched = deepcopy(target)

    recovered = reconcile_balance_units(target, reference)

    assert target == untouched
    assert len(recovered) == len(target)
    assert {row["unit"] for row in recovered} == {unit}
    proof = recovered[0]["unit_reconciliation"]
    assert proof["reference_document_id"] == "verified-reference"
    assert proof["opening_day"] == "2026-01-01"
    assert {item["row_code"] for item in proof["witnesses"]} == {"100", "110", "130", "140"}
    assert {item["reference_unit"] for item in proof["witnesses"]} == {reference_unit}


@pytest.mark.parametrize("change", [
    "different_scope", "different_issuer", "different_date", "same_document", "same_pdf",
    "wrong_statement", "bad_geometry", "missing_closing", "different_row",
    "contradictory_amount", "insufficient_overlap", "reconciled_reference",
    "conflicting_scales", "ambiguous_code",
])
def test_refuses_missing_or_conflicting_source_proof(change):
    target = balance_rows("test-target", unit=None)
    reference = balance_rows("verified-reference", unit="vnd")
    if change == "different_scope":
        reference = [{**row, "scope": "separate"} for row in reference]
    elif change == "different_issuer":
        reference = [{**row, "ticker": "BBB"} for row in reference]
    elif change == "different_date":
        reference = [{**row, "day": "2026-01-02"} for row in reference]
    elif change == "same_document":
        reference = [{**row, "document_id": "test-target"} for row in reference]
    elif change == "same_pdf":
        for row in [*target, *reference]:
            row["document_sha256"] = "0" * 64
    elif change == "wrong_statement":
        target = [{**row, "heading": "BÁO CÁO KẾT QUẢ KINH DOANH"} for row in target]
    elif change == "bad_geometry":
        target[0]["box"] = {}
    elif change == "missing_closing":
        target = [row for row in target if row["day"] == "2026-01-01"]
    elif change == "different_row":
        for row in target:
            if row["day"] == "2026-01-01":
                row["row"] += 1
    elif change == "contradictory_amount":
        reference[-1]["quote"] = "24"
    elif change == "insufficient_overlap":
        reference[1]["label"] = "Tổng tài sản"
        reference[3]["label"] = "Đầu tư tài chính ngắn hạn"
    elif change == "reconciled_reference":
        reference = [{**row, "unit_reconciliation": {"reason": "earlier"}} for row in reference]
    elif change == "conflicting_scales":
        reference.extend(balance_rows("other-filing", unit="million_vnd"))
    elif change == "ambiguous_code":
        target[-1]["code"] = target[-3]["code"]

    assert reconcile_balance_units(target, reference) == []
