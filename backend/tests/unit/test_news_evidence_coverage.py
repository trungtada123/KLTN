from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from app.contexts.news.application.evidence_coverage import (
    answer_target_context,
    coverage_requirements,
    matching_news_answer_targets,
)
from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.application.search_focus import SearchFocus, bind_recent_topics
from app.contexts.news.application.service import NewsService, _select_quotes
from app.contexts.news.domain.models import NewsDocument, NewsQuery
from app.contexts.news.infrastructure.sources import requested_media_sources
from app.contexts.query.application.domain_requests import news_request_from_task
from app.contexts.query.application.news_routing import bounded_news_plan
from app.contexts.query.application.news_synthesis import synthesize_news_result
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable


def test_background_event_does_not_create_an_unrequested_dividend_amount():
    question = "Trong 30 ngày qua, sau khi chia cổ tức, vốn của doanh nghiệp lên mức nào?"
    assert "dividend_amount" not in coverage_requirements(question)
    assert "dividend_amount" in coverage_requirements(
        "Sau khi điều chỉnh kế hoạch, công ty chia cổ tức bao nhiêu?"
    )


def test_loan_amount_requires_evidence_for_the_requested_loan():
    question = "Theo bài đăng ngày 5 tháng 4 năm 2026, khoản vay hợp vốn trị giá bao nhiêu?"
    current = "Doanh nghiệp hoàn tất khoản vay hợp vốn quốc tế trị giá 2,75 tỷ USD."
    background = "Kể từ khoản vay hợp vốn đầu tiên trị giá 400 triệu USD năm 2019, công ty đã mở rộng quy mô."
    secondary_value = "Khoản vay có lãi suất ưu đãi, giúp công ty tiết kiệm 20 triệu USD."
    historic = "Khoản vay hợp vốn đầu tiên của doanh nghiệp trị giá bao nhiêu?"

    requirements = coverage_requirements(question)
    assert requirements == ("loan_amount",)
    assert matching_news_answer_targets(requirements, current, question=question) == {"loan_amount"}
    assert not matching_news_answer_targets(requirements, background, question=question)
    assert not matching_news_answer_targets(requirements, secondary_value, question=question)
    assert matching_news_answer_targets(requirements, background, question=historic) == {"loan_amount"}
    assert not matching_news_answer_targets(requirements, current, question=historic)


def test_syndicated_loan_topic_does_not_require_a_planner_verb():
    focus = bind_recent_topics(
        SearchFocus(subject_groups=(("ACB",),)),
        ["khoản vay hợp vốn"],
        "Theo bài hôm nay, ACB huy động khoản vay hợp vốn trị giá bao nhiêu?",
        ("ACB",),
        event="huy động khoản vay hợp vốn",
    )

    assert focus.required_topic_groups == (("khoản vay hợp vốn", "vay hợp vốn", "syndicated loan"),)


def test_named_publisher_is_a_source_constraint():
    assert requested_media_sources("Theo bài Cafef đăng hôm qua, khoản vay trị giá bao nhiêu?") == ("cafef",)
    assert requested_media_sources("Bài viết trên Vietstock nói về vấn đề nào?") == ("vietstock",)
    assert requested_media_sources("Đợt phát hành được VnExpress đề cập ngày 02/12/2026") == ("vnexpress",)
    assert requested_media_sources("Kế hoạch được báo CafeF đưa tin ngày 03/12/2026") == ("cafef",)
    assert not requested_media_sources("VnExpress là một doanh nghiệp như thế nào?")


def test_handover_impact_requires_an_answer_about_the_schedule():
    question = "Điều chỉnh tiến độ thi công có ảnh hưởng lịch bàn giao đã cam kết không?"
    requirement = ("handover_schedule_impact",)
    assert coverage_requirements(question) == requirement
    assert not coverage_requirements("Mốc bàn giao dự kiến là thời điểm nào?")
    for answer in (
        "Việc rà soát không ảnh hưởng đến tiến độ cam kết bàn giao các dự án đã bán.",
        "Do chậm thi công, lịch bàn giao sẽ lùi sang tháng sau.",
    ):
        assert matching_news_answer_targets(requirement, answer, question=question) == set(requirement)
    assert not matching_news_answer_targets(requirement, question, question=question)
    assert not matching_news_answer_targets(
        requirement, "Việc điều chỉnh dự án không làm thay đổi tổng vốn đầu tư.", question=question,
    )


