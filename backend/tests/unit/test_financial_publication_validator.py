"""Source-positive and hostile publication controls; no live quality measurement."""

from copy import deepcopy
from datetime import date
from types import SimpleNamespace

import pytest
from app.integrations import financial_publication_validator, financial_query_tasks
from app.integrations.financial_publication_validator import (
    _column_duration_period,
    _merged_cell_lines,
    _note_comparison_scales,
    _note_heading,
    _note_period_header,
    _primary_statement_headers,
    _prove_gross_loan_rows,
    _statement_period_witness,
    _table_presentation_unit,
    has_numeric_claim,
    preferred_candidates,
    row_matches,
    source_rows_with_report_context,
    table_matches,
)
from test_financial_query_tasks import Reports, cell, executor, task


def test_registered_source_snapshot_transports_vietnamese_as_utf8(tmp_path, monkeypatch):
    runner = financial_publication_validator.subprocess.run
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)

    def source_reader(command, **kwargs):
        assert kwargs["encoding"] == "utf-8"
        options = command[1:command.index("-m")]
        program = (
            "import json, sys; assert sys.flags.utf8_mode; "
            "print(json.dumps({'manifest_hash': 'manifest', "
            "'label': 'K\\u1ef3 tr\\u01b0\\u1edbc'}, ensure_ascii=False))"
        )
        return runner([command[0], *options, "-c", program], **kwargs)

    monkeypatch.setattr(financial_publication_validator.subprocess, "run", source_reader)
    monkeypatch.setattr(financial_publication_validator, "_pins_valid", lambda _: True)

    result = financial_publication_validator._snapshot(str(tmp_path), "manifest", "test-report")

    assert result["label"] == "Kỳ trước"


def test_six_month_column_headers_prove_exact_comparative_period():
    table = {"page": 10, "table_id": "income"}
    registry = {
        key: {
            "page": 10, "text": text,
            "table": {"table_id": "income", "row": row, "col": col, "colspan": colspan},
        }
        for key, text, row, col, colspan in (
            ("count", "Kỳ sáu tháng kết thúc ngày", 0, 3, 2),
            ("current", "30.6.2025 Triệu VND", 1, 3, 1),
            ("prior", "30.6.2024<br>Triệu VND", 1, 4, 1),
        )
    }
    index = {"registry": registry}
    witnesses = [{"source_unit_id": key} for key in registry]
    for col, year, key in ((3, 2025, "current"), (4, 2024, "prior")):
        result = _column_duration_period(index, table, {"row": 4, "col": col}, witnesses)
        assert result["period_status"] == "VERIFIED"
        assert result["period_start"] == f"{year}-01-01"
        assert result["day"] == f"{year}-06-30"
        assert result["period_source_ids"] == ["count", key]
    assert not _column_duration_period(index, table, {"row": 4, "col": 5}, witnesses)
    registry["count"]["table"]["colspan"] = 1
    assert not _column_duration_period(index, table, {"row": 4, "col": 4}, witnesses)
    registry["current"]["text"] = "29.6.2025 Triệu VND"
    assert not _column_duration_period(index, table, {"row": 4, "col": 3}, witnesses)


def test_bank_income_heading_matches_primary_statement():
    assert table_matches(
        "income_statement", {"heading": "BÁO CÁO KẾT QUẢ HOẠT ĐỘNG RIÊNG GIỮA NIÊN ĐỘ"},
    )
    assert not table_matches(
        "income_statement", {"heading": "BÁO CÁO LƯU CHUYỂN TIỀN TỆ RIÊNG GIỮA NIÊN ĐỘ"},
    )


@pytest.mark.parametrize("abbreviation", ["CDKT", "BCĐKT"])
def test_balance_sheet_abbreviation_does_not_match_other_statements(abbreviation):
    assert table_matches(abbreviation, {"statement": "statement_of_financial_position"})
    assert not table_matches(abbreviation, {"statement": "cash_flow"})


def test_loan_receivables_alias_keeps_specific_accounts_distinct():
    request = task(metrics=["loan_receivables"], constraints={})
    source = cell(label="Các khoản cho vay")
    assert row_matches(request, source)
    assert not row_matches(request, {**source, "label": "Dự phòng rủi ro cho vay khách hàng"})


@pytest.mark.parametrize(("metric", "printed", "neighbor"), [
    ("Doanh thu thuần", "3. DT thuần về bán hàng và cung cấp dịch vụ (10=01-02)",
     "DT thuần từ hoạt động tài chính"),
    ("Lợi nhuận gộp", "5. LN gộp về bán hàng và cung cấp dịch vụ (20=10-11)",
     "LN gộp của công ty mẹ"),
])
def test_primary_statement_expands_only_equivalent_abbreviated_labels(metric, printed, neighbor):
    request = task(metrics=[metric], constraints={"table": "income_statement"})
    source = cell(label=printed, statement="income")
    assert row_matches(request, source, printed_names=True)
    assert not row_matches(request, {**source, "label": neighbor}, printed_names=True)
    assert not row_matches(request, {**source, "statement": "cash_flow", "heading": ""})


def test_balance_total_matches_a_section_letter_and_footnote_marker():
    request = task(metrics=["A- TÀI SẢN NGẮN HẠN (**)"], constraints={})
    source = cell(label="TÀI SẢN NGẮN HẠN<br>(100=110+130+140+160)", code="100")
    assert row_matches(request, source, printed_names=True)
    assert not row_matches(request, {**source, "label": "TÀI SẢN DÀI HẠN"}, printed_names=True)


def test_service_only_sales_and_cost_keep_their_primary_statement_labels():
    revenue = cell(label="Doanh thu thuần về cung cấp dịch vụ<br>(10=01-02)", code="10", statement="income")
    costs = cell(label="Giá vốn dịch vụ cung cấp", code="11", statement="income")
    generic = task(metrics=["Doanh thu thuần"], constraints={})
    assert row_matches(generic, revenue, printed_names=True)
    assert not row_matches(generic, {**revenue, "code": "01"}, printed_names=True)
    assert row_matches(task(metrics=["Doanh thu thuần cung cấp dịch vụ"], constraints={}),
                       revenue, printed_names=True)
    assert row_matches(task(metrics=["Doanh thu thuần dịch vụ"], constraints={}),
                       revenue, printed_names=True)
    assert not row_matches(task(metrics=["Doanh thu thuần bán hàng và cung cấp dịch vụ"], constraints={}),
                           revenue, printed_names=True)
    request = task(metrics=["Giá vốn"], constraints={})
    assert row_matches(request, costs)
    assert not row_matches(request, {**costs, "code": "101"})
    assert not row_matches(request, {**costs, "statement": "notes", "heading": ""})


def test_operating_cash_flow_matches_cash_flow_statement_only():
    request = task(metrics=["operating_cash_flow"], constraints={})
    source = cell(label="Lưu chuyển tiền thuần từ hoạt động kinh doanh")
    assert row_matches(request, source)
    assert row_matches(
        request, {**source, "label": "Lưu chuyển tiền thuần từ các hoạt động kinh doanh"},
        printed_names=True,
    )
    assert not row_matches(request, {**source, "label": "Lưu chuyển tiền thuần trong kỳ"})
    assert not row_matches(request, {**source, "statement": "income_statement", "heading": ""})


def test_inventory_after_provision_requires_net_row_even_when_amounts_match():
    request = task(metrics=["Hàng tồn kho sau dự phòng"], constraints={})
    total = cell(label="IV. Hàng tồn kho", code="140", amount="100",
                 statement="statement_of_financial_position")
    gross = {**total, "label": "Hàng tồn kho", "code": "141"}
    assert row_matches(request, total, printed_names=True)
    assert not row_matches(request, gross, printed_names=True)
    assert not row_matches(request, {**total, "statement": "income_statement", "heading": ""})


def test_metric_slug_keeps_income_distinct_from_cash_inflows():
    request = task(metrics=["doanh_thu_tai_chinh"], constraints={})
    revenue = cell(label="Doanh thu hoạt động tài chính", statement="income_statement", heading="")
    assert row_matches(request, revenue, printed_names=True)
    money = {**revenue, "label": "Tiền thu lãi cho vay, cổ tức và lợi nhuận được chia",
             "statement": "cash_flow"}
    assert not row_matches(request, money, printed_names=True)


