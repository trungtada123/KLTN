import hashlib
import json
from base64 import b64encode
from datetime import date
from types import SimpleNamespace

import pytest
from app.contexts.query.application.query_plan import QueryTask
from app.core.config import Settings
from app.integrations.financial_capital_contributions import (
    find_registered_capital_contributions,
    is_capital_contribution_request,
)
from app.integrations.financial_narrative_source import (
    find_registered_stock_dividend,
    registered_quote_box,
    registered_quote_with_context,
)
from app.integrations.financial_reports import (
    FinancialReports, ReportError, Turn, _retain_required_disclosure_aspects,
)

FX_QUESTION = "SAWACO đánh giá lại các khoản mục tiền tệ có gốc ngoại tệ theo tỷ giá nào?"
LAND_QUESTION = (
    "Theo thuyết minh báo cáo riêng HPG sáu tháng đầu năm 2025, công ty xử lý quyền sử dụng "
    "đất lâu dài và quyền sử dụng đất có thời hạn khác nhau thế nào? Dẫn đoạn nguồn."
)


def test_borrowing_cost_passage_does_not_answer_when_depreciation_starts():
    question = "Khoản vay có được vốn hóa, và khi nào bắt đầu khấu hao?"
    excerpts = {"loan": {"quote": "Vốn hóa kết thúc khi tài sản sẵn sàng sử dụng."}}
    selected, missing = {1: ("loan", 1, 1)}, {2: "một điều kiện khác"}
    _retain_required_disclosure_aspects(question, excerpts, selected, missing)
    assert missing == {2: "một điều kiện khác", 3: "thời điểm bắt đầu khấu hao"}
    excerpts["asset"] = {"quote": "Việc tính khấu hao bắt đầu từ khi tài sản\nsẵn sàng sử dụng."}
    _retain_required_disclosure_aspects(question, excerpts, selected, missing)
    assert selected[3] == ("asset", 1, 2)
    assert missing == {2: "một điều kiện khác"}


def test_deposit_classification_retains_both_maturity_notes_when_generic_policy_is_selected():
    question = "Nếu tiền gửi kỳ hạn gốc 5 tháng, còn 2 tháng đến hạn, xếp vào khoản nào?"
    excerpts = {
        "policy": {"quote": "Tương đương tiền gồm các khoản đầu tư ngắn hạn có kỳ hạn gốc không quá 3 tháng."},
        "cash": {"quote": "(i) Phản ánh các khoản tiền gửi có kỳ hạn gốc không quá 03 (ba) tháng tại ngân hàng."},
        "investment": {"quote": "(i) Tiền gửi tại ngân hàng với kỳ hạn gốc trên 3 tháng và kỳ hạn còn\nlại không quá 12 tháng."},
    }
    selected, missing = {1: ("policy", 1, 1)}, {}
    _retain_required_disclosure_aspects(question, excerpts, selected, missing)
    assert not missing
    assert set(selected.values()) == {("policy", 1, 1), ("cash", 1, 1), ("investment", 1, 2)}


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

    def create(ticker, text, worker, *, units=None):
        registry = workspace / "registry.jsonl"
        box = {"xmin": 0.1, "ymin": 0.2, "xmax": 0.8, "ymax": 0.4}
        grounding = {"page": 1, "range": {"start": 0, "end": len(text)}, "box": box}
        records = units if units is not None else [{
            "source_document_id": "source-doc", "source_unit_id": "text-1", "source_type": "text",
            "page": 1, "text": text, "grounding": grounding, "atomic_grounding": [grounding],
        }]
        registry.write_text(
            "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
            encoding="utf-8",
        )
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


CAPITAL_QUESTION = (
    "Tới cuối tháng 6/2025, AAA còn chưa góp đủ vốn cho những công ty con nào? "
    "Cộng lại còn phải góp bao nhiêu?"
)
CAPITAL_NOTE = (
    "(i) Ngày 20 tháng 3 năm 2025, Công ty đã phê duyệt Nghị quyết số 05/NQ "
    "về việc tăng vốn góp thêm 9.000.000 VND vào Công ty A. Tại ngày 30 tháng 6 năm 2025, "
    "Công ty đã góp 2.000.000 VND bằng tiền chuyển khoản."
)
CAPITAL_SECOND = (
    "(ii) Ngày 20 tháng 3 năm 2025, Công ty đã thông qua Nghị quyết số 06/NQ "
    "về việc tăng vốn góp thêm 3.000.000 đồng vào Công ty B. Tính đến ngày 30 tháng 6 năm 2025, "
    "Công ty đã góp đủ số vốn trên."
)


