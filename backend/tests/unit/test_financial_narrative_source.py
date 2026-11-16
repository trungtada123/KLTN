import hashlib
import json
from base64 import b64encode
from types import SimpleNamespace

import pytest
from app.contexts.query.application.query_plan import QueryTask
from app.core.config import Settings
from app.integrations.financial_narrative_source import find_registered_stock_dividend, registered_quote_box
from app.integrations.financial_reports import FinancialReports, ReportError, Turn

FX_QUESTION = "SAWACO đánh giá lại các khoản mục tiền tệ có gốc ngoại tệ theo tỷ giá nào?"
LAND_QUESTION = (
    "Theo thuyết minh báo cáo riêng HPG sáu tháng đầu năm 2025, công ty xử lý quyền sử dụng "
    "đất lâu dài và quyền sử dụng đất có thời hạn khác nhau thế nào? Dẫn đoạn nguồn."
)


@pytest.fixture
def registered_report(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    workspace = tmp_path / "workspace" / "finagent_v1_1"
    (workspace / "configs").mkdir(parents=True)
    pdf_path = tmp_path / "assets" / "pdfs" / "report.pdf"
    pdf_path.parent.mkdir(parents=True)
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(pdf_path)
    pdf_hash = hashlib.sha256(pdf_path.read_bytes()).hexdigest()

    def create(ticker, text, worker):
        registry = workspace / "registry.jsonl"
        box = {"xmin": 0.1, "ymin": 0.2, "xmax": 0.8, "ymax": 0.4}
        grounding = {"page": 1, "range": {"start": 0, "end": len(text)}, "box": box}
        registry.write_text(json.dumps({
            "source_document_id": "source-doc", "source_unit_id": "text-1", "source_type": "text",
            "page": 1, "text": text, "grounding": grounding, "atomic_grounding": [grounding],
        }, ensure_ascii=False) + "\n", encoding="utf-8")
        registry_path = "finagent_v1_1/registry.jsonl"
        manifest = workspace / "configs" / "pilot_source_manifest.json"
        manifest.write_text(json.dumps({"documents": {"report": {
            "display_name": f"{ticker} · Báo cáo riêng", "document_id": "report",
            "source_document_id": "source-doc", "pdf_sha256": pdf_hash,
            "registry_path": registry_path,
            "input_pins": {registry_path: hashlib.sha256(registry.read_bytes()).hexdigest()},
        }}}), encoding="utf-8")
        exact = tmp_path / "exact.json"
        exact.write_text(json.dumps({
            "source_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "documents": {"report": {
                "pdf": "assets/pdfs/report.pdf", "sha256": pdf_hash,
                "rows": [{"scope": "separate"}],
                "report_period": {
                    "value": {"start": "2025-01-01", "end": "2025-06-30"},
                    "witnesses": [{
                        "kind": "CANONICAL_REPORT_COVER", "page": 1,
                        "source_unit_id": "cover", "exact_quote": "cover",
                    }],
                },
            }},
        }), encoding="utf-8")
        settings = Settings(
            financial_reports_enabled=True, financial_reports_bundle=tmp_path,
            financial_reports_exact_index=exact,
            financial_reports_exact_index_sha256=hashlib.sha256(exact.read_bytes()).hexdigest(),
        )
        return FinancialReports(settings, factory=worker), registry

    return create


def _task(ticker, question):
    return QueryTask.model_validate({
        "task_id": "test", "service": "financial", "operation": "narrative",
        "interpreted_question": question,
        "entities": [{"ticker": ticker, "mention": ticker}],
        "constraints": {"scope": "separate"},
    })


def _failed_worker():
    raise OSError("worker fixture is unavailable")


FX_SOURCE = (
    "2.4 Các nghiệp vụ bằng ngoại tệ\n"
    "Tỷ giá ngày giao dịch được quy định riêng.\n"
    "Tỷ giá giao dịch thực tế khi đánh giá lại các khoản mục tiền tệ có gốc ngoại tệ:\n"
    "Tài sản dùng tỷ giá mua và nợ phải trả dùng tỷ giá bán tại ngân hàng giao dịch.\n"
    "2.5 Mục khác\n"
    "Đoạn ngoài chính sách ngoại tệ.\n"
)
LAND_SOURCE = (
    "**Quyền sử dụng đất**\n"
    "Quyền sử dụng đất lâu dài không trích khấu hao. Quyền sử dụng đất có thời hạn được "
    "phân bổ theo thời gian sử dụng đất.\n"
    "**Đoạn khác**\n"
)
DIVIDEND_QUESTION = (
    "Giả sử tui có 1.000 cổ AAA trong danh sách chốt quyền, đợt cổ tức năm 2024 "
    "tui nhận thêm mấy cổ? Chốt danh sách hôm nào? Xem bản riêng giúp tui."
)
DIVIDEND_SOURCE = (
    "Nghị quyết ngày 05 tháng 5 năm 2025 thông qua phương án chi trả cổ tức năm 2024 "
    "bằng cổ phiếu cho cổ đông hiện hữu theo tỷ lệ 20% (cổ đông sở hữu 10 cổ phiếu thường "
    "được nhận 2 cổ phiếu phát hành thêm).\n"
    "Ngày 27 tháng 6 năm 2025, Công ty đã chốt danh sách cổ đông để trả cổ tức bằng việc "
    "phát hành cổ phiếu. Ngày 18 tháng 7 năm 2025, Sở chấp thuận 5.000.000 cổ phiếu."
)