def _numbered_customer_loan_rows():
    positions, registry, cells, values = {}, {}, {}, []
    columns = {
        7: ("VI", "Cho vay khách hàng", "90.000", "110.000"),
        8: ("1", "Cho vay khách hàng", "100.000", "120.000"),
        9: ("2", "Dự phòng rủi ro cho vay khách hàng", "(10.000)", "(10.000)"),
    }
    box = {"xmin": .2, "ymin": .2, "xmax": .3, "ymax": .3}
    for position, content in columns.items():
        positions[position] = []
        for col, quote in enumerate(content):
            identity = f"r{position}c{col}"
            entry = dict(id=identity, row=position, col=col, markdown=quote)
            positions[position].append(entry)
            cells[identity] = ("balance", entry)
            registry[identity] = {
                "source_document_id": "pdf", "source_type": "table_cell", "page": 9, "text": quote,
                "table": {"table_id": "balance", "row": position, "col": col},
                "grounding": {"page": 9, "box": box},
            }
            if col >= 2:
                values.append(dict(
                    source_id=identity, label=content[1], row=position, col=col, quote=quote,
                    page=9, table_id="balance", day="2025-06-30" if col == 3 else "2024-12-31",
                    scope="separate", unit="million_vnd", period_kind="instant",
                    period_status="VERIFIED", statement="statement_of_financial_position",
                ))
    return {"registry": registry, "cells": cells, "source_document_id": "pdf"}, positions, values


@pytest.mark.parametrize("damage", [None, "source_id", "child", "period", "scope", "unit", "value"])
def test_gross_loan_matches_only_with_same_column_registered_breakdown(damage):
    index, positions, values = _numbered_customer_loan_rows()
    current = values[-1]
    if damage == "source_id":
        index["registry"]["r8c3"]["source_document_id"] = "another-pdf"
    elif damage == "child":
        positions[9][0]["markdown"] = index["registry"]["r9c0"]["text"] = "3"
    elif damage == "period":
        current["day"] = "2024-12-31"
    elif damage in {"scope", "unit"}:
        current[damage] = "consolidated" if damage == "scope" else "vnd"
    elif damage == "value":
        current["quote"] = "(10.001)"
        index["registry"]["r9c3"]["text"] = index["cells"]["r9c3"][1]["markdown"] = current["quote"]
    _prove_gross_loan_rows(index, {"table_id": "balance", "page": 9}, positions,
                           {"r7c1", "r8c1", "r9c1"}, values)
    net, gross, allowance = values[1::2]
    request = task(metrics=["gross_customer_loans"], constraints={},
                   time_scope={"kind": "date", "date": "2025-06-30"})
    assert not row_matches(request, net)
    assert not row_matches(request, allowance)
    assert row_matches(request, gross) == (damage is None)
    assert net["source_id"] == "r7c3" and gross["source_id"] == "r8c3"
    if damage is None:
        assert gross["loan_balance_source_ids"] == [
            "r7c1", "r8c1", "r9c1", "r7c0", "r8c0", "r9c0", "r7c3", "r8c3", "r9c3",
        ]
        prior = request.model_copy(update={"time_scope": request.time_scope.model_copy(
            update={"date": date(2024, 12, 31)},
        )})
        assert row_matches(prior, values[2])
        assert not row_matches(prior, gross)


def test_explicit_printed_gross_loan_label_qualifies_without_a_breakdown():
    request = task(metrics=["Dư nợ cho vay khách hàng trước khi trừ dự phòng"], constraints={})
    source = cell(label="Cho vay khách hàng gộp", statement="statement_of_financial_position", heading="")
    assert row_matches(request, source)
    assert not row_matches(request, {**source, "label": "Dư nợ khách hàng"})


def test_primary_statement_form_unit_owns_both_periods_from_canonical_top_band():
    cells = [
        dict(id=key, markdown=quote, row=row, col=col)
        for key, quote, row, col in (
            ("form", "MẪU SỐ B 02a-DN<br>Đơn vị: VND", 0, 4),
            ("ma", "Mã", 1, 1), ("so", "số", 2, 1),
            ("period", "Từ ngày 01/01/2026", 1, 3),
        )
    ]
    table = {"table_id": "income", "page": 10, "cells": cells}
    index = {"source_document_id": "pdf", "registry": {
        cell["id"]: {
            "source_document_id": "pdf", "source_type": "table_cell", "page": 10,
            "text": cell["markdown"],
            "table": {"table_id": "income", "row": cell["row"], "col": cell["col"]},
            "grounding": {"page": 10, "box": {"xmin": .1, "xmax": .2, "ymin": .2, "ymax": .3}},
        }
        for cell in cells
    }}
    item = {"period_revision_proof": {"header_band_end_row_exclusive": 3}}
    heading = "BÁO CÁO KẾT QUẢ HOẠT ĐỘNG KINH DOANH RIÊNG GIỮA NIÊN ĐỘ"
    assert _primary_statement_headers(index, table, item, heading) == (
        {"unit": "vnd", "unit_source_id": "form"}, {1: 2},
    )
    assert _primary_statement_headers(index, table, item, "Thuyết minh báo cáo tài chính") == (
        {}, {},
    )
    assert _primary_statement_headers(index, table, item, "Báo cáo lưu chuyển tiền tệ")[0] == {}

    competing = {"id": "usd", "row": 0, "col": 3, "markdown": "USD"}
    mixed_top_band = {**table, "cells": [*cells, competing]}
    assert _primary_statement_headers(index, mixed_top_band, item, heading)[0] == {}
    index["registry"]["form"]["page"] = 9
    assert _primary_statement_headers(index, table, item, heading) == ({}, {1: 2})
    index["registry"]["so"]["text"] = "Số lỗi OCR"
    assert _primary_statement_headers(index, table, item, heading) == ({}, {})


def test_note_section_is_bound_to_its_own_registered_header():
    table = {
        "table_id": "note-table", "page": 7,
        "cells": [
            {"id": "title", "markdown": "IV.11 Chi phí tài chính", "row": 0, "col": 0},
            {"id": "line", "markdown": "IV.28 Khoản mục khác", "row": 2, "col": 0},
        ],
    }
    registry = {
        source["id"]: {"page": 7, "text": source["markdown"]} for source in table["cells"]
    }
    item = {"period_revision_proof": {"header_band_end_row_exclusive": 1}}
    assert _note_heading({"registry": registry}, table, item) == {
        "section_ref": "IV.11", "section_source_id": "title", "statement": "notes",
        "heading": "IV.11 Chi phí tài chính",
    }
    registry["title"]["page"] = 6
    assert not _note_heading({"registry": registry}, table, item)


def test_full_width_registered_note_caption_disambiguates_preceding_page_heading():
    title = "4. Tiền và các khoản tương đương tiền"
    earlier = "3. Tóm tắt các chính sách kế toán chủ yếu"
    cell = {"id": "title", "row": 0, "col": 0, "colspan": 3, "markdown": title}
    table = {"table_id": "note-table", "page": 24, "cols": 3, "cells": [cell]}
    item = {
        "period_revision_proof": {"header_band_end_row_exclusive": 2},
        "headings": [{"proof": {"source_unit_id": "prior-note", "exact_quote": earlier}}],
    }
    registry = {
        "title": {
            "page": 24, "text": title, "source_type": "table_cell", "source_document_id": "fpt",
            "table": {"table_id": "note-table", "row": 0, "col": 0, "colspan": 3},
        },
        "prior-note": {"page": 24, "text": earlier},
    }
    index = {"registry": registry, "source_document_id": "fpt"}
    assert _note_heading(index, table, item)["section_ref"] == "4"

    other = {"id": "competing", "row": 1, "col": 0, "colspan": 1, "markdown": earlier}
    registry["competing"] = {"page": 24, "text": earlier}
    assert not _note_heading(index, {**table, "cells": [cell, other]}, item)

    registry["title"]["table"]["table_id"] = "other-table"
    assert not _note_heading(index, table, item)


