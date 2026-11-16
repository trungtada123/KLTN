from types import SimpleNamespace

import pytest
from app.integrations.financial_exact_lookup import ExactLookup, _amount
from app.integrations.financial_interim_primary_rows import recover_interim_rows
from app.integrations.financial_publication_validator import metric_names


@pytest.fixture
def filing():
    source = "demo-document"
    registry = {}
    tables = {}

    def box(left, right, top=0.1, bottom=0.85):
        return {"xmin": left, "xmax": right, "ymin": top, "ymax": bottom}

    def text(source_id, page, value, end):
        registry[source_id] = dict(
            source_unit_id=source_id, source_document_id=source, page=page, source_type="text", text=value,
            grounding={"page": page, "box": box(0.2, 0.7), "range": {"start": end - 3, "end": end}},
        )

    def table(table_id, page, width, top, values):
        cells = []
        for row, col, span, value in values:
            identity = f"{table_id}:{row}:{col}"
            cells.append({"id": identity, "row": row, "col": col, "colspan": span, "markdown": value})
            registry[identity] = dict(
                source_unit_id=identity, source_document_id=source,
                source_type="table_cell", page=page, text=value,
                table={"table_id": table_id, "row": row, "col": col, "colspan": span},
                grounding={
                    "page": page,
                    "box": box(0.1 + col * 0.12, 0.1 + (col + span) * 0.12, top + 0.02, top + 0.06),
                },
            )
        tables[table_id] = dict(
            table_id=table_id, page=page, cols=width, cells=cells,
            grounding={"box": box(0.1, 0.1 + width * 0.12, top), "range": {"start": 100}},
        )

    text("balance-title", 2, "Báo cáo tình hình tài chính\nTại ngày 30 tháng 9 năm 2026", 95)
    text("income-title", 4, "Kết quả hoạt động kinh doanh\n9 tháng năm 2026", 95)
    text("period-note", 8, (
        "II. Kỳ kế toán, đơn vị tiền tệ sử dụng trong kế toán\n"
        "Từ ngày 01/01/2026 đến ngày 30/09/2026 là một kỳ kế toán của năm tài chính 2026."
    ), 95)
    text("unit-note", 8, (
        "III. Chuẩn mực và chế độ kế toán áp dụng\n"
        "Báo cáo tài chính tổng hợp giữa niên độ được trình bày bằng Đồng Việt Nam (VND)."
    ), 120)
    table("balance", 2, 5, 0.2, (
        (0, 3, 1, "Số cuối năm"), (0, 4, 1, "Số đầu năm"),
        (1, 0, 1, "Tiền"), (1, 1, 1, "111"), (1, 3, 1, "5,000,000"),
    ))
    table("continued", 3, 5, 0.1, (
        (0, 0, 1, "Nợ phải trả"), (0, 1, 1, "300"),
        (0, 3, 1, "30,000,000"), (0, 4, 1, "20,000,000"),
        (1, 0, 1, "Vay và nợ thuê tài chính ngắn hạn"), (1, 1, 1, "321"),
        (1, 2, 1, "V.15.a"), (1, 3, 1, "5,000,000"), (1, 4, 1, "7,000,000"),
    ))
    table("income", 4, 7, 0.2, (
        (0, 3, 2, "Quý 3 - 2026"), (0, 5, 2, "Lũy kế năm 2026"),
        (1, 3, 1, "Năm nay"), (1, 4, 1, "Năm trước"),
        (1, 5, 1, "9T - Năm nay"), (1, 6, 1, "9T - Năm trước"),
        (2, 0, 1, "LN sau thuế TNDN"), (2, 1, 1, "60"),
        (2, 3, 1, "7,000,000"), (2, 4, 1, "5,000,000"),
        (2, 5, 1, "23,000,000"), (2, 6, 1, "14,000,000"),
    ))
    rows = [{
        "source_id": "continued:0:3", "table_id": "continued", "page": 3, "row": 0, "col": 3,
        "label": "Nợ phải trả", "code": None, "scope": None, "unit": None, "quote": "30,000,000",
        "period_status": "UNRESOLVED", "period_reason": "MISSING_SOURCE_PERIOD",
        "box": registry["continued:0:3"]["grounding"]["box"], "table_box": tables["continued"]["grounding"]["box"],
        "source_kind": "registered_source_cell",
    }]
    candidates = [{
        "table_id": item["table_id"], "status": "VERIFIED",
        "numeric_source_ids": [cell["id"] for cell in item["cells"] if "," in cell["markdown"]],
    } for item in tables.values()]

    def resolve(identity, _index):
        return {
            "period": {
                "status": "UNRESOLVED", "reason": "MISSING_UNIQUE_LOCAL_QUARTER_TITLE"
                if identity["table_id"] == "income" else "MISSING_SOURCE_PERIOD",
            },
            "unit": {"status": "UNRESOLVED"},
        }

    return SimpleNamespace(
        index=dict(registry=registry, source_document_id=source, tables=tables, contexts={}),
        rows=rows, candidates=candidates, resolve=resolve,
    )