def test_stock_dividend_computes_with_quoted_ratio_and_date(registered_report):
    reports, _ = registered_report("AAA", DIVIDEND_SOURCE, _failed_worker)
    result = reports.ask_planned("owner", "report", _task("AAA", DIVIDEND_QUESTION))

    assert "200 cổ phiếu" in result["answer"] and "27/06/2025" in result["answer"]
    assert "18/07/2025" not in result["answer"]
    assert reports.has_verified_narrative("owner", "report", result)
    citation, = result["citations"]
    assert citation["quote"] in DIVIDEND_SOURCE
    assert "20%" in citation["quote"] and "5.000.000" not in citation["quote"]
    assert reports.source("owner", result["turn_id"], citation["source_id"], 1)["boxes"]
    assert not reports.has_verified_narrative("owner", "report", {**result, "answer": "201 cổ phiếu"})


def test_stock_dividend_recomputes_with_original_holding_when_rewrite_drops_it(registered_report):
    reports, _ = registered_report("AAA", DIVIDEND_SOURCE, _failed_worker)
    original = DIVIDEND_QUESTION.replace("1.000", "2.500").replace("nhận thêm mấy cổ", "nhận được bao nhiêu cổ phiếu")
    task = _task("AAA", "Nhận bao nhiêu cổ phiếu trả cổ tức năm 2024 của AAA?")
    result = reports.ask_planned("owner", "report", task, original_question=original)

    assert "500 cổ phiếu" in result["answer"]
    assert "27/06/2025" in result["answer"]
    assert reports.has_verified_narrative("owner", "report", result)


@pytest.mark.parametrize(("question", "source"), [
    (DIVIDEND_QUESTION.replace("2024", "2023"), DIVIDEND_SOURCE),
    (DIVIDEND_QUESTION.replace("1.000", "1.001"), DIVIDEND_SOURCE),
    (DIVIDEND_QUESTION, DIVIDEND_SOURCE.replace("20%", "10%")),
    (DIVIDEND_QUESTION, DIVIDEND_SOURCE.replace("chốt danh sách cổ đông", "thông báo với cổ đông")),
    (DIVIDEND_QUESTION, DIVIDEND_SOURCE + " Cổ đông sở hữu 10 cổ phiếu được nhận 3 cổ phiếu."),
    (DIVIDEND_QUESTION, DIVIDEND_SOURCE + " " + DIVIDEND_SOURCE),
])
def test_stock_dividend_abstains_when_input_or_proof_is_ambiguous(registered_report, question, source):
    reports, _ = registered_report("AAA", source, _failed_worker)
    assert find_registered_stock_dividend(reports._exact, reports.catalog()["documents"][0], question) is None


@pytest.mark.parametrize("separator", [None, "table", "page"])
def test_quote_spans_adjacent_registered_units_without_crossing_table_or_page(
    registered_report, separator,
):
    heading = "Đối với các khoản nợ đang được theo dõi ngoại bảng\n"
    body = "Số tiền bán khoản nợ được ghi nhận vào thu nhập khác.\n"
    reports, registry = registered_report("ACB", heading + body, _failed_worker)
    original = json.loads(registry.read_text())
    units = []
    for index, text in enumerate((heading, body)):
        start = 0 if index == 0 else len(heading)
        box = {"xmin": .1, "ymin": .2 + index * .1, "xmax": .8, "ymax": .3 + index * .1}
        grounding = {"page": 1, "range": {"start": start, "end": start + len(text)}, "box": box}
        units.append({
            **original, "source_unit_id": f"paragraph-{index}", "text": text,
            "grounding": grounding, "atomic_grounding": [grounding],
        })
    if separator == "table":
        units.insert(1, {**original, "source_type": "table", "text": "intervening table"})
    if separator == "page":
        units[1]["page"] = 2
    registry.write_text("\n".join(json.dumps(row) for row in units) + "\n")
    manifest = reports._exact.manifest
    registered = json.loads(manifest.read_text())
    entry = registered["documents"]["report"]
    entry["input_pins"][entry["registry_path"]] = hashlib.sha256(registry.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(registered))
    exact = SimpleNamespace(
        manifest=manifest, manifest_hash=hashlib.sha256(manifest.read_bytes()).hexdigest(),
    )
    box = registered_quote_box(exact, {"document_id": "report", "sha256": entry["pdf_sha256"]},
                               1, heading.strip() + "\n\n" + body.strip())
    if separator is None:
        assert box == pytest.approx({"xmin": .1, "ymin": .2, "xmax": .8, "ymax": .4})
    else:
        assert box is None


