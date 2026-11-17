from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from app.contexts.news.application.evidence_coverage import (
    coverage_requirements,
    matching_news_answer_targets,
)
from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.application.service import NewsService, _select_quotes
from app.contexts.news.domain.models import NewsDocument, NewsQuery
from app.contexts.query.application.news_synthesis import synthesize_news_result


def test_merger_reason_requires_an_explanation_in_the_relevant_passage():
    question = "Sao doanh nghiệp lại muốn sáp nhập thêm đơn vị thành viên vậy?"
    requirements = coverage_requirements(question)
    assert requirements == ("merger_reason",)
    assert not matching_news_answer_targets(
        requirements, "Công ty đang xem xét phương án sáp nhập trong năm nay.", question=question,
    )
    assert matching_news_answer_targets(
        requirements, "Cơ hội nhiều nhưng không đủ năng lực triển khai hết.",
        context="Công ty đề xuất sáp nhập thêm đơn vị", question=question,
    ) == frozenset(requirements)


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
        (
            "Cổ tức năm 2025 của FPT lúc đầu có phần tiền mặt, cuối cùng đổi sang gì?",
            ("dividend_original_plan", "dividend_revision"),
        ),
        ("Có tin gì mới về doanh nghiệp này?", ()),
    ],
)
def test_evidence_requirements_follow_requested_items(question, expected):
    assert coverage_requirements(question) == expected


def test_dividend_share_trading_date_does_not_inherit_payment_date():
    question = "Cổ tức năm 2024, mấy cổ nhận thêm bắt đầu được mua bán ngày nào?"
    requirements = coverage_requirements(question)
    title = "Thông báo ngày giao dịch cổ phiếu phát hành trả cổ tức năm 2024"
    assert requirements == ("dividend_trading_date",)
    assert matching_news_answer_targets(
        requirements, "Ngày giao dịch của chứng khoán thay đổi niêm yết: 31/7/2025",
        context=title, question=question,
    ) == {"dividend_trading_date"}
    for unrelated_date in (
        "Ngày thay đổi niêm yết có hiệu lực: 22/07/2025",
        "Ngày thanh toán cổ tức là 22/07/2025",
    ):
        assert not matching_news_answer_targets(
            requirements, unrelated_date, context=title, question=question,
        )


@pytest.mark.parametrize(("amount", "matches_current"), [("4.350", False), ("2500", True)])
def test_dividend_installment_can_distinguish_a_numeric_hint_from_the_actual_amount(amount, matches_current):
    question = (
        "Đợt trả cổ tức cuối tháng 11, mỗi cổ được mấy đồng, hẹn ngày nào? "
        f"Có chỗ ghi {amount} đồng, số đó có phải của đợt này không?"
    )
    requirements = coverage_requirements(question)
    assert requirements == ("dividend_amount", "dividend_quoted_amount", "payment_date")
    assert matching_news_answer_targets(
        requirements, "Công ty đã thông qua tạm ứng cổ tức đợt đầu năm 2026 ở mức 2.500 đồng/cổ phiếu.",
        question=question,
    ) == ({"dividend_amount", "dividend_quoted_amount"} if matches_current else {"dividend_amount"})
    assert matching_news_answer_targets(
        requirements, "Tổng cộng cổ tức tiền mặt năm 2025 là 4.350 đồng/cổ phiếu.",
        question=question,
    ) == (set() if matches_current else {"dividend_quoted_amount"})


def test_corporate_event_amount_slots_distinguish_one_sourced_state_from_another():
    ownership = "Sau khi giao dịch, bên mua nắm gián tiếp bao nhiêu phần trăm? Đã đạt mức 65% chưa?"
    realized = "Bên mua đã gián tiếp nắm giữ 46,82% vốn sau giao dịch."
    assumed = "Nếu thành công, tỷ lệ sở hữu của họ sẽ đạt 65,01%."
    assert matching_news_answer_targets(coverage_requirements(ownership), realized, question=ownership) == {
        "ownership_actual"
    }
    assert matching_news_answer_targets(coverage_requirements(ownership), assumed, question=ownership) == {
        "ownership_conditional"
    }
    target = "Kế hoạch lãi sau thuế điều chỉnh tăng từ bao nhiêu lên bao nhiêu?"
    assert not matching_news_answer_targets(
        coverage_requirements(target),
        "Lợi nhuận sau thuế ghi nhận 700 tỷ đồng, vượt kế hoạch ban đầu là 550 tỷ đồng.",
        question=target,
    )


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