@pytest.mark.parametrize(("action", "registered_target", "executed_target"), [
    ("mua", "insider_registered_purchase", "insider_share_quantity"),
    ("bán", "insider_registered_sale", "insider_executed_sale"),
])
def test_insider_quantity_binds_action_to_registration_or_execution(
    action, registered_target, executed_target,
):
    question = (
        f"Chủ tịch TCB đăng ký {action} bao nhiêu cổ phiếu "
        f"và thực tế đã {action} được bao nhiêu?"
    )
    targets = coverage_requirements(question)
    registered = f"Chủ tịch TCB đã đăng ký {action} 1,2 triệu cổ phiếu."
    executed = f"Báo cáo kết quả cho biết ông đã {action} thành công 700.000 cổ phiếu."
    opposite = "bán" if action == "mua" else "mua"

    assert targets == (registered_target, executed_target)
    assert matching_news_answer_targets(targets, registered, question=question) == {registered_target}
    assert matching_news_answer_targets(targets, executed, question=question) == {executed_target}
    assert matching_news_answer_targets(
        targets, f"Cổ đông lớn đăng ký {opposite} 1,2 triệu cổ phiếu.", question=question,
    ) == set()
    assert matching_news_answer_targets(
        targets, f"Ông không đăng ký {action} 1,2 triệu cổ phiếu.", question=question,
    ) == set()
    assert matching_news_answer_targets(
        targets, f"Ông dự kiến {action} 1,2 triệu cổ phiếu.", question=question,
    ) == set()


def test_rights_quantity_and_equivalent_shares_require_explicit_units():
    separate_amounts = (
        "Chủ tịch SMC đăng ký nhận chuyển nhượng 27,4 triệu quyền mua cổ phiếu. "
        "Sau đó ông đã mua 800 cổ phiếu SMC."
    )
    equivalent = (
        "Chủ tịch SMC đăng ký nhận chuyển nhượng 27,4 triệu quyền mua cổ phiếu "
        "từ cổ đông hiện hữu, tương đương được quyền mua 13,7 triệu cổ phiếu mới."
    )
    previous = (
        "Trong đợt trước, Chủ tịch SMC không mua vào quyền mua cổ phiếu nào "
        "trong tổng số 27,4 triệu quyền mua đã đăng ký."
    )
    unrelated = (
        "Chủ tịch SMC đăng ký nhận chuyển nhượng 27,4 triệu quyền mua cổ phiếu. "
        "Một cổ đông khác có lượng quyền tương đương 13,7 triệu cổ phiếu."
    )
    shares_question = "Chủ tịch SMC đăng ký mua bao nhiêu cổ phiếu và đã mua bao nhiêu cổ phiếu?"
    rights_question = (
        "Chủ tịch SMC đăng ký nhận chuyển nhượng bao nhiêu quyền mua cổ phiếu "
        "và đã nhận chuyển nhượng bao nhiêu quyền mua cổ phiếu?"
    )
    shares_targets = coverage_requirements(shares_question)
    rights_targets = coverage_requirements(rights_question)
    assert shares_targets == ("insider_registered_purchase", "insider_share_quantity")
    assert rights_targets == ("insider_registered_rights_purchase", "insider_executed_rights_purchase")
    assert matching_news_answer_targets(shares_targets, equivalent, question=shares_question) == {
        "insider_registered_purchase",
    }
    assert matching_news_answer_targets(rights_targets, equivalent, question=rights_question) == {
        "insider_registered_rights_purchase",
    }
    assert matching_news_answer_targets(shares_targets, separate_amounts, question=shares_question) == {
        "insider_share_quantity",
    }
    assert not matching_news_answer_targets(shares_targets, unrelated, question=shares_question)
    assert not matching_news_answer_targets(shares_targets, previous, question=shares_question)
    assert matching_news_answer_targets(rights_targets, previous, question=rights_question) == {
        "insider_executed_rights_purchase",
    }


