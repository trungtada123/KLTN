import hashlib
import json
from types import SimpleNamespace

import pytest
from app.contexts.query.application.query_plan import QueryTask
from app.integrations.financial_reported_comparison import answer_reported_comparison_bases


def _grounding(start, end, top=0.1, bottom=0.2):
    return {
        "page": 2,
        "range": {"start": start, "end": end},
        "box": {"xmin": 0.1, "ymin": top, "xmax": 0.7, "ymax": bottom},
    }


def _table(identity, start, quarter, accumulated, unit="Triệu đồng"):
    cells = [
        (0, 0, 2, 1, "Chỉ tiêu"),
        (0, 1, 1, 4, "Quý II"),
        (0, 5, 1, 4, f"ĐVT: {unit}<br>Lũy kế"),
    ]
    headers = ["Năm 2025", "Năm 2024", "Biến động (+/-)", "Biến động %"]
    cells.extend((1, col, 1, 1, text) for col, text in enumerate(headers * 2, 1))
    cells.extend(
        (2, col, 1, 1, text)
        for col, text in enumerate(
            ["Lợi nhuận sau thuế", *quarter, *accumulated],
        )
    )
    table = {
        "table_id": identity,
        "page": 2,
        "grounding": _grounding(start, start + 300),
        "cells": [
            {
                "id": f"{identity}-cell-{index}",
                "row": row,
                "col": col,
                "rowspan": rowspan,
                "colspan": colspan,
                "markdown": text,
                "grounding": _grounding(start + 1 + index * 10, start + 2 + index * 10),
            }
            for index, (row, col, rowspan, colspan, text) in enumerate(cells)
        ],
    }
    return table


def _source(identity, source_type, text, grounding, *, block=None, table=None):
    return {
        "source_unit_id": identity,
        "source_document_id": "example-registration",
        "source_type": source_type,
        "text": text,
        "page": 2,
        "grounding": grounding,
        "block_id": block or identity,
        "table": table,
        "cell_id": identity if source_type == "table_cell" else None,
    }


@pytest.fixture
def release(tmp_path):
    """An independent financial report shape with signed quarterly and YTD figures."""
    original = _table(
        "original", 300, ["200", "250", "(50)", "-20,0%"], ["330", "300", "30", "10%"]
    )
    adjusted = _table("adjusted", 850, ["200", "160", "40", "+25,0%"], ["330", "275", "55", "20%"])
    tables = [original, adjusted]
    registry = [
        _source("heading", "text", "BÁO CÁO TÀI CHÍNH HỢP NHẤT", _grounding(0, 100)),
        _source(
            "caption",
            "text",
            "Giải trình kết quả quý II năm 2025 so với cùng kỳ năm trước",
            _grounding(110, 200),
        ),
        _source(
            "cause",
            "text",
            "Công ty thay đổi phương pháp hợp nhất với công ty liên kết, "
            "dẫn đến chênh lệch kết quả.",
            _grounding(610, 700),
        ),
        _source(
            "adjustment-note",
            "text",
            "Công ty trình bày lại số liệu cùng kỳ năm 2024 "
            "theo cùng phương pháp hợp nhất như năm 2025.",
            _grounding(710, 840),
        ),
    ]
    for table in tables:
        identity = table["table_id"]
        registry.append(_source(identity, "table", "", table["grounding"]))
        for cell in table["cells"]:
            address = {key: cell[key] for key in ("row", "col", "rowspan", "colspan")}
            registry.append(
                _source(
                    cell["id"],
                    "table_cell",
                    cell["markdown"],
                    cell["grounding"],
                    block=identity,
                    table={"table_id": identity, **address},
                )
            )

    document = {
        "document_id": "example-report",
        "period": "Quý II/2025 · Hợp nhất",
        "catalog_scope": "consolidated",
        "sha256": "example-pdf-digest",
    }
    saved = []

    def open_report(*, start="2025-04-01", end="2025-06-30", metric="Lãi sau thuế", **constraints):
        entry = {
            "source_document_id": "example-registration",
            "pdf_sha256": document["sha256"],
            "tables_path": "tables.json",
            "registry_path": "registry.jsonl",
            "input_pins": {},
        }
        for path, contents in (
            ("tables.json", json.dumps({"tables": tables})),
            ("registry.jsonl", "\n".join(json.dumps(source) for source in registry)),
        ):
            raw = contents.encode()
            (tmp_path / path).write_bytes(raw)
            entry["input_pins"][path] = hashlib.sha256(raw).hexdigest()

        def save(turn_id, turn):
            saved.append(turn)
            return turn.public

        reports = SimpleNamespace(
            _exact=SimpleNamespace(
                registered_pdf=lambda doc: {"sha256": doc["sha256"]}, pdf=lambda _: b"test content"
            ),
            _evidence_catalog=lambda _: (tmp_path, entry, []),
            _save=save,
        )
        task = QueryTask(
            task_id="compare",
            service="financial",
            operation="reported_comparison",
            interpreted_question="Sao cùng kỳ KPI này lại có hai tỷ lệ?",
            metrics=[metric],
            time_scope={"kind": "date_range", "start": start, "end": end},
            constraints=constraints,
        )
        return answer_reported_comparison_bases(reports, "owner", document, task)

    return open_report, saved, registry, tables