def _dividend_revision_articles(as_of):
    rows = [
        ("plan", "Dự kiến cổ tức năm 2025 của FPT",
         "FPT dự kiến chia cổ tức năm 2025 với 5% tiền mặt và 10% cổ phiếu."),
        ("revision", "Phương án cổ tức năm 2025 của FPT",
         "Theo nghị quyết điều chỉnh, FPT sẽ trả cổ tức năm 2025 bằng 15% cổ phiếu."),
        ("notice", "Ngày giao dịch cổ phiếu phát hành để trả cổ tức năm 2025 của FPT",
         "FPT công bố cổ phiếu phát hành trả cổ tức năm 2025. "
         "Số lượng chứng khoán sau niêm yết: 100.000.000 - Ngày giao dịch: 20/10/2026"),
    ]
    articles = []
    for index, (key, title, text) in enumerate(rows):
        published = as_of - timedelta(days=30 - index * 10)
        articles.append(NewsDocument(
            id=key, source_id="fixture", source_name="Publisher", source_type="media",
            canonical_url=f"https://example.test/{key}", title=title, text=text,
            published_at=published, first_seen_at=published, ingested_at=published,
            available_at=published, tickers=["FPT"], event_id="test-fpt-2025-dividend",
        ))
    return articles


@pytest.mark.asyncio
@pytest.mark.parametrize("model_enabled", [True, False])
@pytest.mark.parametrize("amendment_available", [True, False])
async def test_dividend_revision_answers_with_exact_same_event_milestones(
    model_enabled, amendment_available,
):
    as_of = datetime(2026, 11, 13, tzinfo=UTC)
    question = "Cổ tức năm 2025 của FPT lúc đầu có phần tiền mặt, cuối cùng đổi sang gì?"
    plan, revision, notice = _dividend_revision_articles(as_of)
    documents = [plan, revision, notice] if amendment_available else [plan, notice]
    query = plan_news_query(question, context_as_of=as_of, mode="snapshot")
    result = NewsService().answer(query, documents)
    gateway = Mock()
    gateway.enabled.return_value = model_enabled
    gateway.synthesize_news = AsyncMock()
    final = await synthesize_news_result(question, result, gateway, user_id="test")

    assert plan.text in final["answer"]
    assert "Ngày giao dịch: 20/10/2026" in final["answer"]
    assert "100.000.000" not in final["answer"]
    assert f"<{plan.canonical_url}>" in final["answer"]
    assert f"<{notice.canonical_url}>" in final["answer"]
    if amendment_available:
        assert final["status"] == "success"
        assert revision.text in final["answer"]
        assert final["answer"].index(plan.text) < final["answer"].index(revision.text)
        assert f"<{revision.canonical_url}>" in final["answer"]
    else:
        assert final["status"] == "partial"
        assert "news_answer_coverage_incomplete" in final["warnings"]
        assert "Kết quả xem xét lại phương án cổ tức** — Chưa tìm được" in final["answer"]
        assert revision.text not in final["answer"]
    for claim in final["claims"]:
        for evidence in claim["evidence"]:
            source = next(doc for doc in documents if doc.id == evidence["source_document_id"])
            assert source.text[evidence["char_start"]:evidence["char_end"]] == evidence["quote"]
    gateway.synthesize_news.assert_not_awaited()


def test_proposed_revision_and_other_year_cannot_prove_a_decision():
    question = "FPT đổi phương án cổ tức năm 2025 ra sao?"
    requirements = coverage_requirements(question)
    assert not matching_news_answer_targets(
        requirements,
        "HĐQT FPT đề xuất điều chỉnh cổ tức năm 2025 xuống 5% bằng cổ phiếu.",
        question=question,
    )
    assert not matching_news_answer_targets(
        requirements,
        "Theo nghị quyết điều chỉnh, FPT trả cổ tức năm 2024 bằng 10% cổ phiếu.",
        question=question,
    )