def test_note_period_uses_its_local_column_and_verifies_the_full_interval():
    text = "Từ 01/01/2024<br>đến 30/06/2024"
    table = {"table_id": "notes", "page": 9}
    record = {"page": 9, "text": text,
              "table": {"table_id": "notes", "row": 0, "col": 2, "colspan": 1}}
    index = {"registry": {"period": record}}
    cell = {"row": 2, "col": 2}
    period = {
        "status": "VERIFIED", "reason": "EXPLICIT_SOURCE_INTERVAL",
        "value": {"period_start": "2024-01-01", "period_end": "2024-06-30"},
        "witnesses": [
            {"kind": "CANONICAL_COLUMN_HEADER", "source_unit_id": "period", "exact_quote": text},
        ],
    }
    assert _note_period_header(index, table, cell, period) == "period"
    assert _note_period_header(index, table, {**cell, "col": 3}, period) is None
    assert _note_period_header(index, table, cell, {
        **period, "value": {**period["value"], "period_start": "2024-04-01"},
    }) is None


def test_note_comparison_requires_like_periods_and_no_conflicting_unit():
    current = dict(
        section_source_id="title", row_source_id="label", section_ref="IV.11",
        period_status="VERIFIED", note_period_header_id="head-a", unit=None,
        note_comparison_header=[],
        unit_reason="MISSING_SOURCE_UNIT_OWNERSHIP", table_id="note", row=3, col=1,
        day="2025-06-30", period_start="2025-01-01", scope="separate",
    )
    prior = {**current, "col": 2, "day": "2024-06-30", "period_start": "2024-01-01",
             "note_period_header_id": "head-b"}
    for changes in (
        {"unit_reason": "EXPLICIT_SOURCE_UNIT_DECLARATIONS_CONFLICT"},
        {"period_start": "2024-04-01"}, {"row_source_id": "another-label"}, {"col": 1},
        {"note_period_header_id": "head-a"},
        {"note_comparison_header": ["Tỷ đồng"]},
    ):
        pair = [dict(current), {**prior, **changes}]
        _note_comparison_scales(pair, "report")
        assert all("comparison_scale" not in row for row in pair)
    pair = [dict(current), dict(prior)]
    _note_comparison_scales(pair, "report")
    assert pair[0]["comparison_scale"] == pair[1]["comparison_scale"]


def test_note_cell_matches_printed_section_and_label_without_aliasing_a_different_row():
    requested = task(
        metrics=["Phí lãi vay ngân hàng"],
        constraints={"scope": "separate", "table": "notes", "section_ref": "IV.11"},
        time_scope={"kind": "date_range", "start": "2025-01-01", "end": "2025-06-30"},
    )
    registered = cell(
        label="- Phí lãi vay NH", statement="notes", code=None, section_ref="IV.11",
        section_source_id="heading", period_start="2025-01-01",
    )
    assert row_matches(requested, registered, printed_names=True)
    assert not row_matches(requested, {**registered, "section_ref": "IV.12"}, printed_names=True)
    assert not row_matches(requested, {**registered, "day": "2024-06-30"}, printed_names=True)
    assert not row_matches(requested, {**registered, "label": "Chi phí lãi vay"}, printed_names=True)


def test_note_group_order_and_asset_parent_do_not_erase_distinctions():
    debt = task(metrics=["Nợ dưới tiêu chuẩn nhóm 3"], constraints={
        "scope": "separate", "table": "notes", "section_ref": "9.3",
    }, time_scope={"kind": "date", "date": "2025-06-30"})
    group = cell(label="Nhóm 3 - Nợ dưới tiêu chuẩn", section_ref="9.3", section_source_id="heading",
                 statement="notes", duration_months=None)
    assert row_matches(debt, group, printed_names=True)
    assert not row_matches(debt, {**group, "label": "Nhóm 4 - Nợ nghi ngờ"}, printed_names=True)
    assert not row_matches(debt, {**group, "label": "Nhóm 4 - Nợ dưới tiêu chuẩn"}, printed_names=True)

    depreciation = task(metrics=["Giá trị hao mòn lũy kế của tài sản cố định hữu hình"], constraints={
        "scope": "separate", "table": "statement_of_financial_position",
    }, time_scope={"kind": "date", "date": "2025-06-30"})
    row = cell(label="- Giá trị khấu hao luỹ kế", statement="statement_of_financial_position",
               parent_label="1. Tài sản cố định hữu hình", parent_source_id="parent", duration_months=None)
    assert row_matches(depreciation, row, printed_names=True)
    assert not row_matches(depreciation, {**row, "parent_label": "Tài sản cố định vô hình"}, printed_names=True)
    assert not row_matches(depreciation, {**row, "parent_source_id": None}, printed_names=True)
    assert not row_matches(depreciation.model_copy(update={
        "constraints": depreciation.constraints.model_copy(update={"exclude": ["tài sản cố định hữu hình"]}),
    }), row, printed_names=True)


@pytest.mark.parametrize(("term", "correct", "neighbor"), [
    ("tiền và tương đương tiền", "Tiền và các khoản tương đương tiền", "Tiền"),
    ("tiền cộng tương đương tiền", "Tiền và các khoản tương đương tiền", "Tiền"),
    ("cash_and_cash_equivalents", "Tiền và các khoản tương đương tiền", "Tiền"),
    ("nợ ngắn hạn", "Nợ phải trả ngắn hạn", "Vay và nợ thuê tài chính ngắn hạn"),
    ("total_liabilities", "Nợ phải trả", "Nợ dài hạn"),
    ("short_term_borrowings", "Vay ngắn hạn", "Nợ phải trả ngắn hạn"),
])
def test_short_balance_labels_do_not_match_their_components(term, correct, neighbor):
    lookup = task(metrics=[term], constraints={"scope": "separate"},
                  time_scope={"kind": "date", "date": "2025-06-30"})
    row = cell(label=correct, statement="statement_of_financial_position", duration_months=None)
    assert row_matches(lookup, row)
    assert not row_matches(lookup, {**row, "label": neighbor})


def test_merged_cell_lines_preserve_only_ordered_amounts_located_in_pdf():
    box = {"xmin": 0.5, "ymin": 0.3, "xmax": 0.9, "ymax": 0.5}
    row = {
        "source_id": "merged", "label": "Chi phí tài chính<br>- Trong đó: Chi phí lãi vay",
        "code": "22<br>23", "quote": "1.200<br>(1.100)", "page": 1,
        "box": box, "table_box": box,
    }
    words = [
        (60, 32, 80, 35, "1.200"), (60, 38, 80, 41, "(1.100)"),
        (30, 38, 49, 41, "900"),  # Adjacent column.
    ]
    page = SimpleNamespace(
        rect=SimpleNamespace(width=100, height=100),
        get_text=lambda mode: words,
    )
    label, code = {"id": "label"}, {"id": "code"}
    first, second = _merged_cell_lines([page], row, label, code)
    assert (first["label"], first["code"], first["quote"]) == ("Chi phí tài chính", "22", "1.200")
    assert (second["label"], second["code"], second["quote"]) == (
        "Chi phí lãi vay", "23", "(1.100)",
    )
    assert second["source_id"] == "merged-line-2" and second["merged_value_source_id"] == "merged"
    assert second["box"] == {"xmin": 0.6, "ymin": 0.38, "xmax": 0.8, "ymax": 0.41}
    assert not _merged_cell_lines([page], {**row, "code": "22"}, label, code)
    assert not _merged_cell_lines([page], {**row, "quote": "(1.100)<br>1.200"}, label, code)