@pytest.mark.parametrize(("ticker", "question", "source", "excerpt"), [
    ("SAWACO", FX_QUESTION, FX_SOURCE, "nợ phải trả dùng tỷ giá bán"),
    ("HPG", LAND_QUESTION, LAND_SOURCE, "lâu dài không trích khấu hao"),
])
def test_fallback_quotes_only_bound_subsection_and_keeps_owner_source(
    registered_report, ticker, question, source, excerpt,
):
    reports, _ = registered_report(ticker, source, _failed_worker)
    result = reports.ask_planned("owner", "report", _task(ticker, question))
    citation, = result["citations"]
    assert result["status"] == "partial"
    assert excerpt in citation["quote"] and citation["quote"] in source
    assert "Đoạn ngoài" not in citation["quote"] and "Đoạn khác" not in citation["quote"]
    assert "Tỷ giá ngày giao dịch" not in citation["quote"]
    assert citation["page"] == 1
    assert reports.source("owner", result["turn_id"], citation["source_id"], 1)["boxes"]
    assert reports.pdf("owner", result["turn_id"], 1).startswith(b"%PDF-")
    with pytest.raises(ReportError) as foreign:
        reports.source("other", result["turn_id"], citation["source_id"], 1)
    assert foreign.value.status == 404
    with pytest.raises(ReportError) as revision:
        reports.source("owner", result["turn_id"], citation["source_id"], 2)
    assert revision.value.status == 404


def test_fallback_declines_unrelated_request_and_changed_registry(registered_report):
    reports, registry = registered_report("HPG", LAND_SOURCE, _failed_worker)
    for question in ("HPG trình bày chính sách hàng tồn kho như thế nào?", LAND_QUESTION):
        if question == LAND_QUESTION:
            registry.write_bytes(registry.read_bytes() + b"\n")
        with pytest.raises(ReportError) as error:
            reports.ask_planned("owner", "report", _task("HPG", question))
        assert error.value.code == "FINANCIAL_REPORT_WORKER_UNAVAILABLE"


@pytest.mark.parametrize("match", ["exact", "ambiguous", "different", "modified_registry"])
def test_page_only_worker_citation_highlights_only_a_pinned_verbatim_span(
    registered_report, match,
):
    quote = "Tài sản dùng tỷ giá mua và nợ phải trả dùng tỷ giá bán tại ngân hàng giao dịch."
    source = FX_SOURCE if match != "ambiguous" else FX_SOURCE + quote
    reports, registry = registered_report("SAWACO", source, _failed_worker)
    doc = reports.catalog()["documents"][0]
    identity = "chunk-p001-text-005"
    located = {
        "status": "PAGE_ONLY", "document_id": doc["document_id"],
        "draft_id": "draft", "source_id": identity, "pdf_page": 1,
        "document_sha256": doc["sha256"], "coordinate_system": "NORMALIZED_TOP_LEFT",
        "boxes": [],
    }

    class Worker:
        def highlight(self, *_):
            return {"http_status": 200, "payload": located}

        def page_image(self, *_):
            return {"http_status": 200, "payload": {
                "content_type": "image/png", "base64": b64encode(b"\x89PNG\r\n\x1a\n").decode(),
            }}

    reports._client = Worker()
    reports._save("owned-turn", Turn(
        "owner", doc["document_id"], "session", reports._generation, 1,
        {"revision": 1, "citations": [{
            "source_id": identity, "page": 1,
            "quote": quote if match != "different" else quote.replace("mua", "bán"),
        }]},
        draft="draft",
    ))
    if match == "modified_registry":
        registry.write_bytes(registry.read_bytes() + b"\n")
    preview = reports.source("owner", "owned-turn", identity, 1)
    assert preview["page"] == 1
    if match == "exact":
        [box] = preview["boxes"]
        assert box == pytest.approx({"x": .1, "y": .2, "w": .7, "h": .2})
    else:
        assert preview["boxes"] == []
    with pytest.raises(ReportError) as foreign:
        reports.source("other", "owned-turn", identity, 1)
    assert foreign.value.status == 404
