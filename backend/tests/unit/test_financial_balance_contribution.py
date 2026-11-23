from datetime import date

import pytest

from app.integrations.financial_balance_contribution import (
    balance_contribution_intent,
    evaluate_balance_contribution,
)

DEBT_QUESTION = (
    "Cuối quý III/2026, nợ của cả nhóm FPT giảm nhiều so với đầu năm. Chủ yếu là do nợ ngắn hạn hay dài hạn? "
    "Tính mức thay đổi của từng khoản rồi kiểm xem cộng lại có ra đúng mức thay đổi của tổng nợ không."
)
SECURITIES_QUESTION = (
    "Từ đầu năm đến cuối tháng 6/2025, cộng tài sản tài chính FVTPL với các khoản cho vay của SHS thì tổng tăng bao nhiêu? "
    "Khoản nào đóng góp nhiều hơn, và chiếm khoảng bao nhiêu phần trăm mức tăng?"
)


@pytest.mark.parametrize(("question", "formula", "current"), [
    (DEBT_QUESTION, "reconcile_component_changes", date(2026, 9, 30)),
    (SECURITIES_QUESTION, "change_contribution", date(2025, 6, 30)),
    (DEBT_QUESTION.replace("FPT", "VNM").replace("III/2026", "2 năm 2024"),
     "reconcile_component_changes", date(2024, 6, 30)),
])
def test_binds_decomposition_to_explicit_question_not_issuer(question, formula, current):
    result = balance_contribution_intent(question)
    assert result[0] == formula and result[2] == current


@pytest.mark.parametrize("question", [
    DEBT_QUESTION.replace("đầu năm", "cùng kỳ năm trước"),
    DEBT_QUESTION + " Tìm thêm Tin tức.",
    DEBT_QUESTION.replace("cộng lại", "chia ra"),
    DEBT_QUESTION.replace("đầu năm", "đầu năm 2023"),
    SECURITIES_QUESTION.replace("các khoản cho vay", "các khoản cho vay khách hàng"),
    SECURITIES_QUESTION.replace("mức tăng", "tổng tài sản"),
])
def test_declines_requests_with_other_period_components_or_denominator(question):
    assert balance_contribution_intent(question) is None


def _proofs(metrics, amounts, *, current="2026-09-30", prior="2025-12-31", scope="consolidated"):
    return [
        {
            "label": metric, "value": str(amounts[2 * index + offset]), "day": day,
            "unit": "vnd", "scope": scope, "ticker": "ZZZ", "document_id": "report-zzz",
            "document_sha256": "test-pdf-hash", "source_id": f"cell-{2 * index + offset}",
            "heading": "Bảng cân đối kế toán hợp nhất",
        }
        for index, metric in enumerate(metrics)
        for offset, day in enumerate((current, prior))
    ]


def test_debt_decomposition_compares_changes_to_independently_reported_total():
    formula = "reconcile_component_changes"
    metrics = ("I. Nợ ngắn hạn", "II. Nợ dài hạn", "C. NỢ PHẢI TRẢ")
    rows = _proofs(metrics, [27787111795138, 41524928721230, 3502999583324, 2869022165856,
                             31290111378462, 44393950887086])
    answer, detail = evaluate_balance_contribution(formula, rows)
    assert detail["reported_change"] == "-13103839508624"
    assert detail["component_changes"] == {"Nợ ngắn hạn": "-13737816926092", "Nợ dài hạn": "633977417468"}
    assert detail["reconciled"]
    text = " ".join(answer)
    assert "Nợ ngắn hạn đóng góp chính" in text and text.count("13.103.839.508.624") == 1

    rows[4]["value"] = "31290111378400"
    answer, detail = evaluate_balance_contribution(formula, rows)
    assert not detail["reconciled"]
    assert "lệch nhau 62 đồng" in " ".join(answer)


def test_contribution_has_exact_percentage_and_reported_opening_column():
    metrics = ("Các tài sản tài chính ghi nhận thông qua lãi/lỗ (FVTPL)", "Các khoản cho vay")
    rows = _proofs(metrics, [9174301509441, 8144359839930, 6268370022539, 4186915656373],
                   current="2025-06-30", prior="2025-01-01", scope=None)
    answers, detail = evaluate_balance_contribution("change_contribution", rows)
    assert detail["value"] == "3111396035677"
    assert detail["larger_component"] == "Các khoản cho vay"
    assert "66,90% mức tăng ròng" in " ".join(answers)


@pytest.mark.parametrize(("field", "value"), [
    ("unit", "percent"), ("label", "Cho vay khách hàng"), ("document_id", "other-report"),
    ("day", "2025-03-31"), ("source_id", "cell-1"), ("period_start", "2025-01-01"),
    ("heading", "Báo cáo lưu chuyển tiền tệ"),
])
def test_incomplete_or_incompatible_proofs_cannot_certify_contribution(field, value):
    rows = _proofs(("Tài sản tài chính FVTPL", "Các khoản cho vay"), [100, 90, 100, 80])
    rows[2][field] = value
    assert evaluate_balance_contribution("change_contribution", rows) is None


def test_zero_net_change_has_no_contribution_percentage():
    rows = _proofs(("Tài sản tài chính FVTPL", "Các khoản cho vay"), [100, 90, 70, 80])
    answers, detail = evaluate_balance_contribution("change_contribution", rows)
    assert "không xác định" in " ".join(answers)
    assert "contribution_percent" not in detail