@pytest.mark.asyncio
@pytest.mark.parametrize("metric,change,second_match,expected", [
    ("Cash movement", {}, False, "complete"),
    ("Dòng Cash movement", {"label": "3. Cash movement"}, False, "complete"),
    ("Dòng Cash movement from investing", {}, False, "review_required"),
    ("Cash movement", {"scope": "consolidated"}, False, "review_required"),
    ("Cash movement", {"code": "40"}, False, "review_required"),
    (
        "Cash movement", {"period_start": "2024-01-01", "day": "2024-06-30"},
        False, "review_required",
    ),
    ("Cash movement", {}, True, "review_required"),
])
async def test_split_lookup_publishes_only_a_unique_matching_cell(
    monkeypatch, metric, change, second_match, expected,
):
    row = cell("split-value", **{
        "source_kind": "registered_split_cell", "period_status": "VERIFIED",
        "period_start": "2025-01-01", "unit_page": 4, "unit_quote": "Đơn vị tính: VNĐ",
        "row_source_id": "left-label", "code_source_id": "left-code", **change,
    })
    rows = [row, {**row, "source_id": "competing-value"}] if second_match else [row]
    reports = Reports(rows=[cell("report-period-anchor", code="99")])
    reports.outputs = [reports.public("unverified-cell")]
    published = []

    def publish(_owner, _document, source_id, *, include_source_catalog):
        assert include_source_catalog
        published.append(source_id)
        return reports.public(source_id, row["quote"])

    reports.answer_registered_cell = publish
    monkeypatch.setattr(financial_query_tasks, "registered_source_rows", lambda *_: rows)

    result = await executor(reports)(task(metrics=[metric]), {})

    assert result["status"] == expected
    if expected == "complete":
        assert reports.calls == []
        assert published == ["split-value"]
        proof = result["verified_numeric"]
        assert proof["row_source_id"] == "left-label"
        assert proof["code_source_id"] == "left-code"
        assert proof["unit_page"] == 4
    else:
        assert published == []
        assert len(reports.calls) == 1
        assert not result["financial"]["citations"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,expected", [
    ("unique", "complete"), ("no_verified_period", "source_limited"),
    ("ambiguous", "source_limited"),
])
async def test_column_only_lookup_requires_a_unique_proved_date(monkeypatch, mode, expected):
    row = cell(
        "opening", "2025-01-01", source_kind="registered_source_cell",
        period_role="opening" if mode != "no_verified_period" else None,
        statement="statement_of_financial_position", duration_months=None,
    )
    candidates = [row]
    if mode == "ambiguous":
        candidates.append({**row, "source_id": "another"})
    reports = Reports(rows=[cell("report-scope-anchor", code="99")])
    reports.answer_registered_cell = (
        lambda _owner, _document, source_id, **_: reports.public(source_id, row["quote"])
    )
    monkeypatch.setattr(financial_query_tasks, "registered_source_rows", lambda *_: candidates)
    result = await executor(reports)(task(
        time_scope={"kind": "unspecified"},
        constraints={
            "table": "statement_of_financial_position", "scope": "separate",
            "row_code": "50", "column": "Số đầu kỳ",
        },
    ), {})
    assert result["status"] == expected
    assert reports.calls == []
    if mode == "unique":
        assert result["verified_numeric"]["day"] == "2025-01-01"
        assert result["verified_numeric"]["source_id"] == "opening"
    else:
        assert "Số đầu kỳ" in result["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("retry,change,expected", [
    (False, {}, "review_required"),
    (True, {}, "complete"),
    (True, {"scope": "consolidated"}, "review_required"),
    (True, {"day": "2024-06-30"}, "review_required"),
    (True, {"column_labels": ["USD"]}, "review_required"),
    (True, {"period_status": "UNRESOLVED"}, "review_required"),
])
async def test_targeted_retry_uses_verified_metadata_once(monkeypatch, retry, change, expected):
    canonical = cell(
        "canonical-cell", label="Tiền gửi của khách hàng",
        statement="currency_risk", duration_months=None, unit="million_vnd",
        period_status="VERIFIED", column_labels=["Tổng cộng"],
    )
    canonical.update(change)
    reports = Reports(rows=[cell("report-period-anchor")])
    reports.settings.financial_reports_targeted_retry = retry
    reports.outputs = [reports.public("unverified-cell", quote="1.200")]
    selected = []

    def publish(_owner, _document, source_id, *, include_source_catalog):
        assert include_source_catalog
        selected.append(source_id)
        return reports.public(source_id, canonical["quote"])

    reports.answer_registered_cell = publish
    monkeypatch.setattr(financial_query_tasks, "registered_source_rows", lambda *_: [canonical])
    requested = task(
        metrics=["tiền gửi khách hàng bằng ngoại tệ"],
        time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={"table": "currency_risk", "scope": "separate", "column": "Tổng cộng"},
    )
    result = await executor(reports)(requested, {})
    assert result["status"] == expected
    assert len(reports.calls) == (0 if expected == "complete" else 1)
    assert selected == (["canonical-cell"] if expected == "complete" else [])
    if expected == "complete":
        assert result["verified_numeric"]["source_id"] == "canonical-cell"
        assert result["source_recovery"]["status"] == "recovered"
    else:
        assert result["financial"]["citations"] == []


@pytest.mark.parametrize("heading,table,header,expected", [
    ("Rủi ro tiền tệ", "table-1", "USD", {"unit": "million_vnd", "unit_source_id": "declared"}),
    ("Rủi ro tiền tệ", "table-2", "USD", {}),
    ("Bảng khác", "table-1", "USD", {}),
    ("Rủi ro tiền tệ", "table-1", "Nghìn USD", {}),
])
def test_currency_bucket_uses_verified_table_presentation_unit(heading, table, header, expected):
    unit = {
        "reason": "COLUMN_CURRENCY_ATTRIBUTE_AND_PRESENTATION_UNIT_NEED_REVIEW",
        "witnesses": [
            {"kind": "TABLE_UNIT_DECLARATION", "source_unit_id": "declared",
             "exact_quote": "Đơn vị: Triệu VND"},
            {"kind": "COLUMN_UNIT", "source_unit_id": "bucket", "exact_quote": header},
        ],
    }
    index = {"registry": {
        "declared": {"text": "Đơn vị: Triệu VND", "table": {"table_id": table}},
        "bucket": {"text": header, "table": {"table_id": "table-1"}},
    }}
    assert _table_presentation_unit(unit, index, "table-1", heading) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker", ["AAA", "BBB", "CCC"])
async def test_profit_primary_role_recovers_available_cell_despite_equal_cashflow_input(ticker):
    primary = cell(
        "primary", label="Tổng lợi nhuận kế toán trước thuế (50=30+40)",
        statement="income", heading="BÁO CÁO KẾT QUẢ HOẠT ĐỘNG KINH DOANH RIÊNG",
    )
    reconciliation = cell(
        "cashflow-input", code="01", label="Lợi nhuận trước thuế", quote=primary["quote"],
    )
    reports = Reports(ticker, rows=[reconciliation, primary])
    reports.answer_registered_cell = lambda _owner, _doc, sid: reports.public(sid)
    requested = task(ticker, metrics=["pretax_profit"], constraints={"scope": "separate"})
    result = await executor(reports)(requested, {})
    assert result["status"] == "complete"
    assert result["verified_numeric"]["source_id"] == "primary"
    assert reports.calls == []


@pytest.mark.parametrize("table,code,source", [
    (None, None, "primary"),
    ("cash_flow", "01", "cashflow-input"),
    ("income_statement", "50", "primary"),
])
def test_primary_preference_preserves_explicit_source_role(table, code, source):
    rows = [
        cell("primary", label="Lợi nhuận trước thuế", statement="income"),
        cell("cashflow-input", code="01", label="Lợi nhuận trước thuế"),
    ]
    requested = task(
        metrics=["pretax_profit"],
        constraints={"scope": "separate", "table": table, "row_code": code},
    )
    assert [row["source_id"] for row in preferred_candidates(requested, rows)] == [source]


@pytest.mark.asyncio
async def test_aftertax_is_bound_by_full_metric_even_when_pretax_value_is_equal():
    rows = [
        cell("pretax", label="Lợi nhuận trước thuế", statement="income"),
        cell(
            "aftertax", code="60", label="Lợi nhuận sau thuế thu nhập doanh nghiệp (60=50-51)",
            statement="income",
        ),
    ]
    reports = Reports(rows=rows)
    reports.answer_registered_cell = lambda _owner, _doc, sid: reports.public(sid)
    result = await executor(reports)(task(
        metrics=["aftertax_profit"], constraints={"scope": "separate"},
    ), {})
    assert result["verified_numeric"]["source_id"] == "aftertax"
    assert reports.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("start,source_id", [("2025-07-01", "quarter"), ("2025-01-01", "ytd")])