def test_different_event_does_not_complete_dividend_revision():
    as_of = datetime(2026, 11, 13, tzinfo=UTC)
    plan, revision, _ = _dividend_revision_articles(as_of)
    revision = revision.model_copy(update={"event_id": "other-fpt-dividend"})
    question = "FPT đổi phương án cổ tức năm 2025 ra sao?"
    query = plan_news_query(question, context_as_of=as_of, mode="snapshot")
    result = NewsService().answer(query, [plan, revision])
    assert result["status"] == "partial"
    assert sum(bool(claim_ids) for claim_ids in result["_news_answer_coverage"].values()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("question", "intro", "expected"),
    [
        (
            "FPT định thoái bao nhiêu phần trăm vốn của công ty con "
            "và điều kiện chuyển nhượng là gì?",
            "FPT công bố giao dịch thoái vốn tại công ty con. "
            "FPT dự kiến chuyển nhượng trong tháng 11. "
            "FPT vẫn tác nghiệp với các chi nhánh trong thời gian chờ. ",
            (
                "Họ dự kiến thoái 17,5% vốn tại doanh nghiệp.",
                "Điều kiện chuyển nhượng là tối thiểu 81% cổ đông thông qua.",
            ),
        ),
        (
            "Kết quả đợt bán phần mềm của FPT được bao nhiêu và lịch ra mắt mới là hôm nào?",
            "FPT dự kiến bán phần mềm cho nhiều doanh nghiệp. FPT chuẩn bị ra mắt tính năng mới. "
            "FPT trước đó giới thiệu phần mềm cho các đối tác.",
            (
                "Kết quả đợt bán phần mềm, họ thu về 725 triệu đồng.",
                "Công ty dời lịch ra mắt chính thức từ ngày 22/11/2026 sang ngày 03/12/2026.",
            ),
        ),
        (
            "FPT định bán bao nhiêu phần trăm vốn, giao dịch đã xong chưa?",
            "FPT đang sắp xếp lại danh mục đầu tư. FPT giải thích hoạt động kinh doanh định kỳ. "
            "FPT công bố kế hoạch bán vốn tại công ty con.",
            (
                "Họ dự kiến bán 17,5% vốn điều lệ.",
                "Giao dịch bán vốn vẫn chờ đại hội cổ đông phê duyệt.",
            ),
        ),
        (
            "Doanh thu dịch vụ của FPT quý 3 đạt bao nhiêu, khoản trả trước hạch toán vào đâu?",
            "FPT công bố tình hình dịch vụ quý 3. FPT dự kiến đạt doanh thu 200 tỷ đồng. "
            "FPT đang đầu tư mở rộng dịch vụ.",
            (
                "Kết quả quý 3, doanh thu dịch vụ đạt 181 tỷ đồng.",
                "Khoản trả trước được hạch toán vào doanh thu chưa thực hiện.",
            ),
        ),
        (
            "Kế hoạch lãi sau thuế của FPT được nâng từ bao nhiêu lên bao nhiêu?",
            "FPT điều chỉnh mục tiêu doanh thu từ 700 tỷ lên 950 tỷ đồng. "
            "Công ty mẹ FPT đặt mục tiêu doanh thu 630 tỷ và lợi nhuận sau thuế 120 tỷ đồng.",
            ("Lợi nhuận sau thuế dự kiến đạt 150 tỷ đồng, tăng từ mục tiêu cũ 90 tỷ đồng.",),
        ),
        (
            "FPT phân phối lại cổ phiếu bán được hết chưa, cả đợt thực bán bao nhiêu cổ?",
            "FPT mở đợt chào bán cổ phiếu. "
            "FPT dự kiến chào bán hơn 2 triệu cổ phiếu. "
            "Để xử lý phần còn lại, FPT đã phân phối lại 300.000 cổ phiếu.",
            (
                "Theo báo cáo kết quả mới nhất, toàn bộ 300.000 cổ phiếu này "
                "đã được phân phối thành công.",
                "Cụ thể, công ty đã phân phối 1.950.000 cổ phiếu với giá 15.000 đồng/cổ phiếu.",
            ),
        ),
    ],
)
async def test_general_details_prioritise_distinct_requested_passages(question, intro, expected):
    as_of = datetime(2026, 11, 13, tzinfo=UTC)
    query = plan_news_query(question, context_as_of=as_of, mode="snapshot")
    text = " ".join((intro.strip(), *expected))
    document = NewsDocument(
        id="fpt-test", source_id="fixture", source_name="Publisher", source_type="media",
        canonical_url="https://example.test/fpt-test", title="FPT cập nhật hoạt động công ty",
        text=text, published_at=as_of - timedelta(days=1),
        first_seen_at=as_of, ingested_at=as_of, available_at=as_of, tickers=["FPT"],
    )
    selected = _select_quotes(document, query)
    assert len(selected) <= 3
    assert all(quote in {span[2] for span in selected} for quote in expected)
    result = NewsService().answer(query, [document])
    final = await synthesize_news_result(question, result, None, user_id="test", allow_model=False)
    assert all(quote in final["answer"] for quote in expected)
    mandatory = set(final["_news_requested_detail_claim_ids"])
    assert set(expected) <= {
        claim["statement"] for claim in final["claims"] if claim["id"] in mandatory
    }


@pytest.mark.asyncio
async def test_short_article_context_keeps_current_appointment_after_old_lead():
    as_of = datetime(2026, 11, 13, tzinfo=UTC)
    question = "FPT mới đổi người điều hành, ai làm quyền tổng giám đốc từ hôm nào?"
    previous = "FPT từng bổ nhiệm ông Nguyễn Văn An làm tổng giám đốc hồi tháng 4."
    current = (
        "HĐQT miễn nhiệm ông An và bổ nhiệm bà Trần Minh làm quyền tổng giám đốc từ ngày 5/11."
    )
    text = " ".join([
        previous,
        "Doanh nghiệp giải thích quy trình điều hành và việc bàn giao các chức trách. " * 6,
        current,
        "Các bộ phận tiếp tục thực hiện công việc theo phân công hiện hành.",
    ])
    document = NewsDocument(
        id="fpt-current-appointment", source_id="fixture", source_name="Publisher",
        source_type="media", canonical_url="https://example.test/fpt-current-appointment",
        title="FPT thay người điều hành", text=text,
        published_at=as_of - timedelta(days=1),
        first_seen_at=as_of, ingested_at=as_of, available_at=as_of, tickers=["FPT"],
    )
    query = plan_news_query(question, context_as_of=as_of)
    result = NewsService().answer(query, [document])
    final = await synthesize_news_result(question, result, None, user_id="test", allow_model=False)

    assert current in final["answer"]
    assert len(final["claims"]) <= 3
    assert all(document.text[ref["char_start"]:ref["char_end"]] == ref["quote"]
               for claim in final["claims"] for ref in claim["evidence"])
