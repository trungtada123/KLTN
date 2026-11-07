import pytest
from app.integrations.financial_report_selection import select_report

DOCS = [
    dict(document_id=doc, ticker=doc.upper(), period=period, status="ready")
    for doc, period in (
        ("acb", "Báo cáo riêng 6 tháng 2025"),
        ("hpg", "Báo cáo công ty mẹ 6 tháng 2025"),
        ("sawaco", "Báo cáo riêng Quý 3/2025"),
    )
]
CHOICE = "FINANCIAL_REPORT_DOCUMENT_CHOICE_REQUIRED"
EDITION = "FINANCIAL_REPORT_EDITION_NOT_AVAILABLE"
MULTI = "FINANCIAL_REPORT_MULTI_COMPANY"
UNKNOWN = "FINANCIAL_REPORT_COMPANY_NOT_REGISTERED"
EDITION_CHOICE = "FINANCIAL_REPORT_EDITION_CHOICE_REQUIRED"


@pytest.mark.parametrize(
    ("question", "previous", "expected"),
    [
        ("Lợi nhuận trước thuế của hoa phat là bao nhiêu VND?", None, ("hpg", False, None)),
        ("Tổng tài sản Ngân hàng Thương mại Cổ phần Á Châu?", None, ("acb", False, None)),
        ("Theo BCTC riêng của SAWACO, tổng tài sản là bao nhiêu?", None, ("sawaco", False, None)),
        ("Theo BCTC riêng quý III năm 2025 của Cấp nước Sài Gòn?", None, ("sawaco", False, None)),
        ("Số đầu kỳ 31.12.2024 của ACB?", None, ("acb", False, None)),
        ("Tổng tài sản HPG so với số đầu kỳ?", None, ("hpg", False, None)),
        ("Tổng tài sản ACB? Đừng dùng FPT.", None, ("acb", False, None)),
        ("Tổng tài sản HPG, không dùng BCTC riêng.", None, (None, False, EDITION)),
        (
            "Trong bảng rủi ro tiền tệ của BCTC riêng ACB, hỏi cột Tổng cộng "
            "ngày 30/06/2025, không phải riêng cột USD.",
            None,
            ("acb", False, None),
        ),
        ("Lợi nhuận HPG theo BCTC hợp nhất?", "hpg", (None, False, EDITION)),
        ("Tổng tài sản theo BCTC HPG 6 tháng 2024?", None, (None, False, EDITION)),
        ("ACB và HPG có doanh thu bao nhiêu?", None, (None, False, MULTI)),
        ("Lợi nhuận ACB so với Vinamilk?", None, (None, False, MULTI)),
        ("Lợi nhuận HPG so với FPT?", None, (None, False, MULTI)),
        ("Tổng tài sản HPG và VNM?", None, (None, False, MULTI)),
        ("TONG TAI SAN BCTC?", None, (None, False, CHOICE)),
        ("Tổng tài sản FPT?", "hpg", (None, False, UNKNOWN)),
        ("Tổng tài sản của mã cổ phiếu vcb?", None, (None, False, UNKNOWN)),
        ("Tổng tài sản là bao nhiêu?\nvcb", None, (None, False, UNKNOWN)),
        ("Còn của Vinamilk?", "hpg", (None, False, CHOICE)),
        ("Còn số đầu kỳ của Vinamilk?", "hpg", (None, False, CHOICE)),
        ("Còn số đầu kỳ?", "hpg", ("hpg", True, None)),
        ("Còn số đầu kỳ?", None, (None, False, CHOICE)),
        ("Còn ACB thì sao?", "hpg", ("acb", False, None)),
        ("Tổng tài sản là bao nhiêu?", "hpg", (None, False, CHOICE)),
    ],
)
def test_selects_only_a_supported_company_and_edition(question, previous, expected):
    assert select_report(DOCS, question, previous) == expected


def test_second_edition_requires_a_distinguishing_period_or_scope():
    older = dict(
        document_id="hpg24", ticker="HPG", period="Báo cáo công ty mẹ 6 tháng 2024", status="ready"
    )
    docs = [*DOCS, older]
    assert select_report(docs, "Lợi nhuận trước thuế HPG?", None) == (None, False, EDITION_CHOICE)
    assert select_report(docs, "Lợi nhuận trước thuế HPG?\nBáo cáo 6 tháng 2025", None) == (
        "hpg", False, None
    )
    assert select_report(docs, "Lợi nhuận theo BCTC HPG 6 tháng 2024?", None) == (
        "hpg24",
        False,
        None,
    )
    assert select_report([*DOCS, {**older, "status": "pending_parse"}], "Lợi nhuận HPG?", None) == (
        "hpg", False, None
    )


def test_published_company_name_can_select_a_new_report():
    report = dict(
        document_id="shs_report", ticker="SHS", period="Báo cáo 6 tháng 2025", status="ready",
        company_name="Công ty Cổ phần Chứng khoán Sài Gòn - Hà Nội",
    )
    question = "Tổng tài sản Công ty Cổ phần Chứng khoán Sài Gòn - Hà Nội?"
    assert select_report([*DOCS, report], question, None) == ("shs_report", False, None)