async def test_duration_lookup_checks_both_printed_bounds(monkeypatch, start, source_id):
    quarter = cell(
        "quarter", "2025-09-30", code="60", label="17. Lợi nhuận sau thuế TNDN",
        statement="income_statement", period_start="2025-07-01", period_kind="duration",
        period_status="VERIFIED", quote="349", source_kind="registered_source_cell",
    )
    ytd = {**quarter, "source_id": "ytd", "period_start": "2025-01-01", "quote": "883"}
    distractor = {**quarter, "source_id": "other", "period_status": "UNRESOLVED"}
    canonical = {row["source_id"]: row for row in (quarter, ytd, distractor)}
    reports = Reports(rows=[cell("period-anchor", "2025-09-30", code="99")])

    def publish(_owner, _doc, sid, *, include_source_catalog):
        assert include_source_catalog
        return reports.public(sid, canonical[sid]["quote"])

    reports.answer_registered_cell = publish
    monkeypatch.setattr(
        financial_query_tasks, "registered_source_rows", lambda *_: list(canonical.values()),
    )

    result = await executor(reports)(task(
        metrics=["lợi nhuận sau thuế"],
        time_scope={"kind": "date_range", "start": start, "end": "2025-09-30"},
        constraints={"scope": "separate", "table": "income_statement"},
    ), {})

    assert result["status"] == "complete"
    assert result["verified_numeric"]["source_id"] == source_id
    assert result["verified_numeric"]["period_start"] == start
    assert reports.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change,complete", [
    ({}, True),
    ({"column_labels": ["Kỳ trước"]}, False),
    ({"col": 7}, False),
    ({"scope": "consolidated"}, False),
    ({"unit": "usd"}, False),
])
async def test_printed_column_is_recovered_only_from_same_registered_address(
    monkeypatch, change, complete,
):
    indexed = cell("profit", label="Lợi nhuận sau thuế", statement="income")
    canonical = {**indexed, "column_labels": ["Kỳ này"], **change}
    reports = Reports(rows=[indexed])
    reports.outputs = [reports.public("profit")]
    reports.answer_registered_cell = lambda _owner, _doc, sid: reports.public(sid)
    monkeypatch.setattr(financial_query_tasks, "registered_source_rows", lambda *_: [canonical])
    result = await executor(reports)(task(
        metrics=["aftertax_profit"], constraints={"scope": "separate", "column": "Kỳ này"},
    ), {})
    assert (result["status"] == "complete") is complete
    assert ("verified_numeric" in result) is complete
    assert len(reports.calls) == (0 if complete else 1)


def source_row(**changes):
    return cell("registry-cell", **{
        "period_start": "2025-01-01", "source_kind": "registered_source_cell",
        "column_labels": ["Tổng cộng"], **changes,
    })


