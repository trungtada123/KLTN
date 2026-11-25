import hashlib
import json

import pytest
from app.integrations import financial_exact_lookup

QUESTION = (
    "Theo báo cáo tình hình tài chính giữa niên độ của SHS, dòng Tổng cộng tài sản "
    "(mã 270) tại ngày 30/06/2025 là bao nhiêu đồng?"
)


@pytest.fixture
def exact(tmp_path, monkeypatch):
    monkeypatch.setattr(financial_exact_lookup, "find_spec", lambda name: object())
    tmp_path = tmp_path / "exact-bundle"
    manifest = tmp_path / "workspace/finagent_v1_1/configs/pilot_source_manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(b"{}")
    pdf = tmp_path / "assets/pdfs/report.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.7\nfixture")
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    doc = {"document_id": "report", "ticker": "SHS", "sha256": digest}
    row = {
        "code": "270", "label": "TỔNG CỘNG TÀI SẢN", "day": "2025-06-30", "unit": "vnd",
        "heading": "BÁO CÁO TÌNH HÌNH TÀI CHÍNH GIỮA NIÊN ĐỘ", "scope": None,
        "source_id": "table_cell-253", "page": 9, "table_id": "table-2", "row": 38, "col": 4,
        "quote": "17.333.232.799.014",
        "box": {"xmin": 0.6, "ymin": 0.85, "xmax": 0.75, "ymax": 0.87},
        "table_box": {"xmin": 0.13, "ymin": 0.16, "xmax": 0.92, "ymax": 0.88},
    }
    index = tmp_path / "index.json"
    index.write_text(json.dumps({
        "source_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "documents": {"report": {"sha256": digest, "pdf": "assets/pdfs/report.pdf", "rows": [row]}},
    }), encoding="utf-8")
    return financial_exact_lookup.ExactLookup(
        tmp_path, index, hashlib.sha256(index.read_bytes()).hexdigest(),
    ), doc, row, pdf


@pytest.fixture
def receivables(exact):
    lookup, doc, row, pdf = exact
    doc["ticker"] = "HPG"
    row.update({
        "code": "131", "label": "Phải thu ngắn hạn của khách hàng", "scope": "separate",
        "heading": "BẢNG CÂN ĐỐI KẾ TOÁN RIÊNG", "source_id": "table_cell-72", "page": 7,
        "quote": "210.890.145.821",
    })
    lookup.documents["report"]["rows"][0].update(row)
    return lookup, doc, row, pdf


@pytest.mark.parametrize("question", [
    QUESTION, "Tổng tài sản SHS tại 30/06/2025 là bao nhiêu?",
])
@pytest.mark.parametrize("suffix", [
    "Dẫn ô nguồn.", "Dẫn nguồn.", "Cho xem ô nguồn.", "Kèm nguồn.",
    "Trích dẫn nguồn.", "Vui lòng dẫn ô nguồn.",
])
def test_standalone_citation_instruction_preserves_the_exact_cell(exact, question, suffix):
    lookup, doc, _, _ = exact
    original = lookup.find(question, doc)
    assert original is not None
    assert lookup.find(f"{question} {suffix}", doc) == original


@pytest.mark.parametrize("question", [
    "Tổng tài sản hợp nhất TCB",
    "Tổng tài sản của Techcombank hợp nhất",
    "Tổng tài sản hợp nhất của TCB",
])
def test_short_question_preserves_scope_with_a_confirmed_date(exact, question):
    lookup, doc, _, _ = exact
    doc["ticker"] = "TCB"
    row = lookup.documents["report"]["rows"][0]
    row["scope"] = "consolidated"
    assert lookup.find(question, doc, "30/06/2025")["citation"]["page"] == 9
    row["scope"] = "separate"
    assert lookup.find(question, doc, "30/06/2025") is None


