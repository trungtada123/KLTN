from copy import deepcopy

import pytest
from app.integrations.financial_explicit_intent import explicit_disclosure

DOCUMENT = {"ticker": "HPG"}
QUESTION = (
    "Tại 30/06/2025, theo báo cáo tài chính riêng của HPG, "
    "vì sao báo cáo chưa trình bày giá trị hợp lý của công cụ tài chính? Dẫn đoạn thuyết minh."
)


def test_explicit_report_disclosure_keeps_date_and_scope():
    assert explicit_disclosure(QUESTION, DOCUMENT) == ("2025-06-30", "separate")
    inventory = (
        "Theo thuyết minh báo cáo tài chính riêng HPG tại 30/06/2025, "
        "hàng tồn kho được ghi nhận theo nguyên tắc nào? Dẫn nguồn."
    )
    assert explicit_disclosure(inventory, DOCUMENT) == ("2025-06-30", "separate")


@pytest.mark.parametrize("question", [
    QUESTION.replace("30/06/2025", "31/06/2025"),
    QUESTION.replace("HPG", "HPG và ACB"),
    QUESTION.replace("riêng", "riêng và hợp nhất"),
    QUESTION.replace("Tại 30/06/2025, ", ""),
    QUESTION.replace("vì sao báo cáo chưa trình bày", "lợi nhuận kỳ này là bao nhiêu;"),
    QUESTION.replace("vì sao báo cáo chưa trình bày", "tại sao lợi nhuận chưa trình bày"),
    QUESTION.replace("vì sao báo cáo chưa trình bày", "so sánh tại sao chưa trình bày"),
    QUESTION + " Còn 31/12/2024?",
    QUESTION.replace("vì sao báo cáo chưa trình bày giá trị hợp lý của công cụ tài chính",
                     "vì sao khoản này được ghi nhận theo chính sách kế toán đó"),
    QUESTION.replace("vì sao báo cáo chưa trình bày giá trị hợp lý của công cụ tài chính",
                     "tại sao chỉ tiêu trên về công cụ tài chính chưa được trình bày"),
    QUESTION.replace("công cụ tài chính", "công cụ tài chính đó"),
    "Lợi nhuận HPG kỳ này bao nhiêu?",
    "Còn đầu kỳ thì sao?",
])
def test_uncertain_or_unsupported_request_stays_with_interpreter(question):
    assert explicit_disclosure(question, DOCUMENT) is None


@pytest.fixture
def source_context():
    return {
        "scope": "separate",
        "report_period": {
            "value": {"kind": "duration", "start": "2025-01-01", "end": "2025-06-30"},
            "witnesses": [{
                "kind": "CANONICAL_REPORT_COVER", "page": 1,
                "source_unit_id": "cover-text", "exact_quote": "Sáu tháng kết thúc 30/06/2025",
            }],
        },
    }


@pytest.mark.parametrize("question", [
    "HPG ghi nhận hàng tồn kho theo nguyên tắc nào trong báo cáo riêng sáu tháng đầu năm 2025?",
    "Chính sách kế toán HPG nêu gì về hàng tồn kho?",
    "Theo báo cáo riêng HPG, hàng tồn kho được ghi nhận theo nguyên tắc nào? Dẫn nguồn.",
    "Theo thuyết minh Hòa Phát, nguyên tắc ghi nhận hàng tồn kho là gì?",
    "Phương pháp khấu hao theo báo cáo là gì?",
    "Giải thích phương pháp khấu hao tài sản cố định trong báo cáo riêng.",
    "HPG có công bố giá trị hợp lý của công cụ tài chính không?",
])
def test_cover_backed_document_context_allows_literal_policy(question, source_context):
    original_context = deepcopy(source_context)
    original_document = deepcopy(DOCUMENT)
    original_question = question
    assert explicit_disclosure(question, DOCUMENT, source_context=source_context) == (
        "2025-06-30", "separate",
    )
    assert question == original_question
    assert source_context == original_context
    assert DOCUMENT == original_document
    assert explicit_disclosure(question, DOCUMENT) is None


def test_definition_uses_selected_document_cover_without_numeric_period(source_context):
    source_context["report_period"]["value"].update(start="2025-07-01", end="2025-09-30")
    question = "Theo thuyết minh SAWACO, tiền và các khoản tương đương tiền gồm những gì?"
    assert explicit_disclosure(question, {"ticker": "SAWACO"}, source_context=source_context) == (
        "2025-09-30", "separate",
    )
    assert "30/09/2025" not in question
    assert explicit_disclosure(question, {"ticker": "SAWACO"}) is None