def recover(filing):
    return {row["source_id"]: row for row in recover_interim_rows(
        filing.index, filing.rows, filing.candidates, filing.resolve,
    ) if row["period_status"] == "VERIFIED"}


def test_recovers_registered_quarter_and_year_to_date_as_distinct_periods(filing):
    rows = recover(filing)
    cases = {
        "income:2:3": ("2026-07-01", "2026-09-30", "7,000,000"),
        "income:2:4": ("2025-07-01", "2025-09-30", "5,000,000"),
        "income:2:5": ("2026-01-01", "2026-09-30", "23,000,000"),
        "income:2:6": ("2025-01-01", "2025-09-30", "14,000,000"),
    }
    for source, expected in cases.items():
        row = rows[source]
        assert (row["period_start"], row["day"], row["quote"]) == expected
        assert row["period_kind"] == "duration" and row["scope"] == "combined"
        assert row["unit"] == "vnd" and row["unit_source_id"] == "unit-note"
        assert row["period_source_ids"][0] == "income-title"
        assert ExactLookup._valid_cell(row)
    assert _amount("(7,000,000)") == -7_000_000
    assert not ExactLookup._valid_cell({**rows["income:2:3"], "quote": "12,345"})
    assert metric_names("19. LN sau thuế TNDN (60=50-51-52)") == metric_names("lợi nhuận sau thuế")


def test_carries_the_balance_headers_to_aligned_continued_pages(filing):
    rows = recover(filing)
    closing, opening = rows["continued:0:3"], rows["continued:0:4"]
    assert (closing["day"], opening["day"]) == ("2026-09-30", "2026-01-01")
    assert closing["period_source_ids"] == ["balance-title", "balance:0:3", "period-note"]
    assert closing["code"] == "300" and closing["code_source_id"] == "continued:0:1"
    assert rows["continued:1:3"]["code"] == "321"
    assert rows["continued:1:3"]["row_source_id"] == "continued:1:0"
    assert rows["continued:1:4"]["quote"] == "7,000,000"


@pytest.mark.parametrize("missing_part", ["unit", "title", "header", "geometry", "local_unit", "conflict"])
def test_does_not_recover_balance_rows_when_source_proof_is_missing(filing, missing_part):
    index = filing.index
    if missing_part == "unit":
        del index["registry"]["unit-note"]
    elif missing_part == "title":
        del index["registry"]["balance-title"]
    elif missing_part == "header":
        index["registry"]["balance:0:3"]["text"] = "Số đầu kỳ"
    elif missing_part == "geometry":
        index["tables"]["continued"]["grounding"]["box"]["xmin"] = 0.2
    elif missing_part == "local_unit":
        index["tables"]["balance"]["cells"].append({"row": 0, "markdown": "Đơn vị tính: triệu đồng"})
    elif missing_part == "conflict":
        index["contexts"]["continued"] = {"scope": "separate"}
    assert "continued:0:3" not in recover(filing)