@pytest.mark.parametrize(("column", "headers", "day", "period_status", "matches"), [
    ("2026-06-30", ["4. TIỀN VÀ TƯƠNG ĐƯƠNG TIỀN", "30/06/2026", "VND"], "2026-06-30", "VERIFIED", True),
    ("30/6/2026", ["2026-06-30", "VND"], "2026-06-30", "VERIFIED", True),
    ("2026-06-30", ["31/12/2025", "VND"], "2026-06-30", "VERIFIED", False),
    ("2026-06-30", ["30/06/2026", "VND"], "2025-12-31", "VERIFIED", False),
    ("2026-06-30", ["30/06/2026", "VND"], "2026-06-30", "UNRESOLVED", False),
    ("2026-06-30", ["Số cuối kỳ", "VND"], "2026-06-30", "VERIFIED", False),
    ("2026-06-30 USD", ["30/06/2026", "VND"], "2026-06-30", "VERIFIED", False),
])
def test_date_column_format_equivalence_requires_the_same_printed_verified_date(
    column, headers, day, period_status, matches,
):
    row = {"column_labels": headers, "day": day, "period_status": period_status}
    assert financial_publication_validator._column_matches(column, row) is matches


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"code": "70", "label": "Cash at end of period"},
    {"code": "50", "label": "Different metric", "quote": "1.200"},
    {"scope": "consolidated"},
    {"statement": "income_statement", "heading": "Income statement"},
    {"day": "2024-06-30", "period_start": "2024-01-01"},
    {"column_labels": ["Đến 1 tháng"]},
    {"unit": "usd"},
])
async def test_wrong_registry_row_scope_period_column_or_unit_cannot_publish(monkeypatch, changes):
    reports = Reports()
    offered = source_row(**changes)
    reports.outputs = [reports.public(
        "registry-cell", offered["quote"], answer="FALSE_NUMERIC_CLAIM 1200",
        candidate_sources=[{"source_id": "original-page", "page": 12, "quote": "Original PDF"}],
        candidate_pdf_available=True,
        citations=[{
            "source_id": "registry-cell", "quote": offered["quote"], "page": 5,
            "table_id": offered["table_id"], "row": offered["row"], "col": offered["col"],
        }],
    )]
    monkeypatch.setattr(financial_query_tasks, "registered_source_rows", lambda *_: [offered])
    requested = task(constraints={
        "scope": "separate", "table": "cash_flow", "row_code": "50",
        "column": "Tổng cộng", "unit": "đồng",
    })
    result = await executor(reports)(requested, {})
    assert result["status"] == "review_required" and "verified_numeric" not in result
    assert "FALSE_NUMERIC_CLAIM" not in str(result)
    public = result["financial"]
    assert public["citations"] == [] and public["candidate_pdf_available"] is True
    assert {item["source_id"] for item in public["candidate_sources"]} == {
        "original-page", "registry-cell",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("quote,unit,expected", [
    ("(300)", "vnd", "-300"),
    ("1.200", "vnd", "1.200"),
    ("1.200", "million_vnd", "1.200.000.000"),
])
async def test_valid_registry_cell_publishes_source_number_with_sign_and_scale(
    monkeypatch, quote, unit, expected,
):
    reports = Reports()
    offered = source_row(quote=quote, unit=unit)
    reports.outputs = [reports.public("registry-cell", quote, answer="Wrong model amount 99999")]
    monkeypatch.setattr(financial_query_tasks, "registered_source_rows", lambda *_: [offered])
    requested = task(constraints={
        "scope": "separate", "table": "cash_flow", "row_code": "50",
        "column": "Tổng cộng", "unit": "đồng",
    })
    result = await executor(reports)(requested, {})
    assert result["status"] == "complete" and "99999" not in str(result)
    assert f"là {expected} đồng." in result["answer"]
    assert "mã dòng 50, cột Tổng cộng, trang PDF 5." in result["answer"]
    assert result["verified_numeric"]["value"] == ("-300" if quote == "(300)" else "1200")


@pytest.mark.asyncio
@pytest.mark.parametrize("citation_change", [
    {"quote": "300"},
    {"row": 99},
    {"col": 8},
    {"page": 99},
    {"table_id": "another-table"},
])
async def test_equal_amount_or_wrong_citation_address_is_not_source_proof(
    monkeypatch, citation_change,
):
    reports = Reports()
    offered = source_row(quote="(300)")
    citation = {k: offered[k] for k in ("source_id", "quote", "page", "table_id", "row", "col")}
    citation.update(citation_change)
    reports.outputs = [reports.public("registry-cell", "(300)", citations=[citation])]
    monkeypatch.setattr(financial_query_tasks, "registered_source_rows", lambda *_: [offered])
    result = await executor(reports)(task(), {})
    assert result["status"] == "review_required" and "verified_numeric" not in result


@pytest.mark.parametrize("full,part", [
    ("Tiền mặt, vàng bạc, đá quý", "Tiền mặt"),
    ("Tiền và các khoản tương đương tiền", "Tiền"),
    ("Cash, gold and gemstones", "Cash"),
])
def test_compound_row_is_not_evidence_for_its_smaller_component(full, part):
    row = cell(label=full)
    assert row_matches(task(metrics=[full]), row)
    assert not row_matches(task(metrics=[part]), row)


def test_code_only_lookup_is_supported_but_explicit_metric_cannot_be_dropped():
    assert row_matches(task(metrics=[]), cell())
    assert not row_matches(task(metrics=["Wrong metric"]), cell())


@pytest.mark.parametrize("metric", ["50", "mã 50", "mã số 50", "code 50", "row code 50"])
def test_explicit_code_only_metric_uses_verified_code_and_table_without_inventing_label(metric):
    assert row_matches(task(metrics=[metric]), cell())


@pytest.mark.parametrize("metric,constraints", [
    ("999", {"row_code": "999", "table": "cash_flow"}),
    ("51", {"row_code": "50", "table": "cash_flow"}),
    ("50", {"row_code": None, "table": "cash_flow"}),
    ("50", {"row_code": "50", "table": "income_statement"}),
    ("50", {"row_code": "50"}),
    ("Wrong metric", {"row_code": "50", "table": "cash_flow"}),
])
def test_code_shortcut_cannot_drop_unknown_different_or_missing_code_table_or_full_metric(
    metric, constraints,
):
    assert not row_matches(task(metrics=[metric], constraints=constraints), cell())


@pytest.mark.asyncio
async def test_typed_code_only_metric_publishes_the_source_cell_but_not_an_unproved_period():
    reports = Reports()
    result = await executor(reports)(task(metrics=["50"]), {})
    assert result["status"] == "complete" and result["verified_numeric"]["source_id"] == "cell-a"
    result = await executor(reports)(task(metrics=["50"], time_scope={
        "kind": "date_range", "start": "2025-01-01", "end": "2025-09-30",
    }), {})
    assert result["status"] == "review_required" and "verified_numeric" not in result


def relative_note():
    cover = {
        "value": {"kind": "duration", "start": "2025-01-01", "end": "2025-06-30"},
        "witnesses": [{
            "kind": "CANONICAL_REPORT_COVER", "page": 1, "source_unit_id": "cover",
            "exact_quote": "Six months ending 30 June 2025",
        }],
    }
    row = source_row(
        day=None, period_start=None, period_status="UNRESOLVED",
        period_reason="MISSING_SOURCE_PERIOD", column_labels=["Kỳ này", "VND"],
        label="Lợi nhuận trước thuế", code=None, heading="Income tax note",
    )
    return {"report_period": cover, "rows": [row]}, {"report_period": deepcopy(cover)}


def test_current_note_equivalence_uses_source_period_and_explicit_metric_without_amount_match():
    snapshot, entry = relative_note()
    row = source_rows_with_report_context(snapshot, entry)[0]
    requested = task(metrics=["pretax_profit"], constraints={"scope": "separate"})
    assert row_matches(requested, row)
    primary_only = requested.model_copy(deep=True)
    primary_only.constraints.table = "income_statement"
    assert not row_matches(primary_only, row)
    different_metric = requested.model_copy(deep=True)
    different_metric.metrics = ["aftertax_profit"]
    assert not row_matches(different_metric, row)


@pytest.mark.parametrize("change", ["prior_column", "conflicting_period", "missing_cover"])
def test_relative_column_needs_verified_nonconflicting_current_source_context(change):
    snapshot, entry = relative_note()
    if change == "prior_column":
        snapshot["rows"][0]["column_labels"] = ["Kỳ trước", "VND"]
    elif change == "conflicting_period":
        snapshot["rows"][0]["period_status"] = "CONTRADICTED"
    else:
        snapshot["report_period"]["witnesses"] = []
    row = source_rows_with_report_context(snapshot, entry)[0]
    assert not row_matches(
        task(metrics=["pretax_profit"], constraints={"scope": "separate"}), row,
    )


def balance_period_rows():
    snapshot, entry = relative_note()
    common = {
        "period_start": None, "label": "Nợ phải trả", "code": "300", "duration_months": None,
        "source_kind": "registered_source_cell", "table_id": "table-balance",
        "statement": "statement_of_financial_position", "heading": "Bảng cân đối kế toán riêng",
        "period_status": "UNRESOLVED", "period_reason": "MISSING_SOURCE_PERIOD",
    }
    opening = cell("opening", None, **common, col=5, column_labels=["Số đầu kỳ", "VND"])
    closing = cell("closing", None, **common, col=4, column_labels=["Số cuối kỳ", "VND"])
    snapshot["rows"] = [closing, opening]
    entry["rows"] = [{**closing, "day": "2025-06-30"}]
    return snapshot, entry


@pytest.mark.parametrize("change,verified", [
    (None, True),
    ("wrong_cover", False),
    ("unanchored", False),
    ("wrong_column", False),
    ("conflicting_date", False),
    ("different_table", False),
    ("duplicate_opening", False),
])
def test_balance_roles_need_same_table_header_pair_and_pinned_cover(change, verified):
    snapshot, entry = balance_period_rows()
    closing, opening = snapshot["rows"]
    if change == "wrong_cover":
        entry["report_period"]["value"]["start"] = "2025-03-01"
    elif change == "unanchored":
        entry["rows"][0]["day"] = "2025-03-31"
    elif change == "wrong_column":
        closing["column_labels"] = ["USD"]
    elif change == "conflicting_date":
        opening["period_status"] = "CONTRADICTED"
    elif change == "different_table":
        closing["table_id"] = "other-table"
    elif change == "duplicate_opening":
        snapshot["rows"].append({**opening, "col": 6, "source_id": "other-opening"})

    sources = source_rows_with_report_context(snapshot, entry)
    requested = task(
        metrics=["Nợ phải trả"], time_scope={"kind": "date", "date": "2025-01-01"},
        constraints={
            "table": "statement_of_financial_position", "scope": "separate",
            "row_code": "300", "column": "Số dư đầu kỳ",
        },
    )
    assert [row["source_id"] for row in preferred_candidates(requested, sources)] == (
        ["opening"] if verified else []
    )
    assert opening["day"] is None


@pytest.mark.parametrize("has_span", [True, False])
def test_dated_balance_columns_need_registered_page_span_without_cover(has_span):
    snapshot, entry = balance_period_rows()
    snapshot.pop("report_period")
    entry.pop("report_period")
    for row, day in zip(snapshot["rows"], ["2025-06-30", "2025-01-01"], strict=True):
        row.update(
            day=day, period_kind="instant", period_status="VERIFIED",
            period_reason="EXPLICIT_SOURCE_INSTANT", column_labels=[day, "VND"],
        )
        if has_span:
            row["statement_period"] = {
                "source_id": "heading", "start": "2025-01-01", "end": "2025-06-30",
            }

    sources = source_rows_with_report_context(snapshot, entry)
    requested = task(
        metrics=["Nợ phải trả"], time_scope={"kind": "date", "date": "2025-01-01"},
        constraints={
            "table": "statement_of_financial_position", "scope": "separate",
            "row_code": "300", "column": "Số đầu kỳ",
        },
    )
    assert [row["source_id"] for row in preferred_candidates(requested, sources)] == (
        ["opening"] if has_span else []
    )
    requested.constraints.column = "Số cuối kỳ"
    assert not preferred_candidates(requested, sources)
    requested.constraints.column = "USD"
    assert not preferred_candidates(requested, sources)


@pytest.mark.parametrize("same_page", [True, False])
def test_statement_period_witness_requires_own_pinned_page_heading(same_page):
    title = "**Báo cáo tài chính giữa niên độ**"
    text = f"{title}\ncho kỳ kế toán từ ngày 01/01/2025 đến ngày 30/06/2025\n"
    index = {"registry": {"heading": {"page": 9 if same_page else 8, "text": text}}}
    item = {"headings": [{"proof": {"source_unit_id": "heading", "exact_quote": title}}]}
    assert _statement_period_witness(index, item, {"page": 9}) == (
        {"source_id": "heading", "start": "2025-01-01", "end": "2025-06-30"} if same_page else {}
    )


@pytest.mark.parametrize("metric,expected", [
    ("Số tiền gửi tại Ngân hàng Nhà nước", True),
    ("Tiền gửi tại Ngân hàng Nhà nước", True),
    ("Số tiền gửi và vay tại Ngân hàng Nhà nước", False),
    ("Số tiền gửi tại Ngân hàng Nhà nước bằng USD", False),
    ("Số tiền gửi khách hàng", False),
])
def test_scalar_metric_prefix_does_not_relax_the_remaining_source_label(metric, expected):
    row = cell(label="Tiền gửi tại Ngân hàng Nhà nước")
    assert row_matches(task(metrics=[metric]), row) is expected


@pytest.mark.parametrize("printed_names", [False, True])
@pytest.mark.parametrize("metric,label,expected", [
    ("Giá vốn", "Giá vốn hàng bán", True),
    ("Giá vốn", "Chi phí bán hàng", False),
    ("Doanh thu thuần về bán hàng và cung cấp dịch vụ",
     "Doanh thu thuần bán hàng và cung cấp dịch vụ", True),
    ("Doanh thu thuần về bán hàng và cung cấp dịch vụ",
     "Doanh thu bán hàng và cung cấp dịch vụ", False),
    ("Đầu tư giữ đến đáo hạn", "Đầu tư nắm giữ đến ngày đáo hạn", True),
    ("Đầu tư nắm giữ đến đáo hạn", "Đầu tư tài chính ngắn hạn", False),
    ("Đầu tư giữ đến đáo hạn ngắn hạn", "Đầu tư nắm giữ đến ngày đáo hạn dài hạn", False),
    ("Chênh lệch do đánh giá tài sản theo giá trị hợp lý",
     "Chênh lệch đánh giá tài sản theo giá trị hợp lý", True),
    ("Chênh lệch do đánh giá tài sản theo giá trị hợp lý",
     "Chênh lệch đánh giá công cụ phái sinh theo giá trị hợp lý", False),
    ("Chênh lệch do đánh giá tài sản theo giá trị hợp lý",
     "Chênh lệch đánh giá tài sản theo giá trị hợp lý chưa thực hiện", False),
])
def test_natural_metric_wording_preserves_the_account_label(metric, label, expected, printed_names):
    row = cell(label=label, duration_months=None)
    requested = task(metrics=[metric], time_scope={"kind": "date", "date": "2025-06-30"})
    assert row_matches(requested, row, printed_names=printed_names) is expected
    requested.constraints.row_code = "123"
    assert not row_matches(requested, row, printed_names=printed_names)


@pytest.mark.parametrize("metric,label,table,statement,code,expected", [
    ("cash_flow.net_cash_flow", "Lưu chuyển tiền thuần trong kỳ",
     "cash_flow", "cash_flow", "50", True),
    ("cash_flow.net_cash_flow", "Lưu chuyển tiền thuần từ hoạt động kinh doanh",
     "cash_flow", "cash_flow", "50", False),
    ("cash_flow.net_cash_flow", "Lưu chuyển tiền thuần trong kỳ",
     "income_statement", "income_statement", "50", False),
    ("cash_flow.net_cash_flow", "Lưu chuyển tiền thuần trong kỳ",
     "cash_flow", "cash_flow", "40", False),
    ("Tiền gửi khách hàng", "Tiền gửi của khách hàng",
     "statement_of_financial_position", "statement_of_financial_position", "50", True),
    ("Tiền gửi khách hàng", "Tiền gửi của các tổ chức tín dụng khác",
     "statement_of_financial_position", "statement_of_financial_position", "50", False),
    ("Tiền gửi khách hàng bằng ngoại tệ", "Tiền gửi của khách hàng",
     "statement_of_financial_position", "statement_of_financial_position", "50", False),
    ("Dòng tiền và các khoản tương đương tiền", "Tiền và các khoản tương đương tiền",
     "statement_of_financial_position", "statement_of_financial_position", "50", True),
    ("Dòng tiền và các khoản tương đương tiền", "Tiền và các khoản tương đương tiền",
     "statement_of_financial_position", "statement_of_financial_position", "40", False),
])
def test_lookup_spelling_variants_preserve_printed_labels_table_and_code(
    metric, label, table, statement, code, expected,
):
    row = cell(label=label, statement=statement, code=code)
    requested = task(metrics=[metric], constraints={"table": table, "row_code": "50"})
    assert row_matches(requested, row) is expected


@pytest.mark.parametrize("metric", ["financial_income", "financial_revenue", "Doanh thu tài chính"])
def test_financial_revenue_names_require_the_printed_income_line(metric):
    requested = task(metrics=[metric], constraints={})
    label = "Doanh thu hoạt động tài chính"
    income = cell(
        label=label, statement="income_statement", heading="Báo cáo kết quả hoạt động kinh doanh",
    )
    assert row_matches(requested, income)
    cash = cell(label="Tiền thu lãi cho vay, cổ tức và lợi nhuận được chia", metric=metric)
    assert not row_matches(requested, cash)
    assert not row_matches(requested, {**cash, "label": label})
    assert not row_matches(requested, {**income, "label": "Doanh thu thuần", "metric": metric})


def comparison(**changes):
    return task(operation="compare", time_scope={
        "kind": "comparison", "intervals": [
            {"start": "2025-01-01", "end": "2025-06-30"},
            {"start": "2024-01-01", "end": "2024-06-30"},
        ],
    }, **changes)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,derived", [
    ("side_by_side", None), ("difference", "900 vnd"),
    ("ratio", "4 ratio"), ("percent_change", "300 percent"),
])
async def test_comparison_proves_every_period_via_planned_targets_and_renders_source_values(
    mode, derived,
):
    reports = Reports(rows=[cell(), cell("prior", "2024-06-30", quote="300")])
    reports.outputs = [reports.public(), reports.public("prior", "300")]
    planned = reports.ask_planned
    requested = []

    def planned_only(owner, document, target, operands=()):
        requested.append(target)
        return planned(owner, document, target, operands)

    reports.ask_planned = planned_only
    result = await executor(reports)(comparison(parameters={"comparison": mode}), {})
    assert result["status"] == "complete"
    assert "999999" not in str(result)
    assert [proof["source_id"] for proof in result["verified_numerics"]] == ["cell-a", "prior"]
    assert [target.operation for target in requested] == ["lookup", "lookup"]
    assert [target.time_scope.start.year for target in requested] == [2025, 2024]
    assert len(result["source_turns"]) == 2
    if derived:
        assert ": 1200 vnd." in result["answer"] and ": 300 vnd." in result["answer"]
        assert derived in result["answer"]
    else:
        assert "từ 01/01/2025 đến 30/06/2025 là 1.200 đồng." in result["answer"]
        assert "từ 01/01/2024 đến 30/06/2024 là 300 đồng." in result["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("change", "expected_status"), [
    ({"day": "2023-06-30"}, "partial"), ({"label": "Wrong metric"}, "partial"),
    ({"scope": "consolidated"}, "source_limited"), ({"unit": "usd"}, "partial"),
    ({"statement": "income_statement", "heading": "Income statement"}, "partial"),
])
async def test_comparison_never_promotes_one_proved_period_as_the_whole_answer(
    change, expected_status,
):
    reports = Reports(rows=[cell(), cell("prior", **{
        "day": "2024-06-30", "quote": "300", **change,
    })])
    reports.outputs = [
        reports.public(), reports.public("prior", "300", answer="FALSE_NUMERIC 999999"),
    ]
    result = await executor(reports)(comparison(), {})
    assert result["status"] == expected_status
    assert "FALSE_NUMERIC" not in str(result)
    if expected_status == "partial":
        assert "Chưa xác minh được đầy đủ các ô nguồn" in result["answer"]
        assert [item["source_id"] for item in result["verified_numerics"]] == ["cell-a"]
        assert [item["source_id"] for item in result["financial"]["citations"]] == ["cell-a"]
    else:
        assert "verified_numerics" not in result
    assert len(reports.calls) <= 2