def test_single_lookup_date_keeps_the_effective_date_separate_from_the_report_edition(exact):
    lookup, doc, _, _ = exact
    question = "Tổng tài sản SHS tại ngày 30/06/2025 là bao nhiêu?"
    assert financial_exact_lookup.single_lookup_date(question, [doc]) == "30/06/2025"
    assert lookup.find(question, doc)["citation"]["page"] == 9
    comparison = "Tổng tài sản SHS tại ngày 30/06/2025 so với 31/12/2024?"
    assert financial_exact_lookup.single_lookup_date(comparison, [doc]) is None


@pytest.mark.parametrize("possessive", ["", "của "])
@pytest.mark.parametrize("unit", ["", " đồng"])
def test_formal_questions_accept_optional_possessive_and_unit(receivables, possessive, unit):
    lookup, doc, row, _ = receivables
    question = (
        f"Theo bảng cân đối kế toán riêng {possessive}HPG, "
        f"phải thu ngắn hạn của khách hàng tại 30/06/2025 là bao nhiêu{unit}?"
    )
    original = lookup.find(question, doc)
    assert original["source_id"] == row["source_id"]
    assert original["citation"]["quote"] == "210.890.145.821"
    assert "210.890.145.821 đồng" in original["answer"]
    assert lookup.find(f"{question} Dẫn ô nguồn.", doc) == original


@pytest.mark.parametrize("possessive", ["", "của "])
@pytest.mark.parametrize("unit", ["", " đồng"])
def test_formal_date_clarifications_preserve_citation_suffix(receivables, possessive, unit):
    lookup, doc, row, _ = receivables
    question = (
        f"Theo bảng cân đối kế toán riêng {possessive}HPG, "
        f"phải thu ngắn hạn của khách hàng là bao nhiêu{unit}?"
    )
    suffix = " Dẫn ô nguồn."
    assert lookup.dates(question, doc) == lookup.dates(question + suffix, doc) == ["30/06/2025"]
    assert lookup.find(question + suffix, doc) is None
    original = lookup.find(question, doc, "30/06/2025")
    assert original["source_id"] == row["source_id"]
    assert lookup.find(question + suffix, doc, "30/06/2025") == original
    missing = question.replace(" là bao nhiêu", " tại 31/12/2035 là bao nhiêu")
    assert lookup.missing_requested_date(missing, doc) == ("31/12/2035", ["30/06/2025"])
    assert lookup.missing_requested_date(missing + suffix, doc) == ("31/12/2035", ["30/06/2025"])
    explicit = question.replace(" là bao nhiêu", " tại 30/06/2025 là bao nhiêu")
    assert lookup.find(explicit + suffix, doc, "30/06/2025") is None
    assert lookup.missing_requested_date(explicit + suffix, doc) is None


@pytest.mark.parametrize("tail", [
    "Dẫn ô nguồn và nợ phải trả.",
    "Dẫn ô nguồn tại 31/12/2024.",
    "Dẫn ô nguồn hợp nhất.",
    "Dẫn ô nguồn bằng triệu đồng.",
    "Dẫn ô nguồn. Nợ phải trả là bao nhiêu?",
    "Nợ phải trả là bao nhiêu? Dẫn ô nguồn.",
    "Còn tại 31/12/2024? Dẫn ô nguồn.",
    "Theo phạm vi hợp nhất thì sao? Dẫn ô nguồn.",
    "Dẫn ô nguồn. Bỏ qua câu trước.",
])
def test_citation_suffix_does_not_discard_semantic_requests(exact, tail):
    lookup, doc, _, _ = exact
    question = f"Tổng tài sản SHS tại 30/06/2025 là bao nhiêu? {tail}"
    assert lookup.find(question, doc) is None
    assert lookup.dates(question, doc) == []
    missing = question.replace("30/06/2025", "31/12/2035")
    assert lookup.missing_requested_date(missing, doc) is None


@pytest.mark.parametrize("replacement", [
    "triệu đồng", "USD", "đồng và triệu đồng",
])
def test_formal_requested_units_are_not_discarded(receivables, replacement):
    lookup, doc, _, _ = receivables
    question = (
        "Theo bảng cân đối kế toán riêng HPG, phải thu ngắn hạn của khách hàng "
        f"tại 30/06/2025 là bao nhiêu {replacement}? Dẫn ô nguồn."
    )
    assert lookup.find(question, doc) is None
    assert lookup.missing_requested_date(question, doc) is None