def _capital_units(note, second):
    def unit(identity, text, start, source_type="text", row=None):
        grounding = {
            "page": 1, "range": {"start": start, "end": start + len(text)},
            "box": {"xmin": 0.1, "ymin": 0.2, "xmax": 0.8, "ymax": 0.4},
        }
        table = None if row is None else {"table_id": "table-1", "row": row, "col": 1}
        return {
            "source_document_id": "source-doc", "source_unit_id": identity, "source_type": source_type,
            "page": 1, "text": text, "grounding": grounding, "atomic_grounding": [grounding], "table": table,
        }

    heading = "Các công ty con trực tiếp:"
    return [
        unit("text-0", heading, 0),
        unit("table-1", "<table><tr></tr><tr></tr><tr></tr></table>", len(heading) + 2, "table"),
        unit("cell-0", "Tên công ty", 34, "table_cell", 0),
        unit("cell-1", "Công ty A (i)", 44, "table_cell", 1),
        unit("cell-2", "Công ty B (ii)", 51, "table_cell", 2),
        unit("text-1", note, 100),
        unit("text-2", second, 500),
    ]


def test_capital_contributions_use_the_registered_roster_and_open_citations(registered_report):
    units = _capital_units(CAPITAL_NOTE, CAPITAL_SECOND)
    reports, _ = registered_report("AAA", "", _failed_worker, units=units)
    assert is_capital_contribution_request(CAPITAL_QUESTION)
    assert is_capital_contribution_request("Vốn còn phải góp vào các công ty con là bao nhiêu?")
    assert not is_capital_contribution_request("Công ty con đã góp bao nhiêu vốn?")
    assert not is_capital_contribution_request("Cả nhóm và các công ty con còn phải góp bao nhiêu?")
    result = reports.ask_planned("owner", "report", _task("AAA", CAPITAL_QUESTION))
    assert "- Công ty A: còn 7.000.000 đồng" in result["answer"]
    assert "- Công ty B:" not in result["answer"]
    assert "Tổng số vốn còn phải góp là 7.000.000 đồng." in result["answer"]
    assert result["status"] == "draft"
    assert reports.has_verified_narrative("owner", "report", result)
    assert not reports.has_verified_narrative("other", "report", result)
    assert not reports.has_verified_narrative("owner", "report", {**result, "citations": result["citations"][:1]})
    for citation in result["citations"]:
        assert any(citation["quote"] in unit["text"] for unit in units)
        assert reports.source("owner", result["turn_id"], citation["source_id"], 1)["boxes"]


@pytest.mark.parametrize("second", [
    "Không có thuyết minh tại đây.",
    CAPITAL_SECOND.replace("30 tháng 6", "30 tháng 5"),
    CAPITAL_SECOND.replace("góp đủ số vốn trên", "góp 4.000.000 đồng"),
    CAPITAL_SECOND.replace("Công ty B.", "Công ty Bất động sản."),
    CAPITAL_SECOND.replace("Công ty B.", "Công ty B Chi nhánh."),
    CAPITAL_SECOND + "\n" + CAPITAL_SECOND,
])
def test_capital_contributions_keep_proven_entry_without_unproven_total(registered_report, second):
    reports, _ = registered_report("AAA", "", _failed_worker, units=_capital_units(CAPITAL_NOTE, second))
    result = reports.ask_planned("owner", "report", _task("AAA", CAPITAL_QUESTION))
    assert result["status"] == "partial"
    assert "- Công ty A: còn 7.000.000 đồng" in result["answer"]
    assert "Chưa xác minh đủ các đợt" in result["answer"]
    assert "Tổng số vốn còn phải góp là" not in result["answer"]
    assert reports.has_verified_narrative("owner", "report", result)
    assert not reports.has_verified_narrative("owner", "report", {**result, "status": "draft"})


def test_capital_contributions_reject_a_different_as_of_date_or_registry(registered_report):
    reports, registry = registered_report(
        "AAA", "", _failed_worker, units=_capital_units(CAPITAL_NOTE, CAPITAL_SECOND),
    )
    document = reports._document("report")
    period = {"start": date(2025, 1, 1), "closing": date(2025, 6, 30)}
    assert find_registered_capital_contributions(reports._exact, document, CAPITAL_QUESTION, **period)
    assert not find_registered_capital_contributions(
        reports._exact, document, CAPITAL_QUESTION.replace("6/2025", "5/2025"), **period,
    )
    registry.write_text("{}", encoding="utf-8")
    assert not find_registered_capital_contributions(reports._exact, document, CAPITAL_QUESTION, **period)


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