def test_reported_comparison_retains_reported_signs_causes_and_owner_scoped_previews(release):
    open_report, saved, _, _ = release
    public = open_report(unit="%")
    assert public is not None
    assert saved[0].owner == "owner"
    assert "giảm 50 triệu đồng (20,0%)" in public["answer"]
    assert "tăng 40 triệu đồng (25,0%)" in public["answer"]
    assert "Công ty thay đổi phương pháp hợp nhất" in public["answer"]
    assert public["comparison_proof"]["prior_start"] == "2024-04-01"
    assert public["comparison_proof"]["prior_end"] == "2024-06-30"
    assert [basis["prior"] for basis in public["comparison_proof"]["bases"]] == ["250", "160"]
    ids = {item["source_id"] for item in public["citations"]}
    assert len(ids) == 10
    assert ids == set(saved[0].sources)
    assert ids == set(public["publication_validation"]["source_ids"])
    assert saved[0].sources["original-cell-13"]["table_box"]
    assert saved[0].sources["cause"]["box"]


def test_reported_comparison_uses_ytd_headers_instead_of_quarter_headers(release):
    open_report, *_ = release
    result = open_report(start="2025-01-01")
    assert result is not None
    assert "lũy kế đến hết quý 2/2025" in result["answer"]
    assert [
        (basis["current"], basis["prior"]) for basis in result["comparison_proof"]["bases"]
    ] == [
        ("330", "300"),
        ("330", "275"),
    ]


@pytest.mark.parametrize(
    "request_fields",
    [
        {"start": "2025-02-01"},
        {"start": "2024-02-29", "end": "2024-03-31"},
        {"start": "2025-07-01", "end": "2025-09-30"},
        {"metric": "Doanh thu tài chính"},
        {"unit": "đồng"},
        {"scope": "separate"},
        {"document_id": "other-document"},
        {"section_ref": "1.2"},
    ],
)
def test_reported_comparison_rejects_an_unmatched_typed_request(release, request_fields):
    open_report, saved, *_ = release
    assert open_report(**request_fields) is None
    assert saved == []


@pytest.mark.parametrize(
    "invalid",
    [
        "cause",
        "wrong_adjustment_year",
        "negated_adjustment",
        "conditional_adjustment",
        "future_adjustment",
        "negated_cause",
        "conflicting_heading",
        "cell_identity",
        "wrong_delta",
        "wrong_percent",
        "ambiguous_registry",
        "wrong_unit",
        "zero_baseline",
        "different_current",
    ],
)
def test_reported_comparison_refuses_mismatched_evidence_even_if_artifact_is_pinned(
    release, invalid
):
    open_report, saved, registry, tables = release
    sources = {source["source_unit_id"]: source for source in registry}
    if invalid == "cause":
        sources["cause"]["text"] = "Tháng 6 đã qua."
    elif invalid == "wrong_adjustment_year":
        sources["adjustment-note"]["text"] = sources["adjustment-note"]["text"].replace(
            "2024", "2023"
        )
    elif invalid in {"negated_adjustment", "conditional_adjustment", "future_adjustment"}:
        note = sources["adjustment-note"]
        note["text"] = {
            "negated_adjustment": "Chúng tôi chưa điều chỉnh lại số liệu cùng kỳ năm 2024 "
            "theo cùng phương pháp hợp nhất như năm 2025.",
            "conditional_adjustment": "Nếu công ty trình bày lại số liệu cùng kỳ năm 2024 "
            "theo cùng phương pháp hợp nhất như năm 2025, số sẽ thay đổi.",
            "future_adjustment": "Công ty dự kiến sẽ trình bày lại số liệu cùng kỳ năm 2024 "
            "theo cùng phương pháp hợp nhất như năm 2025.",
        }[invalid]
    elif invalid == "negated_cause":
        cause = sources["cause"]
        cause["text"] = cause["text"].replace("thay đổi", "không thay đổi")
    elif invalid == "conflicting_heading":
        sources["heading"]["text"] += " VÀ BÁO CÁO TÀI CHÍNH RIÊNG"
    elif invalid == "cell_identity":
        sources["adjusted-cell-13"]["table"]["row"] += 1
    elif invalid == "ambiguous_registry":
        registry.append(sources["cause"].copy())
    else:
        col, value = {
            "wrong_delta": (14, "900"),
            "wrong_percent": (15, "91%"),
            "wrong_unit": (2, "ĐVT: Tỷ đồng<br>Lũy kế"),
            "zero_baseline": (13, "0"),
            "different_current": (12, "201"),
        }[invalid]
        cell = tables[1]["cells"][col]
        cell["markdown"] = sources[cell["id"]]["text"] = value
    assert open_report() is None
    assert saved == []
