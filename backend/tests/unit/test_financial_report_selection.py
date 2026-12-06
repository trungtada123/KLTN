from datetime import date

import pytest
from app.integrations.financial_report_selection import (
    catalog_report_scope,
    filter_requested_report_editions,
    requested_edition_dates,
    select_report,
)


@pytest.mark.parametrize("requested", ["riêng", "công ty mẹ"])
def test_parent_metadata_remains_selectable_through_existing_nonconsolidated_query_scope(requested):
    report = dict(document_id="parent", ticker="FPT", status="ready",
                  period="Báo cáo công ty mẹ quý 1 2025", report_scope="parent")
    assert catalog_report_scope(report["period"], report["report_scope"]) == "separate"
    assert select_report([report], f"Theo BCTC {requested} quý 1/2025 của FPT", None) == (
        "parent", False, None,
    )


def test_explicit_full_year_does_not_use_a_quarterly_report():
    question = (
        "Theo báo cáo tài chính hợp nhất cả năm 2025 của FPT, "
        "doanh thu thuần cả năm 2025 là bao nhiêu?"
    )
    interim = {"ticker": "FPT", "period": "Báo cáo hợp nhất quý 3 2026"}
    annual = {"ticker": "FPT", "period": "Báo cáo hợp nhất năm 2025"}
    assert filter_requested_report_editions([interim], question) == []
    assert filter_requested_report_editions([interim, annual], question) == [annual]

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
        ("Xem báo cáo riêng SAWACO Q3/2025, cho biết báo cáo lập theo cách nào.", None, ("sawaco", False, None)),
        ("Xem báo cáo riêng SAWACO Q2/2025, cho biết báo cáo lập theo cách nào.", None, (None, False, EDITION)),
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


def test_balance_sheet_title_can_select_an_explicit_report_edition():
    docs = [
        dict(document_id=doc, ticker="TCB", period=period, status="ready")
        for doc, period in (
            ("annual", "Báo cáo hợp nhất năm 2025"),
            ("quarter", "Báo cáo hợp nhất quý 2 2025"),
            ("reviewed", "Báo cáo hợp nhất 6 tháng 2025"),
        )
    ]
    question = (
        "Theo báo cáo tình hình tài chính hợp nhất TCB quý II năm 2025, "
        "tổng tài sản tại ngày 30/06/2025 là bao nhiêu triệu đồng?"
    )
    assert select_report(docs, question, None) == ("quarter", False, None)
    assert select_report(docs, question.replace("quý II năm", "6 tháng"), None) == (
        "reviewed", False, None,
    )
    assert select_report(docs, question.replace("quý II năm", "năm"), None) == (
        "annual", False, None,
    )


def test_nine_month_question_can_find_q3_filing_with_proven_september_close():
    quarter = dict(
        document_id="quarter", ticker="AAA", period="Báo cáo tổng hợp quý III 2026",
        period_end="2026-09-30", status="ready",
    )
    question = "Bản báo cáo 9 tháng 2026 của AAA có tính bên dạy lái xe không?"
    assert filter_requested_report_editions([quarter], question) == [quarter]
    assert select_report([quarter], question, None) == ("quarter", False, None)
    assert requested_edition_dates(quarter, question) == (date(2026, 1, 1), date(2026, 9, 30))
    assert requested_edition_dates(quarter, "Theo BCTC quý III 2026 của AAA?") == (
        date(2026, 7, 1), date(2026, 9, 30),
    )
    edition = {**quarter, "document_id": "cumulative", "period": "Báo cáo tổng hợp 9 tháng 2026"}
    assert filter_requested_report_editions([quarter, edition], question) == [edition]
    assert select_report([quarter, edition], question, None) == ("cumulative", False, None)
    assert not filter_requested_report_editions(
        [{**quarter, "period_end": "2026-06-30"}], question,
    )
    assert not filter_requested_report_editions([quarter], question.replace("9 tháng", "9 tháng đã soát xét"))
    assert not filter_requested_report_editions([quarter], question.replace("9 tháng", "hợp nhất 9 tháng"))


def test_confirmed_end_limits_latest_choice_to_matching_period_and_scope():
    docs = [
        dict(document_id=doc, ticker="TCB", period=period, period_end=day, status="ready")
        for doc, period, day in (
            ("annual", "Báo cáo hợp nhất năm 2025", "2025-12-31"),
            ("quarter", "Báo cáo hợp nhất quý 4 2025", "2025-12-31"),
            ("newer", "Báo cáo hợp nhất quý 1 2026", "2026-03-31"),
            ("separate", "Báo cáo riêng năm 2025", "2025-12-31"),
        )
    ]
    question = "Tổng tài sản hợp nhất TCB"
    close = date(2025, 12, 31)
    assert select_report(docs, question, None, report_end=close) == (None, False, EDITION_CHOICE)
    assert select_report(docs, question, None, report_end=close, prefer_latest=True) == (
        "annual", False, None,
    )
    assert select_report(docs, question, None, report_end=date(2027, 3, 31)) == (
        None, False, EDITION,
    )


@pytest.mark.parametrize(
    "title",
    [
        "Báo cáo hợp nhất bán niên năm 2025 (đã soát xét)",
        "Báo cáo hợp nhất 6 tháng đầu năm 2025 — đã soát xét",
        "Báo cáo tài chính bán niên hợp nhất đã được soát xét năm 2025",
    ],
)
def test_explicit_reviewed_semiannual_requires_that_edition_and_assurance(title):
    docs = [
        dict(document_id=doc, ticker="TCB", period=period, status="ready")
        for doc, period in (
            ("annual", "Báo cáo hợp nhất năm 2025"),
            ("quarter", "Báo cáo hợp nhất quý 2 2025"),
            ("unqualified", "Báo cáo hợp nhất 6 tháng 2025"),
            ("separate", "Báo cáo riêng bán niên đã soát xét năm 2025"),
        )
    ]
    question = (
        "Chỉ dùng báo cáo tài chính hợp nhất bán niên đã soát xét năm 2025 của TCB. "
        "Tổng tài sản tại 30/06/2025 là bao nhiêu triệu đồng?"
    )
    reviewed = {**docs[0], "document_id": "reviewed", "period": title}
    assert filter_requested_report_editions(docs, question) == []
    assert select_report(docs, question, None) == (None, False, EDITION)
    assert filter_requested_report_editions([*docs, reviewed], question) == [reviewed]
    assert select_report([*docs, reviewed], question, None) == ("reviewed", False, None)
    annual_question = "Theo BCTC hợp nhất năm 2025 của TCB, xem tổng tài sản tại 31/12/2024."
    assert filter_requested_report_editions([*docs, reviewed], annual_question) == [docs[0]]
    assert filter_requested_report_editions(docs, f"{question} Còn HPG thì sao?") is None
    assert filter_requested_report_editions(docs, "Xem tổng tài sản TCB sáu tháng 2025.") is None


def test_explicit_interim_date_only_uses_the_requested_edition_and_scope():
    docs = [
        dict(document_id=doc, ticker="AAA", period=period, status="ready")
        for doc, period in (
            ("quarter", "Báo cáo hợp nhất quý 3 2026"),
            ("separate", "Báo cáo riêng bán niên 2026"),
        )
    ]
    question = "Theo đúng báo cáo hợp nhất giữa niên độ của AAA tại 30/06/2026, hàng tồn kho bao nhiêu?"
    assert filter_requested_report_editions(docs, question) == []
    interim = {**docs[0], "document_id": "interim", "period": "Báo cáo hợp nhất 6 tháng 2026"}
    assert filter_requested_report_editions([*docs, interim], question) == [interim]