@pytest.mark.parametrize("metric", ["lãi ròng", "lãi gộp", "lãi sau thuế", "doanh số"])
def test_mixed_policy_and_quantitative_alias_still_requires_interpretation(source_context, metric):
    question = f"Chính sách hàng tồn kho là gì và {metric}?"
    assert explicit_disclosure(question, DOCUMENT, source_context=source_context) is None


@pytest.mark.parametrize("half", ["nửa đầu năm 2025", "nửa đầu 2025"])
def test_half_year_source_descriptor_and_literal_source_request(half, source_context):
    question = (
        f"Trong BCTC riêng {half} của HPG, "
        "hàng tồn kho được xác định theo cơ sở nào? Cho biết nguồn."
    )
    assert explicit_disclosure(question, DOCUMENT, source_context=source_context) == (
        "2025-06-30", "separate",
    )
    assert explicit_disclosure(question, DOCUMENT) is None
    source_context["report_period"]["witnesses"] = []
    assert explicit_disclosure(question, DOCUMENT, source_context=source_context) is None


def test_second_half_requires_matching_whole_source_interval(source_context):
    source_context["report_period"]["value"].update(start="2025-07-01", end="2025-12-31")
    question = (
        "Trong BCTC riêng nửa cuối năm 2025 của HPG, "
        "hàng tồn kho được xác định theo cơ sở nào? Cho biết nguồn."
    )
    assert explicit_disclosure(question, DOCUMENT, source_context=source_context) == (
        "2025-12-31", "separate",
    )
    assert explicit_disclosure(
        question.replace("nửa cuối", "nửa đầu"), DOCUMENT, source_context=source_context,
    ) is None


@pytest.mark.parametrize("change", [
    ("nửa đầu năm 2025", "nửa đầu năm 2024"),
    ("nửa đầu năm 2025", "nửa cuối năm 2025"),
    ("nửa đầu năm 2025", "nửa đầu năm này"),
    ("nửa đầu năm 2025", "nửa đầu"),
    ("hàng tồn kho", "hàng tồn kho đó"),
    ("cơ sở nào", "cơ sở này là gì"),
    ("cơ sở nào", "cơ sở nào và giá trị bao nhiêu"),
    ("hàng tồn kho được xác định theo cơ sở nào", "không hỏi cơ sở ghi nhận hàng tồn kho"),
    ("Cho biết nguồn.", "Cho biết nguồn và lợi nhuận."),
])
def test_half_year_paraphrase_keeps_calendar_reference_and_quantity_guards(change, source_context):
    question = (
        "Trong BCTC riêng nửa đầu năm 2025 của HPG, "
        "hàng tồn kho được xác định theo cơ sở nào? Cho biết nguồn."
    )
    assert explicit_disclosure(
        question.replace(*change), DOCUMENT, source_context=source_context,
    ) is None


@pytest.mark.parametrize("period", [
    "năm 2025", "sáu tháng đầu năm 2025", "6 tháng 2025", "6 tháng đầu năm 2025",
    "tại 30/06/2025", "tại 30.06.2025", "tại 2025-06-30",
    "tại ngày 30 tháng 6 năm 2025",
])
def test_equivalent_literal_calendar_is_preserved(period, source_context):
    question = f"Phương pháp khấu hao theo báo cáo {period} là gì?"
    assert explicit_disclosure(question, DOCUMENT, source_context=source_context) == (
        "2025-06-30", "separate",
    )


@pytest.mark.parametrize("period", ["quý III/2025", "quý 3/2025", "quý ba năm 2025", "Q3/2025"])
def test_quarter_matches_whole_source_report_interval(period, source_context):
    source_context["report_period"]["value"].update(start="2025-07-01", end="2025-09-30")
    question = f"Phương pháp khấu hao theo báo cáo {period} là gì?"
    assert explicit_disclosure(question, DOCUMENT, source_context=source_context) == (
        "2025-09-30", "separate",
    )


@pytest.mark.parametrize("period", [
    "năm 2035", "năm 2024", "quý 3/2025", "quý II/2025", "quý IV/2025",
    "quý tư năm 2025", "quý IV", "quý V/2025", "quý 2",
    "9 tháng đầu năm 2025", "chín tháng đầu năm 2025", "6 tháng đầu năm 2024",
    "sáu tháng cuối năm 2025", "tháng 6/2025", "tháng 7/2025", "sáu tháng",
    "tại 31/12/2024", "tại 31/06/2025", "tại 01/01/2025", "tại 30/06/2035",
    "tại 30.06", "tại 2025-09-30", "tại ngày 30 tháng 9 năm 2025",
    "năm hai nghìn không trăm ba mươi lăm",
])
def test_explicit_other_or_unresolved_calendar_stays_with_interpreter(period, source_context):
    question = f"Phương pháp khấu hao theo báo cáo {period} là gì?"
    assert explicit_disclosure(question, DOCUMENT, source_context=source_context) is None