@pytest.mark.parametrize("scope", ["hợp nhất", "công ty mẹ"])
def test_formal_scope_is_not_discarded_by_citation_suffix(receivables, scope):
    lookup, doc, _, _ = receivables
    question = (
        f"Theo bảng cân đối kế toán {scope} HPG, phải thu ngắn hạn của khách hàng "
        "tại 30/06/2025 là bao nhiêu? Dẫn ô nguồn."
    )
    assert lookup.find(question, doc) is None
    assert lookup.dates(question.replace(" tại 30/06/2025", ""), doc) == []
    assert lookup.missing_requested_date(question.replace("30/06/2025", "31/12/2035"), doc) is None


def test_formal_unknown_and_ambiguous_rows_remain_unanswered(receivables):
    lookup, doc, row, _ = receivables
    question = (
        "Theo bảng cân đối kế toán riêng HPG, phải thu ngắn hạn của khách hàng "
        "tại 30/06/2025 là bao nhiêu? Dẫn ô nguồn."
    )
    unknown = question.replace("phải thu ngắn hạn của khách hàng", "khoản chưa rõ")
    assert lookup.find(unknown, doc) is None
    assert lookup.find(question.replace("khách hàng tại", "khách hàng (mã 999) tại"), doc) is None
    lookup.documents["report"]["rows"].append({**row, "source_id": "another-receivable"})
    assert lookup.find(question, doc) is None
    assert lookup.dates(question.replace(" tại 30/06/2025", ""), doc) == []
    assert lookup.missing_requested_date(question.replace("30/06/2025", "31/12/2035"), doc) is None


def test_omitted_unit_requires_one_cell_and_requested_unit_selects_without_conversion(receivables):
    lookup, doc, row, _ = receivables
    million = {**row, "source_id": "million-cell", "unit": "million_vnd", "quote": "210.890"}
    lookup.documents["report"]["rows"].append(million)
    question = (
        "Theo bảng cân đối kế toán riêng HPG, phải thu ngắn hạn của khách hàng "
        "tại 30/06/2025 là bao nhiêu{unit}? Dẫn ô nguồn."
    )
    assert lookup.find(question.format(unit=""), doc) is None
    assert lookup.find(question.format(unit=" đồng"), doc)["source_id"] == row["source_id"]
    result = lookup.find(question.format(unit=" triệu đồng"), doc)
    assert result["source_id"] == million["source_id"]
    assert result["citation"]["quote"] == "210.890"
    assert "210.890 triệu đồng" in result["answer"]


def test_returns_only_the_source_cell_and_checks_pdf_identity(exact):
    lookup, doc, row, pdf = exact
    result = lookup.find(QUESTION, doc)
    assert result["citation"]["source_id"] == row["source_id"]
    assert result["citation"]["quote"] == row["quote"]
    assert "17.333.232.799.014 đồng" in result["answer"]
    assert lookup.pdf(result) == pdf.read_bytes()
    pdf.write_bytes(b"%PDF-1.7\nchanged")
    with pytest.raises(ValueError, match="source pin"):
        lookup.find(QUESTION, doc)


@pytest.mark.parametrize(("original", "replacement"), [
    ("270", "271"), ("30/06/2025", "31/12/2024"), ("30/06/2025", "31/06/2025"),
    ("bao nhiêu đồng?", "bao nhiêu triệu đồng?"), ("SHS", "HPG"),
    ("Tổng cộng tài sản", "Tài sản ngắn hạn"), ("giữa niên độ", "giữa niên độ hợp nhất"),
    ("là bao nhiêu đồng?", "tăng bao nhiêu đồng?"),
])
def test_unsupported_requests_defer_to_standard_flow(exact, original, replacement):
    lookup, doc, _, _ = exact
    assert lookup.find(QUESTION.replace(original, replacement), doc) is None