@pytest.mark.asyncio
async def test_comparison_with_multiple_metrics_requires_each_full_metric():
    other = cell("other", label="Cash balance", code="70", quote="400")
    reports = Reports(rows=[cell(), other])
    reports.outputs = [reports.public(), reports.public("other", "400")]
    result = await executor(reports)(task(
        operation="compare", metrics=["Cash movement", "Cash balance"],
        constraints={"scope": "separate", "table": "cash_flow", "unit": "đồng"},
        parameters={"comparison": "side_by_side"},
    ), {})
    assert result["status"] == "complete"
    assert [proof["source_id"] for proof in result["verified_numerics"]] == ["cell-a", "other"]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", [
    "quote", "history", "latest", "explain", "general", "evolution", "impact",
])
async def test_other_reachable_operations_can_publish_a_fully_proved_source_cell(operation):
    reports = Reports()
    result = await executor(reports)(task(operation=operation), {})
    assert result["status"] == "complete" and result["verified_numeric"]["source_id"] == "cell-a"
    assert "999999" not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", [
    "lookup", "compare", "quote", "history", "latest", "narrative", "explain", "general",
    "evolution", "impact", "return", "aggregate", "indicator",
])
async def test_numeric_claims_in_every_worker_operation_require_full_source_proof(operation):
    reports = Reports(rows=[cell(label="Wrong metric")])
    reports.outputs = [reports.public(answer="FALSE_NUMERIC 999999 đồng")]
    result = await executor(reports)(task(operation=operation), {})
    assert result["status"] == "review_required"
    assert "FALSE_NUMERIC" not in str(result) and not result.get("financial", {}).get("citations")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [
    "review_required", "insufficient_evidence", "temporarily_unavailable", "clarify",
])
async def test_worker_status_is_not_permission_to_expose_unproved_amounts(status):
    reports = Reports()
    reports.outputs = [reports.public(status=status, answer="FALSE_NUMERIC 999999 đồng")]
    result = await executor(reports)(task(), {})
    assert result["status"] == "review_required" and "FALSE_NUMERIC" not in str(result)
    assert result["financial"]["citations"] == []


