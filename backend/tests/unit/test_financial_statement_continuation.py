"""Controls for the unit of a horizontally split statement continuation."""

from copy import deepcopy

import pytest
from app.integrations.financial_statement_continuation import continuation_unit_witness

DOC = "pinned-report"
TITLE = "BÁO CÁO LƯU CHUYỂN TIỀN TỆ RIÊNG\n*Theo phương pháp gián tiếp*\nQuý 3 năm 2025"
PAIR = {"left_table_id": "left", "right_table_id": "right", "page": 10}
UNIT = "Đơn vị tính: VNĐ"


def _box(xmin, ymin, xmax, ymax):
    return {"xmin": xmin, "ymin": ymin, "xmax": xmax, "ymax": ymax}


def _record(source_id, page, text, box):
    return {
        "source_unit_id": source_id, "source_document_id": DOC, "page": page,
        "text": text, "grounding": {"box": box},
    }


@pytest.fixture
def source():
    opening = _record("title-start", 9, TITLE, _box(0.3, 0.1, 0.7, 0.17))
    continuation = _record(
        "title-continued", 10,
        TITLE.replace("*", "_") + "\n(Tiếp theo)", _box(0.3, 0.1, 0.7, 0.17),
    )
    headers = [
        {"row": 0, "col": 1, "markdown": "Lũy kế từ đầu năm<br>Năm nay"},
        {"row": 0, "col": 2, "markdown": "m đến cuối kỳ này<br>Năm trước"},
    ]
    index = {
        "source_document_id": DOC,
        "registry": {"title-start": opening, "title-continued": continuation},
        "contexts": {
            "opening": {"titles": [opening], "scope": "separate"},
            "left": {"titles": [continuation], "scope": "separate"},
            "right": {},
        },
        "tables": {
            "opening": {
                "page": 9, "cells": headers,
                "grounding": {"box": _box(0.1, 0.195, 0.9, 0.8)},
            },
            "left": {"page": 10, "cells": []},
            "right": {"page": 10, "cells": [
                {"row": 0, "col": 0, "markdown": "Lũy kế từ đầu năm đến cuối quý này"},
                {"row": 1, "col": 1, "markdown": "Năm nay"},
                {"row": 1, "col": 2, "markdown": "Năm trước"},
            ]},
        },
    }
    witness = {
        "page": 9, "table_id": "opening", "title_source_id": "title-start",
        "quote": UNIT, "box": _box(0.75, 0.173, 0.89, 0.193),
    }
    return index, witness


def test_reviewed_unit_continues_the_same_statement(source):
    index, witness = source
    result = continuation_unit_witness(index, PAIR, [witness])
    assert result == {
        "unit": "vnd", "unit_source_id": "reviewed_unit_opening", "unit_page": 9,
        "unit_quote": UNIT, "unit_box": witness["box"],
    }


def test_uses_existing_canonical_opening_unit_when_present(source):
    index, witness = source
    canonical = _record("unit-start", 9, UNIT, witness["box"])
    index["registry"]["unit-start"] = canonical
    index["contexts"]["opening"]["units"] = [canonical]
    assert continuation_unit_witness(index, PAIR, [])["unit_source_id"] == "unit-start"


@pytest.mark.parametrize("title", [
    TITLE,
    TITLE.replace("2025", "2024") + " (Tiếp theo)",
    TITLE.replace("gián tiếp", "trực tiếp") + " (Tiếp theo)",
    TITLE.replace("TIỀN TỆ RIÊNG", "TIỀN TỆ HỢP NHẤT") + " (Tiếp theo)",
])
def test_requires_explicit_continuation_of_exact_title(source, title):
    index, witness = source
    index["registry"]["title-continued"]["text"] = title
    assert continuation_unit_witness(index, PAIR, [witness]) is None


@pytest.mark.parametrize("page", [8, 10])
def test_opening_must_be_on_immediately_preceding_page(source, page):
    index, witness = source
    index["tables"]["opening"]["page"] = page
    index["registry"]["title-start"]["page"] = page
    assert continuation_unit_witness(index, PAIR, [{**witness, "page": page}]) is None


def test_refuses_two_possible_openings(source):
    index, witness = source
    index["tables"]["other-opening"] = deepcopy(index["tables"]["opening"])
    index["contexts"]["other-opening"] = deepcopy(index["contexts"]["opening"])
    assert continuation_unit_witness(index, PAIR, [witness]) is None


def test_refuses_swapped_column_roles(source):
    index, witness = source
    index["tables"]["right"]["cells"][1]["markdown"] = "Năm trước"
    index["tables"]["right"]["cells"][2]["markdown"] = "Năm nay"
    assert continuation_unit_witness(index, PAIR, [witness]) is None


@pytest.mark.parametrize("unit", ["Đơn vị tính: Triệu VND", "Đơn vị tính: Nghìn USD"])
def test_refuses_conflicting_local_unit(source, unit):
    index, witness = source
    canonical = _record("unit-local", 10, unit, _box(0.7, 0.18, 0.9, 0.2))
    index["registry"]["unit-local"] = canonical
    index["contexts"]["right"]["units"] = [canonical]
    assert continuation_unit_witness(index, PAIR, [witness]) is None


@pytest.mark.parametrize("patch", [
    {"table_id": "left"},
    {"title_source_id": "title-continued"},
    {"box": _box(0.75, 0.5, 0.89, 0.55)},
    {"box": _box(0.91, 0.173, 0.95, 0.193)},
    {"quote": "Đơn vị tiền tệ sử dụng trong kế toán là đồng Việt Nam (VNĐ)"},
])
def test_refuses_invalid_reviewed_annotation(source, patch):
    index, witness = source
    assert continuation_unit_witness(index, PAIR, [{**witness, **patch}]) is None