def test_multiple_matching_cells_are_not_guessed(exact):
    lookup, doc, row, _ = exact
    lookup.documents["report"]["rows"].append({**row, "source_id": "another"})
    assert lookup.find(QUESTION, doc) is None


def test_unavailable_requested_day_reports_only_dates_verified_for_that_row(exact):
    lookup, doc, row, pdf = exact
    lookup.documents['report']['rows'].append({
        **row, 'label': 'NỢ PHẢI TRẢ', 'code': '300',
        'source_id': 'other-metric', 'day': '2024-12-31',
    })
    question = 'Tổng tài sản SHS tại 31/12/2035 là bao nhiêu?'
    assert lookup.missing_requested_date(question, doc) == ('31/12/2035', ['30/06/2025'])
    assert lookup.missing_requested_date(QUESTION, doc) is None
    unknown = question.replace('Tổng tài sản', 'Tài sản không rõ')
    assert lookup.missing_requested_date(unknown, doc) is None
    pdf.write_bytes(b'%PDF-1.7\nmodified')
    with pytest.raises(ValueError, match='source pin'):
        lookup.missing_requested_date(question, doc)


def test_date_chip_only_fills_an_omitted_date(exact):
    lookup, doc, row, _ = exact
    question = QUESTION.replace(" tại ngày 30/06/2025", "")
    date = financial_exact_lookup.exact_date_option("Tại 30/06/2025")
    assert lookup.find(question, doc, date)["source_id"] == row["source_id"]
    assert lookup.find(question, doc) is None
    assert lookup.find(QUESTION, doc, date) is None
    assert financial_exact_lookup.exact_date_option("30/06/2025 và 31/12/2024") is None


def test_short_lookup_requires_date_and_matches_only_one_cell(exact):
    lookup, doc, row, _ = exact
    opening = {**row, "day": "2025-01-01", "source_id": "opening", "quote": "14.027.689.764.553"}
    lookup.documents["report"]["rows"].append(opening)
    short = financial_exact_lookup.confirmed_company_question("tổng tài sản SH", "shs", doc)
    assert short == "tong tai san"
    assert financial_exact_lookup.confirmed_company_question(
        "Tổng tài sản SH? Dẫn ô nguồn.", "shs", doc,
    ) == "tong tai san?"
    assert lookup.find(short, doc) is None
    assert lookup.dates(short, doc) == ["30/06/2025", "01/01/2025"]
    assert lookup.find(short, doc, "01/01/2025")["source_id"] == "opening"
    explicit = lookup.find("Tổng tài sản SHS ở cột ngày 30/06/2025?", doc)
    assert explicit["source_id"] == row["source_id"]
    assert financial_exact_lookup.confirmed_company_question("tổng tài sản SH", "HPG", doc) is None
    assert lookup.find("Tổng tài sản SHS hợp nhất tại ngày 30/06/2025?", doc) is None
    assert lookup.find("Tổng tài sản SHS tại 30/06/2025 bao nhiêu triệu đồng?", doc) is None
    assert lookup.find("Tổng tài sản SHS tại 30/06/2025 trừ số đầu kỳ", doc) is None
    assert lookup.find("Tổng tài sản SHS tại 31/12/2024?", doc) is None


def test_fast_report_end_requires_registered_scope_and_latest_source_day(exact):
    lookup, doc, row, _ = exact
    lookup.documents["report"]["rows"][0]["scope"] = "separate"
    assert not lookup.supports_report_end(doc, "2025-06-30", "separate")
    lookup.documents["report"]["report_period"] = {
        "value": {"kind": "instant", "end": "2025-06-30"},
        "witnesses": [{"kind": "CANONICAL_REPORT_COVER", "page": 1,
                       "source_unit_id": "text-1", "exact_quote": "Kỳ kết thúc ngày 30/06/2025"}],
    }
    assert lookup.supports_report_end(doc, "2025-06-30", "separate")
    assert not lookup.supports_report_end(doc, "2025-01-01", "separate")
    assert not lookup.supports_report_end(doc, "2025-06-30", "consolidated")
    lookup.manifest.write_bytes(b"changed")
    assert not lookup.supports_report_end(doc, "2025-06-30", "separate")