def test_insider_result_covers_remaining_holding_percentage_asked_in_plain_language():
    question = (
        "Người nhà Tổng giám đốc DIG đã mua bao nhiêu cổ phiếu, "
        "giao dịch kết thúc khi nào và còn nắm bao nhiêu phần trăm?"
    )
    targets = coverage_requirements(question)
    assert targets == ("insider_share_quantity", "insider_trade_end", "insider_trade_ownership")
    assert matching_news_answer_targets(
        targets, "Sau giao dịch, tỷ lệ sở hữu của cổ đông tại công ty là 0,14%.",
        question=question,
    ) == {"insider_trade_ownership"}
    ownership = "Sau giao dịch, bà Hương sẽ tăng tỷ lệ sở hữu tại công ty lên 0,14%."
    assert matching_news_answer_targets(
        targets, ownership, context="Người nhà Tổng Giám đốc đã mua 1 triệu cổ phiếu",
        question=question,
    ) == {"insider_trade_ownership"}
    assert not matching_news_answer_targets(
        targets, ownership, context="Người nhà Tổng Giám đốc đăng ký mua 1 triệu cổ phiếu",
        question=question,
    )
    assert not matching_news_answer_targets(
        targets, "Nếu giao dịch hoàn tất, tỷ lệ sở hữu dự kiến sau khi mua là 0,14%.",
        question=question,
    )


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


@pytest.mark.parametrize("tenor, currency", [("6 tháng", "VND"), ("2 tuần", "USD")])
def test_fx_swap_excerpt_matches_only_the_requested_instrument_details(tenor, currency):
    question = (
        "Nghiệp vụ hoán đổi ngoại tệ có kỳ hạn bao lâu và nhằm hỗ trợ nguồn vốn bằng đồng nào?"
    )
    requirements = coverage_requirements(question)
    assert requirements == ("swap_tenor", "swap_funding_currency")
    assert matching_news_answer_targets(
        requirements,
        f"NHNN triển khai hoán đổi giữa ngoại tệ và đồng Việt Nam kỳ hạn {tenor} "
        f"nhằm hỗ trợ nguồn vốn {currency} cho các ngân hàng.",
        question=question,
    ) == frozenset(requirements)
    assert not matching_news_answer_targets(
        requirements,
        f"Ngân hàng áp dụng chương trình gửi tiết kiệm kỳ hạn {tenor} "
        f"để bổ sung nguồn vốn {currency}.",
        question=question,
    )