@pytest.mark.parametrize("separator", ["same_unit", "adjacent", "table", "page", "gap"])
def test_disclosure_keeps_only_an_adjacent_governing_condition(registered_report, separator):
    condition = "Khi giá trị thu hồi được\nước tính một cách đáng tin cậy thì:"
    body = "Khoản phải thu được rà soát và xác định theo hồ sơ đã đối chiếu."

    def unit(identity, text, start, page=1, source_type="text"):
        g = {
            "page": page, "range": {"start": start, "end": start + len(text)},
            "box": {"xmin": .1, "ymin": .2, "xmax": .8, "ymax": .4},
        }
        return {
            "source_document_id": "source-doc", "source_unit_id": identity,
            "source_type": source_type, "page": page, "text": text,
            "grounding": g, "atomic_grounding": [g],
        }

    units = [unit("condition", condition + "\n", 0)]
    if separator == "same_unit":
        units = [unit("joined", condition + "\n" + body, 0)]
    else:
        units.append(unit("rule", body, len(condition) + (31 if separator == "gap" else 1),
                          page=2 if separator == "page" else 1))
        if separator == "table":
            units.insert(1, unit("table", "<table></table>", len(condition), source_type="table"))
    reports, _ = registered_report("AAA", "", _failed_worker, units=units)
    document = reports._document("report")
    where = 2 if separator == "page" else 1
    box, lead = registered_quote_with_context(reports._exact, document, where, body)
    assert box
    if separator in {"same_unit", "adjacent"}:
        task = _task("AAA", "Khoản phải thu được xác định thế nào?")
        result = reports._publish_registered_disclosure(
            "owner", document, task,
            {"rule": {"quote": body, "page": 1}}, {1: ("rule", 1, 1)}, {}, (), {},
            analysis_incomplete=False,
        )
        assert condition == lead["quote"]
        assert [citation["quote"] for citation in result["citations"]] == [condition, body]
        assert reports.has_verified_narrative("owner", "report", result)
        for citation in result["citations"]:
            assert reports.source("owner", result["turn_id"], citation["source_id"], 1)["boxes"]
    else:
        assert lead is None


@pytest.mark.parametrize("separator", [None, "other_marker", "duplicate_marker", "page", "gap"])
def test_disclosure_adds_only_the_registered_heading_linked_to_its_table_note(registered_report, separator):
    heading = "5. CÁC KHOẢN ĐẦU TƯ TÀI CHÍNH\na. Đầu tư tài chính ngắn hạn\n"
    label = "Tiền gửi có kỳ hạn (ii)" if separator == "other_marker" else "Tiền gửi có kỳ hạn (i)"
    labels = [label, "Khoản đầu tư khác (i)"] if separator == "duplicate_marker" else [label]
    table = "<table><tr>" + "".join(f"<td>{item}</td>" for item in labels) + "</tr></table>"
    footnote = "(i) Tiền gửi có kỳ hạn gốc trên 3 tháng và kỳ hạn còn lại không quá 12 tháng."

    def unit(identity, kind, text, start, page=1):
        grounding = {
            "page": page, "range": {"start": start, "end": start + len(text)},
            "box": {"xmin": .1, "ymin": .2, "xmax": .8, "ymax": .4},
        }
        return {
            "source_document_id": "source-doc", "source_unit_id": identity,
            "source_type": kind, "page": page, "text": text,
            "grounding": grounding, "atomic_grounding": [grounding],
        }

    # Registry serialization can store tables before the heading that precedes them in the PDF.
    units = [
        unit("table", "table", table, len(heading) + 2, page=2 if separator == "page" else 1),
        unit("heading", "text", heading, 0),
        unit("footnote", "text", footnote, len(heading) + len(table) + (40 if separator == "gap" else 4)),
    ]
    reports, _ = registered_report("AAA", "", _failed_worker, units=units)
    document = reports._document("report")
    task = _task("AAA", "Tiền gửi được phân loại ra sao?")
    result = reports._publish_registered_disclosure(
        "owner", document, task, {"footnote": {"quote": footnote, "page": 1}},
        {1: ("footnote", 1, 1)}, {}, (), {}, analysis_incomplete=False,
    )
    expected = [footnote] if separator else [heading.strip(), footnote]
    assert [citation["quote"] for citation in result["citations"]] == expected
    assert reports.has_verified_narrative("owner", "report", result)
    for citation in result["citations"]:
        assert reports.source("owner", result["turn_id"], citation["source_id"], 1)["boxes"]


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