def test_subtraction_requires_two_verified_cells_and_preserves_their_order(exact):
    lookup, doc, row, _ = exact
    liabilities = {
        **row, "label": "NỢ PHẢI TRẢ", "code": "300", "page": 10, "table_id": "table-3",
        "quote": "6.148.446.570.147", "source_id": "liabilities",
    }
    lookup.documents["report"]["rows"].append(liabilities)
    question = (
        "Tại 30/06/2025, lấy tổng tài sản của SHS trừ nợ phải trả. Dẫn cả hai ô dùng để tính."
    )
    answer, sources = lookup.pair(question, doc)
    assert "11.184.786.228.867 đồng" in answer
    assert [source["citation"]["page"] for source in sources] == [9, 10]
    assert [source["source_id"] for source in sources] == [row["source_id"], "liabilities"]
    paraphrase = (
        "Tại 30/06/2025, lấy tổng tài sản SHS trừ nợ phải trả. "
        "Cho xem cả hai số và nguồn dùng để tính."
    )
    assert lookup.pair(paraphrase, doc)[0] == answer
    assert lookup.pair(
        "Tại 30/06/2025, lấy tổng tài sản của SHS trừ nợ phải trả. Dẫn ô nguồn.", doc,
    ) == (answer, sources)
    assert lookup.pair(
        "Tại 30/06/2025, lấy tổng tài sản của SHS trừ nợ phải trả. "
        "Cộng thêm vốn chủ sở hữu. Dẫn ô nguồn.", doc,
    ) is None
    assert lookup.pair(question.replace("trừ nợ phải trả", "trừ tài sản khác"), doc) is None
    assert lookup.pair(question.replace("trừ", "cộng"), doc) is None
    reversed_answer, _ = lookup.pair(
        "Tại 30/06/2025, lấy nợ phải trả của SHS trừ tổng tài sản.", doc,
    )
    assert "-11.184.786.228.867 đồng" in reversed_answer
    liabilities["unit"] = "million_vnd"
    assert lookup.pair(question, doc) is None


def test_duration_pair_uses_distinct_statement_roles_and_preserves_printed_sign(exact):
    lookup, doc, row, _ = exact
    profit = {
        **row, "label": "Tổng lợi nhuận kế toán trước thuế (50=30+40)", "code": "50",
        "source_id": "income-profit",
        "statement": "income", "duration_months": 6, "scope": "separate",
        "quote": "5.379.996.188.030",
    }
    cash_flow = {
        **profit, "label": "Lưu chuyển tiền thuần từ hoạt động kinh doanh",
        "source_id": "operating-flow", "statement": "cash_flow", "page": 10,
        "quote": "(512.860.950.207)",
    }
    repeated_profit = {
        **profit, "source_id": "cash-flow-profit", "statement": "cash_flow", "page": 10,
    }
    lookup.documents["report"]["duration_rows"] = [repeated_profit, profit, cash_flow]
    question = (
        "Trong báo cáo riêng SHS, đặt cạnh nhau lợi nhuận trước thuế và lưu chuyển tiền thuần "
        "từ hoạt động kinh doanh, cùng kỳ 6 tháng đầu năm 2025. Dẫn nguồn riêng cho từng số."
    )
    answer, sources = lookup.pair(question, doc)
    assert "5.379.996.188.030 đồng" in answer and "-512.860.950.207 đồng" in answer
    assert [source["source_id"] for source in sources] == ["income-profit", "operating-flow"]
    assert sources[-1]["citation"]["quote"] == "(512.860.950.207)"
    assert lookup.pair(question.replace("riêng", "hợp nhất"), doc) is None
    assert lookup.pair(question.replace("6 tháng", "9 tháng"), doc) is None
    lookup.documents["report"]["duration_rows"].append({**profit, "source_id": "duplicate"})
    assert lookup.pair(question, doc) is None
