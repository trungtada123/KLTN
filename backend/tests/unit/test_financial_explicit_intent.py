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