@pytest.mark.parametrize("crosses_omission", [False, True])
def test_dividend_dates_only_bind_to_named_payer_within_same_retained_passage(crosses_omission):
    published = datetime(2026, 10, 2, tzinfo=UTC)
    declaration = (
        "Công ty Cổ phần Đầu tư (mã chứng khoán: XYZ) công bố nghị quyết tạm ứng cổ tức."
    )
    record = "Theo đó, doanh nghiệp chốt danh sách cổ đông vào ngày 18/10/2026."
    payment = "Thời gian thanh toán dự kiến vào ngày 04/11/2026."
    relation = "XYZ hiện là công ty con của công ty ABC."
    separator = "\n[… Phần giữa bài đã được lược …]\n" if crosses_omission else " "
    article = NewsDocument(
        id="parent-versus-subsidiary", source_id="fixture", source_name="Publisher",
        source_type="media", canonical_url="https://example.test/subsidiary-dividend",
        title="Cổ tức tiền mặt của một doanh nghiệp", published_at=published,
        first_seen_at=published, ingested_at=published, available_at=published,
        text=declaration + separator + " ".join((record, payment, relation)),
    )
    question = (
        "ABC hay công ty con trực tiếp tạm ứng 700 đồng mỗi cổ phiếu? "
        "Cho biết ngày chốt quyền và lịch thanh toán."
    )
    targets = coverage_requirements(question)
    assert targets == ("dividend_payer", "dividend_payer_relation", "record_date", "payment_date")
    assert matching_news_answer_targets(targets, declaration, question=question) == {"dividend_payer"}
    for quote, target in ((record, "record_date"), (payment, "payment_date"),
                          (relation, "dividend_payer_relation")):
        start = article.text.index(quote)
        context = answer_target_context(article, start, start + len(quote), question=question)
        assert matching_news_answer_targets(
            targets, quote, question=question, context=context,
        ) == (set() if crosses_omission else {target})
    unrelated = "MNO hiện là công ty con của công ty ABC."
    assert not matching_news_answer_targets(
        targets, unrelated, question=question, context=declaration,
    )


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
            "Chỉ xem kho tin đã lưu. Hồi tháng 8/2025 Hòa Phát nói Dung Quất 2 đã sẵn sàng. "
            "Lúc đó toàn dự án đã xong chưa? Sau đó công ty xác nhận hoàn thành vào lúc nào?",
            ("planned_milestone", "observed_milestone"),
        ),
        (
            "Lúc công bố, dự án Kho Đông Hải đã thi công đến đâu, "
            "và về sau dự án hoàn thành tháng mấy?",
            ("planned_milestone", "observed_milestone"),
        ),
        (
            "Khi ấy công trình đã vào giai đoạn nào? "
            "Sau đấy, khi nào họ xác nhận đưa vào vận hành?",
            ("planned_milestone", "observed_milestone"),
        ),
        ("Về sau công ty xác nhận hoàn thành toàn bộ dự án lúc nào?", ("observed_milestone",)),
        (
            "Lúc đó dự án đã hoàn thành chưa? Sau đó báo cáo kiểm toán được đăng vào ngày nào?",
            ("observed_milestone",),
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


def test_asked_trading_date_before_the_verb_is_not_a_cash_payment():
    question = "Cổ tức HPG năm 2024 đổi thế nào? Khi nào cổ phiếu được giao dịch?"
    assert "dividend_trading_date" in coverage_requirements(question)
    assert "payment_date" not in coverage_requirements(question)


def test_archived_project_requirements_separate_plans_from_actual_revenue():
    question = (
        "Theo tin đã lưu, dự án trung tâm dữ liệu của FPT với NVIDIA dự kiến đầu tư bao nhiêu? "
        "Họ hẹn cung cấp dịch vụ từ tháng nào? Có nêu doanh thu thực tế chưa?"
    )
    requirements = coverage_requirements(question)
    assert requirements == ("project_planned_investment", "project_service_schedule", "project_actual_revenue")
    for passage, expected in (
        ("FPT plans to invest USD 200 million in building a data center.", {"project_planned_investment"}),
        ("The data center will be ready to provide services starting January 2025.", {"project_service_schedule"}),
        ("FPT ghi nhận doanh thu 50 tỷ đồng từ mảng bán lẻ.", set()),
        ("The data center expects to generate revenue of USD 50 million.", set()),
        ("The data center generated revenue of USD 40 million.", {"project_actual_revenue"}),
    ):
        assert matching_news_answer_targets(requirements, passage, question=question) == expected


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


def test_ownership_condition_requires_the_actual_follow_on_transaction():
    question = (
        "Trong kho tin đã lưu, bên mua thực sự đã nắm gián tiếp bao nhiêu phần trăm công ty? "
        "Con số hơn 65% chỉ đạt được nếu có thêm chuyện gì?"
    )
    requirements = coverage_requirements(question)
    assert requirements == ("ownership_actual", "ownership_conditional", "ownership_condition")
    generic = "Nếu thành công, tỷ lệ sở hữu của họ sẽ đạt 65,01%."
    assert matching_news_answer_targets(requirements, generic, question=question) == {"ownership_conditional"}
    planned = "Bên mua dự kiến thực hiện chào mua công khai thêm 18,19% vốn công ty."
    assert matching_news_answer_targets(requirements, planned, question=question) == {"ownership_condition"}
    closed = "Bên mua đã mua lại cổ phần từ các cổ đông cũ."
    assert not matching_news_answer_targets(requirements, closed, question=question)


@pytest.mark.parametrize("publisher_revision", [False, True])
def test_archived_excerpt_recovers_only_a_condition_between_unchanged_sentences(publisher_revision):
    as_of = datetime(2026, 11, 19, tzinfo=UTC)
    published = as_of - timedelta(days=12)
    before = "Bên mua đã gián tiếp nắm giữ 46,82% vốn Thiên Long sau giao dịch."
    offer = "Bên mua dự kiến chào mua công khai thêm 18,19% vốn Thiên Long."
    after = "Nếu thành công, tỷ lệ sở hữu của bên mua sẽ đạt 65,01%."
    earlier = NewsDocument(
        id="original", source_id="fixture", source_name="Publisher", source_type="media",
        canonical_url="https://example.test/thien-long",
        title="Tập đoàn bên mua nắm gián tiếp vốn Thiên Long",
        text=" ".join((before, offer, after)), tickers=["TLG"], retention="excerpt",
        published_at=published, first_seen_at=published, ingested_at=published,
        available_at=published,
    )
    later_time = as_of - timedelta(days=1)
    current = earlier.model_copy(update={
        "id": "abridged", "available_at": later_time, "ingested_at": later_time,
        "updated_at": later_time if publisher_revision else None,
        "text": before + "\n[… Phần giữa bài đã được lược …]\n" + after,
        "supersedes": [earlier.id],
    })
    query = plan_news_query(
        "Trong kho tin đã lưu, bên mua đã nắm gián tiếp bao nhiêu phần trăm Thiên Long? "
        "Mức hơn 65% chỉ đạt được nếu có thêm chuyện gì?",
        context_as_of=as_of, context_ticker="TLG", mode="snapshot",
    )
    query = query.model_copy(update={"window_start": published - timedelta(days=1)})
    result = NewsService().answer(query, [earlier, current])
    assert ("news_archived_excerpt_gap_recovered" in result["warnings"]) is not publisher_revision
    claims = [
        evidence for claim in result["claims"] for evidence in claim["evidence"]
        if evidence["source_document_id"] == earlier.id
    ]
    if publisher_revision:
        assert not claims and result["status"] == "partial"
    else:
        [claim] = claims
        assert claim["quote"] == earlier.text[claim["char_start"]:claim["char_end"]] == offer
        assert result["status"] == "success"


def test_profit_plan_change_requires_an_explicit_old_target_value():
    question = "Kế hoạch lợi nhuận sau thuế hợp nhất nâng từ bao nhiêu lên bao nhiêu?"
    requirements = coverage_requirements(question)
    headline_and_new = (
        "Nâng mục tiêu lợi nhuận lên hơn 18.500 tỷ đồng. "
        "Mục tiêu lợi nhuận sau thuế lên 18.579 tỷ đồng, gấp 8,6 lần kế hoạch được phê duyệt."
    )
    assert not matching_news_answer_targets(requirements, headline_and_new, question=question)
    for passage in (
        "Lợi nhuận sau thuế dự kiến đạt 18.579 tỷ đồng, tăng thêm 16.417 tỷ đồng "
        "so với mục tiêu ban đầu là 2.162 tỷ đồng.",
        "Kế hoạch lợi nhuận sau thuế được nâng từ 2.162 lên 18.579 tỷ đồng.",
    ):
        assert matching_news_answer_targets(requirements, passage, question=question) == set(requirements)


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


@pytest.mark.parametrize("question", [
    "Chỉ đọc kho tin. Cổ tức FPT 2025, phương án lúc đầu, phương án cuối và ngày giao dịch cổ phiếu là gì?",
    "Phương án chốt cổ tức FPT năm 2025 và đề xuất ban đầu ra sao? Cổ phiếu giao dịch từ hôm nào?",
])
def test_archive_checks_each_requested_dividend_milestone(question):
    assert coverage_requirements(question) == (
        "dividend_original_plan", "dividend_revision", "dividend_trading_date",
    )
    as_of = datetime(2026, 11, 13, tzinfo=UTC)
    query = plan_news_query(question, context_as_of=as_of, mode="snapshot")
    articles = _dividend_revision_articles(as_of)
    result = NewsService().answer(query, articles)
    cited_ids = {
        evidence["source_document_id"]
        for claim in result["claims"] for evidence in claim["evidence"]
    }
    assert cited_ids == {article.id for article in articles}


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
    gateway.synthesize_news = AsyncMock(side_effect=GeminiUnavailable("test editor outage"))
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
    if not model_enabled:
        gateway.synthesize_news.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_stage", [None, "preparation", "completion"])
async def test_project_timeline_requires_evidence_for_both_requested_stages(missing_stage):
    question = (
        "Chỉ xem kho tin đã lưu. Hồi tháng 8/2025 Hòa Phát nói Dung Quất 2 đã sẵn sàng. "
        "Lúc đó toàn dự án đã xong chưa? Sau đó công ty xác nhận hoàn thành vào lúc nào?"
    )
    stages = {
        "preparation": (
            datetime(2025, 8, 12, tzinfo=UTC),
            "Tháng 8/2025, việc vận hành lò thổi oxy ở Dung Quất 2 là bước chuẩn bị, "
            "tiến tới hoàn thành toàn bộ dự án ngay trong tháng 9/2025.",
        ),
        "completion": (
            datetime(2025, 9, 24, tzinfo=UTC),
            "Đến tháng 9/2025, hai lò cao của dự án Dung Quất 2 lần lượt đi vào vận hành, "
            "đánh dấu việc hoàn thành đồng bộ dự án.",
        ),
    }
    documents = [NewsDocument(
        id=stage, source_id="hpg-fixture", source_name="Publisher", source_type="primary",
        canonical_url=f"https://example.test/dung-quat-2/{stage}", title="Hòa Phát cập nhật Dung Quất 2",
        text=quote, published_at=date, first_seen_at=date, ingested_at=date, available_at=date,
        tickers=["HPG"], event_id="dung-quat-2",
    ) for stage, (date, quote) in stages.items() if stage != missing_stage]
    as_of = datetime(2026, 11, 18, tzinfo=UTC)
    plan = bounded_news_plan(question, {}, as_of=as_of, default_mode="snapshot")
    assert plan is not None
    query = news_request_from_task(plan.tasks[0], as_of=as_of, literal_question=question)
    result = NewsService().answer(query, documents)
    answer = await synthesize_news_result(question, result, None, user_id="test", allow_model=False)

    assert answer["status"] == ("partial" if missing_stage else "success")
    assert {claim["evidence"][0]["source_document_id"] for claim in answer["claims"]} == {
        document.id for document in documents
    }
    for document in documents:
        assert document.text in answer["answer"]
    if missing_stage:
        assert "Chưa tìm được đoạn nguồn đủ căn cứ." in answer["answer"]
        assert "news_answer_coverage_incomplete" in answer["warnings"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("question", "support"),
    [
        (
            "Vậy hồi tháng 8 nhà máy đã sẵn sàng cho bước nào? Dẫn đúng bài tháng 8 giúp tôi.",
            "Việc đưa lò thổi oxy và lò tinh luyện RH vào hoạt động là bước chuẩn bị quan trọng "
            "để đưa lò cao số 2 của dự án vào hoạt động, tiến tới hoàn thành dự án trong tháng 9/2025.",
        ),
        (
            "Vậy lúc đó nhà máy chuẩn bị để làm gì?",
            "Sau đợt lắp đặt, bước tiếp theo là chạy thử hệ thống trong điều kiện thực tế.",
        ),
    ],
)
@pytest.mark.parametrize("has_support", [True, False])
async def test_project_step_followup_checks_the_requested_detail(question, support, has_support):
    published = datetime(2025, 8, 12, tzinfo=UTC)
    distractors = (
        "Máy đúc phôi thép tấm dày số 02 đã được đưa vào hoạt động. "
        "Nhà máy đã sẵn sàng. Công ty tiếp tục phát triển dòng sản phẩm chất lượng cao."
    )
    document = NewsDocument(
        id="august", source_id="project-fixture", source_name="Publisher", source_type="primary",
        canonical_url="https://example.test/project/august", title="HPG cập nhật tiến độ nhà máy",
        text=f"{distractors} {support}" if has_support else distractors,
        published_at=published, first_seen_at=published, ingested_at=published, available_at=published,
        tickers=["HPG"],
    )
    query = NewsQuery(
        question=question, tickers=["HPG"], keywords=["HPG"], mode="snapshot", explicit_window=True,
        as_of=datetime(2026, 11, 22, tzinfo=UTC),
        window_start=datetime(2025, 8, 1, tzinfo=UTC), window_end=datetime(2025, 9, 1, tzinfo=UTC),
    )

    result = NewsService().answer(query, [document])
    answer = await synthesize_news_result(question, result, None, user_id="test", allow_model=False)

    if has_support:
        assert answer["status"] == "success"
        assert support in answer["answer"]
        assert "Máy đúc phôi" not in answer["answer"]
        [claim] = answer["claims"]
        assert claim["evidence"][0]["source_document_id"] == document.id
    else:
        assert answer["status"] != "success"
        assert "news_answer_coverage_incomplete" in answer["warnings"]
        assert "Chưa tìm được đoạn nguồn đủ căn cứ." in answer["answer"]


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