@pytest.mark.asyncio
async def test_dependency_free_calculation_never_asks_a_worker_or_publishes_a_raw_cell_as_math():
    reports = Reports()
    result = await executor(reports)(task(
        operation="calculate", parameters={"formula": "subtract"},
    ), {})
    assert result["status"] == "review_required" and not reports.calls
    assert "verified_numeric" not in result and "999999" not in str(result)


@pytest.mark.parametrize("answer", [
    "The policy adopted in 2025 uses FIFO.",
    "According to IAS 2, inventory is measured at cost.",
    "Thuyết minh 3.2 áp dụng từ ngày 01/01/2025.",
    "The review date is 2025-06-30.",
    "The policy year is 2025.",
])
@pytest.mark.asyncio
async def test_policy_dates_years_and_section_numbers_remain_narrative_prose(answer):
    reports = Reports()
    reports.outputs = [reports.public(answer=answer, citations=[{
        "source_id": "policy-note", "quote": answer, "claim_text": answer,
    }])]
    result = await executor(reports)(task(
        operation="narrative", time_scope={"kind": "unspecified"},
    ), {})
    assert result["status"] == "complete" and result["answer"] == answer
    assert "verified_numeric" not in result


@pytest.mark.asyncio
async def test_exact_numeric_narrative_claim_retains_non_numeric_policy_prose():
    reports = Reports()
    reports.outputs = [reports.public(answer="The policy uses FIFO. Cash movement is 999999 đồng.")]
    result = await executor(reports)(task(operation="narrative"), {})
    assert result["status"] == "complete" and result["verified_numeric"]["source_id"] == "cell-a"
    assert "The policy uses FIFO." in result["answer"] and ": 1200 vnd." in result["answer"]
    assert "999999" not in str(result)


def test_numeric_claim_classification_uses_claim_and_citation_structure_without_parsing_amounts():
    assert has_numeric_claim({"claims": [{"kind": "numeric", "value": "untrusted"}]})
    assert has_numeric_claim({"answer": "The balance is 1200.", "citations": [{"quote": "1.200"}]})
    assert has_numeric_claim({"answer": "The ratio is 12%."})
    assert not has_numeric_claim({
        "answer": "The cost method is FIFO.", "citations": [{"quote": "1.200"}],
    })
    assert not has_numeric_claim({
        "answer": "IAS 2 applies in 2025.", "citations": [{"quote": "2"}],
    })


def test_comparison_or_unresolved_period_is_never_a_single_cell_proof():
    assert not row_matches(comparison(), cell())
    assert not row_matches(task(time_scope={"kind": "unspecified"}), cell())


@pytest.mark.asyncio
@pytest.mark.parametrize("changes,complete", [
    ({}, True),
    ({"constraints": {"scope": "separate", "column": "Total"}}, True),
    ({"constraints": {"scope": "separate", "column": "Prior"}}, False),
    ({"constraints": {"scope": "separate", "exclude": ["Cash movement"]}}, False),
    ({"constraints": {"scope": "separate", "unit": "usd"}}, False),
    ({"constraints": {"scope": "separate", "document_id": "another-report"}}, False),
    ({"metrics": ["Wrong metric"]}, False),
    ({"metrics": ["Cash movement", "Unproved third metric"]}, False),
    ({"time_scope": {"kind": "date", "date": "2023-06-30"}}, False),
])
async def test_calculation_proofs_also_enforce_final_metric_period_column_and_exclusions(
    changes, complete,
):
    reports = Reports(rows=[
        cell(column_labels=["Total"]),
        cell("prior", "2024-06-30", quote="300", column_labels=["Total"]),
    ])
    reports.outputs = [reports.public(), reports.public("prior", "300")]
    run = executor(reports)
    current = task(task_id="current")
    prior = task(task_id="prior", time_scope={
        "kind": "date_range", "start": "2024-01-01", "end": "2024-06-30",
    })
    dependencies = {"current": await run(current, {}), "prior": await run(prior, {})}
    value = {
        "task_id": "difference", "operation": "calculate",
        "time_scope": {"kind": "unspecified"},
        "parameters": {"formula": "subtract", "operands": ["current", "prior"]},
        "depends_on": ["current", "prior"], **changes,
    }
    result = await run(task(**value), dependencies)
    assert (result["status"] == "complete") is complete
    assert ("calculation" in result) is complete
    if complete:
        assert result["calculation"]["value"] == "900"
    else:
        assert "financial_calculation_source_constraint_mismatch" in result["warnings"]
    assert len(reports.calls) == 2


@pytest.mark.asyncio
async def test_rejected_numeric_claim_structures_are_not_left_in_public_output():
    reports = Reports()
    reports.outputs = [reports.public(
        answer="Policy source.", claims=[{"kind": "numeric", "value": "FALSE_NUMERIC 999999"}],
    )]
    result = await executor(reports)(task(
        operation="narrative", time_scope={"kind": "unspecified"},
    ), {})
    assert result["status"] == "review_required" and "FALSE_NUMERIC" not in str(result)


@pytest.mark.parametrize("answer", [
    "Revenue was 12345.", "The cash movement is 12345.",
    "Lợi nhuận trước thuế là 12345.", "Tổng tài sản: 12345.",
    "The ratio is 2.", "The income is 2025.",
    "The balance is USD 12345.", "The value is $12345.",
])
@pytest.mark.asyncio
async def test_unitless_financial_quantity_with_prose_citation_still_requires_source_proof(answer):
    reports = Reports()
    reports.outputs = [reports.public(answer=answer, citations=[{
        "source_id": "policy-note", "quote": "The accounting policy source passage.",
        "claim_text": answer,
    }])]
    result = await executor(reports)(task(
        operation="narrative", time_scope={"kind": "unspecified"},
    ), {})
    assert result["status"] == "review_required" and answer not in result["answer"]
    assert result["financial"]["citations"] == []


@pytest.mark.parametrize("answer", [
    "The revenue policy year is 2025.",
    "The cash flow note is 3.",
    "The asset valuation method is 2.",
    "The profit review date is 2025-06-30.",
    "The revenue standard is IFRS 15.",
    "Năm của chính sách doanh thu là 2025.",
    "The year of the revenue policy is 2025.",
    "Mục của doanh thu là 3.",
])
def test_measurement_classifier_does_not_reclassify_policy_metadata_as_amounts(answer):
    assert not has_numeric_claim({"answer": answer, "citations": [{
        "source_id": "policy", "quote": answer, "claim_text": answer,
    }]})
