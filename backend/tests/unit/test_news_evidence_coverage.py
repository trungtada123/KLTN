from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.evidence_coverage import (
    coverage_requirements,
    matching_news_answer_targets,
)
from app.contexts.news.application.service import _select_quotes
from app.contexts.news.domain.models import NewsDocument, NewsQuery


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (
            "Mức cổ tức tiền mặt đã phê duyệt là bao nhiêu và dự kiến trả vào ngày nào?",
            ("dividend_amount", "payment_date"),
        ),
        (
            "Cổ tức tiền mặt chốt quyền ngày nào, và công ty đã trả chưa?",
            ("record_date", "actual_payment"),
        ),
        (
            "Dự án dự kiến hoàn thành khi nào?",
            ("planned_milestone",),
        ),
        (
            "Dự án đã đưa lò nào vào vận hành, khi nào hoàn thành toàn bộ dự án?",
            ("observed_milestone", "operating_milestone"),
        ),
        (
            "Dự án mở rộng nhà máy đi từ bước chuẩn bị đến hoàn thành đồng bộ thế nào?",
            ("planned_milestone", "observed_milestone"),
        ),
        (
            "Theo kho tin, Hòa Phát từng dự kiến hoàn thành Dung Quất 2 khi nào? "
            "Sau đó có công bố xác nhận hoàn thành chưa?",
            ("planned_milestone", "observed_milestone"),
        ),
        (
            "Lịch chi trả cổ tức tiền mặt là ngày nào, và cổ đông thực tế đã nhận tiền chưa?",
            ("payment_date", "actual_payment"),
        ),
        ("Có tin gì mới về doanh nghiệp này?", ()),
    ],
)
def test_evidence_requirements_follow_requested_items(question, expected):
    assert coverage_requirements(question) == expected


def test_final_dividend_form_uses_the_resolution_instead_of_the_preliminary_proposal():
    question = "Cổ tức năm 2024 trả bằng tiền mặt hay cổ phiếu, tỷ lệ cuối cùng bao nhiêu?"
    requirements = coverage_requirements(question)
    draft = "Tài liệu họp dự kiến trả cổ tức năm 2024 bằng 5% tiền mặt và 15% cổ phiếu."
    final = "Theo nghị quyết, công ty trả cổ tức năm 2024 bằng cổ phiếu với tỷ lệ 20%."
    assert requirements == ("dividend_amount",)
    assert not matching_news_answer_targets(requirements, draft, question=question)
    assert matching_news_answer_targets(requirements, final, question=question) == set(requirements)


def test_private_placement_par_price_does_not_satisfy_offering_price():
    question = "Giá chào bán cổ phiếu riêng lẻ là bao nhiêu?"
    requirements = coverage_requirements(question)
    title = "Ngân hàng công bố kế hoạch chào bán riêng lẻ 120 triệu cổ phiếu"
    assert requirements == ("placement_price",)
    assert not matching_news_answer_targets(
        requirements, "Mệnh giá mỗi cổ phiếu là 10.000 đồng/cổ phiếu.", context=title,
    )
    assert matching_news_answer_targets(
        requirements, "Giá chào bán dự kiến là 15.500 đồng/cổ phiếu.", context=title,
    ) == {"placement_price"}


@pytest.mark.parametrize(
    ("question", "quote", "title", "expected"),
    [
        (
            "Cổ tức tiền mặt dự kiến trả ngày nào?",
            "Ngày thanh toán cổ tức là 22/10/2025.",
            "Doanh nghiệp chuẩn bị trả cổ tức bằng tiền mặt",
            {"payment_date"},
        ),
        (
            "Cổ tức tiền mặt dự kiến trả ngày nào?",
            "Ngày đăng ký cuối cùng để thực hiện quyền là 1/10/2025.",
            "Doanh nghiệp chuẩn bị trả cổ tức bằng tiền mặt",
            set(),
        ),
        (
            "Cổ tức tiền mặt dự kiến trả ngày nào?",
            "Công ty dự kiến chi trả cổ tức tiền mặt trong quý 2/2025.",
            "",
            set(),
        ),
        (
            "Cổ tức tiền mặt dự kiến trả khi nào?",
            "Công ty dự kiến chi trả cổ tức tiền mặt trong quý 2/2025.",
            "",
            {"payment_date"},
        ),
        (
            "Cổ tức tiền mặt đã trả chưa?",
            "Ngày thanh toán cổ tức là 22/10/2025.",
            "Doanh nghiệp chuẩn bị trả cổ tức bằng tiền mặt",
            set(),
        ),
        (
            "Cổ tức tiền mặt đã trả chưa?",
            "Công ty đã trả cổ tức bằng tiền mặt ngày 22/10/2025.",
            "",
            {"actual_payment"},
        ),
        (
            "Đại hội chốt mức cổ tức tiền mặt bao nhiêu?",
            "Công ty duy trì chính sách chi trả cổ tức tiền mặt, tỷ lệ an toàn vốn đạt 14%.",
            "",
            set(),
        ),
        (
            "Đại hội chốt mức cổ tức tiền mặt bao nhiêu?",
            "Các cổ đông đã phê duyệt mức cổ tức tiền mặt 1.000 đồng/cổ phiếu.",
            "",
            {"dividend_amount"},
        ),
        (
            "Toàn bộ dự án đã hoàn thành khi nào?",
            "Đến tháng 9/2025, các lò cao của dự án đi vào vận hành, "
            "đánh dấu việc hoàn thành đồng bộ dự án.",
            "",
            {"observed_milestone"},
        ),
        (
            "Toàn bộ dự án đã hoàn thành khi nào?",
            "Tháng 8/2025, lò cao của dự án chính thức vận hành, "
            "tiến tới hoàn thành toàn bộ dự án tháng 9/2025.",
            "",
            set(),
        ),
        (
            "Dự án đã đưa lò nào vào vận hành, khi nào hoàn thành toàn bộ dự án?",
            "Ngày 5/8/2025, lò thổi oxy và lò tinh luyện của dự án đã chính thức vận hành.",
            "",
            {"operating_milestone"},
        ),
    ],
)
def test_requested_evidence_matches_source_statement(question, quote, title, expected):
    assert matching_news_answer_targets(
        coverage_requirements(question), quote, context=title, question=question,
    ) == expected


def test_date_answer_wins_over_company_policy_and_record_date():
    question = "Ngân hàng dự kiến trả cổ tức tiền mặt vào ngày nào năm 2025?"
    date = "Ngày thanh toán cổ tức là 22/10/2025."
    now = datetime(2026, 11, 13, tzinfo=UTC)
    document = NewsDocument(
        id="payout", source_id="fixture", source_name="Publisher", source_type="media",
        canonical_url="https://example.test/payout",
        title="Ngân hàng Ví Dụ chuẩn bị trả cổ tức bằng tiền mặt",
        text=(
            "Ngân hàng Ví Dụ nói chính sách chi trả cổ tức từ nguồn lợi nhuận giữ lại "
            "trong khi vẫn tiếp tục duy trì tốc độ tăng trưởng kinh doanh cao. "
            "Ngày đăng ký cuối cùng để thực hiện quyền là 1/10/2025. "
            + date
        ),
        published_at=now - timedelta(days=1),
        first_seen_at=now, ingested_at=now, available_at=now,
    )
    query = NewsQuery(
        question=question, as_of=now, window_start=now - timedelta(days=7), window_end=now,
        tickers=["AAA"], keywords=["cổ tức", "tiền mặt"],
    )
    start, end, quote = _select_quotes(document, query, limit=1)[0]
    assert document.text[start:end] == quote == date