@pytest.mark.parametrize("question", [
    "Lợi nhuận HPG kỳ này bao nhiêu?",
    "Theo chính sách kế toán, giá trị hàng tồn kho là bao nhiêu?",
    "Chính sách hàng tồn kho là gì và lợi nhuận năm 2025 ra sao?",
    "Theo thuyết minh, tiền và các khoản tương đương tiền gồm những gì, mỗi khoản bao nhiêu?",
    "Nguyên tắc ghi nhận hàng tồn kho là gì và tỷ lệ trích lập bao nhiêu?",
    "Chính sách hàng tồn kho là gì và giá cổ phiếu HPG hôm nay ra sao?",
    "Tính hàng tồn kho trừ nợ phải trả theo chính sách kế toán.",
    "So sánh chính sách hàng tồn kho trong báo cáo.",
    "Không hỏi chính sách hàng tồn kho, hỏi số dư.",
    "Không hỏi phương pháp khấu hao, chỉ dẫn nguồn.",
    "Phương pháp khấu hao này là gì?",
    "Theo báo cáo đó, phương pháp khấu hao là gì?",
    "Hàng tồn kho đó được ghi nhận theo nguyên tắc nào?",
    "Phương pháp khấu hao như đã hỏi là gì?",
    "Còn phương pháp khấu hao theo báo cáo là gì?",
    "Chính sách hàng tồn kho kỳ trước là gì?",
    "Phương pháp khấu hao theo báo cáo mới nhất là gì?",
    "Phương pháp khấu hao là gì? Lợi nhuận bao nhiêu?",
    "Phương pháp khấu hao là gì? Dẫn nguồn. Còn hàng tồn kho?",
    "Phương pháp khấu hao là gì; còn nguyên tắc hàng tồn kho?",
    "Nguyên tắc ghi nhận là gì?",
    "Các khoản tiền gồm những gì?",
    "Chính sách hàng tồn kho HPG và ACB là gì?",
    "Chính sách hàng tồn kho SAWACO là gì?",
    "Phương pháp khấu hao theo báo cáo hợp nhất là gì?",
    "Phương pháp khấu hao theo báo cáo riêng và hợp nhất là gì?",
])
def test_context_does_not_waive_quantity_reference_scope_or_mixed_guards(question, source_context):
    assert explicit_disclosure(question, DOCUMENT, source_context=source_context) is None


@pytest.mark.parametrize("change", [
    "no_period", "no_value", "no_start", "invalid_end", "inverted_period", "no_witness",
    "noncanonical_witness", "wrong_page", "no_source_id", "no_quote", "ambiguous_scope",
    "unknown_scope", "no_scope",
])
def test_context_requires_complete_cover_provenance_and_one_scope(change, source_context):
    period = source_context["report_period"]
    witness = period["witnesses"][0]
    if change == "no_period":
        source_context.pop("report_period")
    elif change == "no_value":
        period.pop("value")
    elif change == "no_start":
        period["value"].pop("start")
    elif change == "invalid_end":
        period["value"]["end"] = "2025-06-31"
    elif change == "inverted_period":
        period["value"]["start"] = "2026-01-01"
    elif change == "no_witness":
        period["witnesses"] = []
    elif change == "noncanonical_witness":
        witness["kind"] = "MODEL_PROPOSAL"
    elif change == "wrong_page":
        witness["page"] = 2
    elif change == "no_source_id":
        witness.pop("source_unit_id")
    elif change == "no_quote":
        witness.pop("exact_quote")
    elif change == "ambiguous_scope":
        source_context["scope"] = ["separate", "consolidated"]
    elif change == "unknown_scope":
        source_context["scope"] = "unknown"
    else:
        source_context.pop("scope")
    question = "Phương pháp khấu hao theo báo cáo là gì?"
    assert explicit_disclosure(question, DOCUMENT, source_context=source_context) is None


def test_explicit_canonical_behavior_does_not_depend_on_optional_context():
    assert explicit_disclosure(QUESTION, DOCUMENT, source_context={}) == (
        "2025-06-30", "separate",
    )
