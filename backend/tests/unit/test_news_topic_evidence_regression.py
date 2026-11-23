"""Check the requested event against exact excerpts from controlled articles."""

from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.service import NewsService
from app.contexts.news.domain.models import NewsDocument
from app.contexts.query.application.domain_requests import news_request_from_task
from app.contexts.query.application.news_synthesis import synthesize_news_result
from app.contexts.query.application.query_plan import QueryTask

AS_OF = datetime(2026, 11, 13, 9, tzinfo=UTC)
IPO_QUESTION = "Tin mới về quy định IPO ở Việt Nam"
RIGHTS_QUESTION = "Hôm nay PVT Logistics có cập nhật gì về đợt phát hành cho cổ đông hiện hữu?"


def article(key: str, title: str, body: str, **event_fields) -> NewsDocument:
    return NewsDocument(
        id=key,
        source_id="fixture",
        source_name="Controlled publisher",
        source_type="media",
        canonical_url=f"https://example.test/{key}",
        title=title,
        text=body,
        published_at=AS_OF - timedelta(hours=2),
        first_seen_at=AS_OF - timedelta(hours=1),
        ingested_at=AS_OF - timedelta(hours=1),
        available_at=AS_OF - timedelta(hours=1),
        **event_fields,
    )


def answer_ipo_question(document: NewsDocument) -> dict[str, object]:
    task = QueryTask(
        task_id="ipo",
        service="news",
        operation="latest",
        interpreted_question=IPO_QUESTION,
        constraints={"topics": ["quy định IPO", "Việt Nam"]},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=IPO_QUESTION)
    return NewsService().answer(query, [document], snapshot_id="controlled-news")


@pytest.mark.parametrize(("topic", "planned_topics", "expected"), [
    ("tin kinh doanh", [], {"operations"}),
    ("tin kinh doanh", ["kinh doanh"], {"operations"}),
    ("tin về hoạt động kinh doanh hoặc cổ tức", ["hoạt động kinh doanh", "cổ tức"],
     {"operations", "dividend"}),
    ("tin về doanh thu, hợp đồng hoặc hoạt động kinh doanh",
     ["hoạt động kinh doanh", "doanh thu", "hợp đồng"], {"operations"}),
    ("tin về doanh thu, hợp đồng hoặc hoạt động kinh doanh", [], {"operations"}),
])
def test_recent_business_news_requires_operating_evidence(topic, planned_topics, expected):
    question = f"Trong 48 giờ qua FPT có {topic} gì mới? Tìm thêm trên web."
    task = QueryTask(
        task_id="business", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "FPT", "ticker": "FPT"}],
        constraints={"source_mode": "live", "topics": planned_topics},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    articles = [
        article("price", "Cổ phiếu FPT mất vốn hóa", (
            "Cổ phiếu FPT giảm 5% trong phiên. Hoạt động kinh doanh của FPT vẫn tăng trưởng."
        ), tickers=["FPT"]),
        article("operations", "FPT ký hợp đồng mới", (
            "FPT ký hợp đồng cung cấp dịch vụ điện toán cho một nhà bán lẻ."
        ), tickers=["FPT"]),
        article("dividend", "FPT công bố lịch cổ tức", (
            "FPT sẽ trả cổ tức bằng tiền mặt vào cuối tháng."
        ), tickers=["FPT"]),
    ]
    result = NewsService().answer(query, articles, include_trace=True)
    assert {row["url"].rsplit("/", 1)[-1] for row in result["_news_retrieval_top"]} == expected
    assert result["claims"]
    assert all("vốn hóa" not in claim["statement"] for claim in result["claims"])


def test_two_named_partners_must_be_part_of_the_same_cooperation_passage():
    question = "Theo tin đã lưu, Samsung Wallet và ShopeePay hợp tác gì, ở thị trường nào?"
    task = QueryTask(
        task_id="pair", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "Samsung Wallet"}, {"mention": "ShopeePay"}],
        constraints={"event": "hợp tác", "topics": ["hợp tác"]},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    wanted = "Samsung Wallet và ShopeePay hợp tác mở rộng thanh toán tại Singapore và Việt Nam."
    docs = [
        article("right-partners", "Samsung và ShopeePay mở rộng hợp tác", wanted),
        article("generic", "FPT ký hợp tác", "FPT ký hợp tác với một tập đoàn khác."),
        article("separate", "Tin công nghệ", "Samsung Wallet hợp tác với bên A. ShopeePay ra mắt."),
        article(
            "different-product", "Samsung và ShopeePay hợp tác", "Samsung và ShopeePay hợp tác."
        ),
    ]
    result = NewsService().answer(query, docs, include_trace=True)
    assert query.search_focus.subject_groups == (("Samsung Wallet",), ("ShopeePay",))
    assert [row["url"] for row in result["_news_retrieval_top"]] == [docs[0].canonical_url]
    assert [claim["statement"] for claim in result["claims"]] == [wanted]


def test_new_updates_about_a_named_partnership_exclude_other_partnerships():
    question = "PGBank có tin gì mới về hợp tác với IFC?"
    task = QueryTask(
        task_id="pair", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "PGBank"}, {"mention": "IFC"}],
        constraints={"event": "hợp tác với IFC", "topics": ["hợp tác"]},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    wanted = "PGBank và IFC hợp tác thiết lập hạn mức tài trợ thương mại."
    docs = [
        article("right-partners", "PGBank hợp tác với IFC", wanted),
        article("different-bank", "IFC hợp tác với ngân hàng khác",
                "IFC hợp tác với ngân hàng khác để tài trợ thương mại."),
        article("different-partner", "PGBank hợp tác với đối tác khác",
                "PGBank hợp tác với một đối tác khác."),
    ]
    result = NewsService().answer(query, docs, include_trace=True)
    assert [claim["statement"] for claim in result["claims"]] == [wanted]
    assert [row["url"] for row in result["_news_retrieval_top"]] == [docs[0].canonical_url]


@pytest.mark.parametrize("event", [
    "vị trí của SHB trong bảng xếp hạng thương hiệu Forbes Việt Nam",
    "SHB trong Top thương hiệu của Forbes Việt Nam",
])
def test_brand_ranking_accepts_the_result_wording_and_requires_the_publisher(event):
    question = f"Tìm tin mới hôm nay về {event}."
    task = QueryTask(
        task_id="ranking", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "SHB", "ticker": "SHB"}],
        constraints={"event": event},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    wanted = "SHB đứng thứ 10 trong Top 50 thương hiệu dẫn đầu của Forbes Việt Nam."
    docs = [
        article("ranking", wanted, wanted, tickers=["SHB"]),
        article("other-list", "SHB đứng đầu xếp hạng thương hiệu của tổ chức khác",
                "SHB đứng đầu xếp hạng thương hiệu của tổ chức khác.", tickers=["SHB"]),
        article("other-bank", "Ngân hàng khác đứng đầu xếp hạng thương hiệu Forbes Việt Nam",
                "Ngân hàng khác đứng đầu xếp hạng thương hiệu Forbes Việt Nam."),
    ]
    result = NewsService().answer(query, docs)
    assert [claim["statement"] for claim in result["claims"]] == [wanted]


def test_stake_lookup_keeps_target_and_direction_when_planner_omits_event():
    question = "Theo kho tin, Công ty Sao muốn mua bao nhiêu cổ phần Công ty Trăng?"
    task = QueryTask(
        task_id="stake", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "Công ty Sao"}, {"mention": "Công ty Trăng"}],
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    bought = "Công ty Sao muốn mua 12 triệu cổ phần Công ty Trăng."
    docs = [
        article("purchase", "Công ty Sao muốn mua cổ phần Công ty Trăng", bought),
        article("sale", "Công ty Sao thoái vốn ở Công ty Trăng",
                "Công ty Sao dự kiến chuyển nhượng 65% cổ phần Công ty Trăng."),
        article("tax", "Công ty Sao bị xử phạt", "Công ty Sao bị xử phạt về thuế."),
    ]
    result = NewsService().answer(query, docs, include_trace=True)
    assert [claim["statement"] for claim in result["claims"]] == [bought]
    assert [row["url"] for row in result["_news_retrieval_top"]] == [docs[0].canonical_url]
    result = NewsService().answer(query, docs[1:])
    assert result["status"] == "insufficient_evidence"


@pytest.mark.parametrize("event", [
    "trái phiếu kèm chứng quyền",
    "chốt danh sách cổ đông để lấy ý kiến sửa phương án trái phiếu kèm chứng quyền",
])
@pytest.mark.parametrize("vote", ["lấy ý kiến", "xin ý kiến"])
def test_bond_vote_keeps_the_record_date_and_excludes_other_corporate_actions(event, vote):
    question = (
        "Chỉ dùng tin đã lưu, Điện Máy Xanh chốt danh sách cổ đông ngày nào "
        f"để {vote} sửa phương án trái phiếu kèm chứng quyền?"
    )
    task = QueryTask(
        task_id="vote", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "Điện Máy Xanh"}], constraints={"event": event},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    date = "Điện Máy Xanh chốt danh sách cổ đông ngày 24/11 để lấy ý kiến bằng văn bản."
    purpose = "Nội dung lấy ý kiến là sửa đổi phương án trái phiếu kèm chứng quyền."
    dividend = "Điện Máy Xanh chốt danh sách cổ đông ngày 10/12 để trả cổ tức."
    article_doc = article("bond", "Điện Máy Xanh muốn sửa phương án trái phiếu", (
        f"{date} {purpose} {dividend}"
    ))
    result = NewsService().answer(query, [article_doc])
    assert [claim["statement"] for claim in result["claims"]] == [date]

    without_date = article("bond-undated", "Điện Máy Xanh muốn sửa phương án trái phiếu", (
        "Điện Máy Xanh lấy ý kiến về trái phiếu kèm chứng quyền. " + dividend
    ))
    result = NewsService().answer(query, [without_date])
    assert not result["claims"]


def test_typed_named_unit_and_literal_topic_survive_parent_ticker_and_empty_plan_topic():
    question = "FPT Play có tin gì mới về iContent Awards?"
    task = QueryTask(
        task_id="unit", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "FPT", "ticker": "FPT", "entity_id": "FPT"}],
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    wanted = "FPT Play vào chung kết iContent Awards 2026."
    docs = [
        article("right-unit", "FPT Play vào chung kết iContent Awards", wanted, tickers=["FPT"]),
        article(
            "different-unit", "FPT Schools dự iContent Awards", "FPT Schools dự iContent Awards.",
            tickers=["FPT"],
        ),
        article("different-topic", "FPT Play ra mắt dịch vụ mới", "FPT Play ra mắt dịch vụ mới.",
                tickers=["FPT"]),
    ]
    result = NewsService().answer(query, docs)
    assert query.search_focus.subject_groups == (("FPT Play",),)
    assert [claim["statement"] for claim in result["claims"]] == [wanted]


def test_final_dividend_rate_is_not_disputed_by_unrelated_listing_figures():
    question = "Hòa Phát trả cổ tức năm 2024 bằng tiền hay cổ phiếu, tỷ lệ cuối cùng bao nhiêu?"
    task = QueryTask(
        task_id="dividend", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "Hòa Phát", "ticker": "HPG"}],
        constraints={"event": "cổ tức năm 2024"},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    final = "Theo nghị quyết, Hòa Phát trả cổ tức năm 2024 bằng cổ phiếu với tỷ lệ 20%."
    draft = "Trước đó, Hòa Phát dự kiến trả cổ tức năm 2024 bằng 15% cổ phiếu và 5% tiền mặt."
    listing = "Hòa Phát niêm yết 1.279.215.655 cổ phiếu để trả cổ tức năm 2024."
    docs = [
        article("resolution", "Hòa Phát đổi phương án cổ tức năm 2024", f"{final} {draft}",
                tickers=["HPG"], origin_group="publisher"),
        article("listing", "Hòa Phát niêm yết cổ phiếu trả cổ tức năm 2024", listing,
                tickers=["HPG"], origin_group="issuer"),
    ]
    result = NewsService().answer(query, docs)
    assert result["status"] == "success"
    assert [claim["statement"] for claim in result["claims"]] == [final]
    assert "independent_sources_conflict_on_linked_event" not in result["warnings"]


@pytest.mark.parametrize("event,topics,entity", [
    ("cuộc thi robotics", [], {"mention": "FPT Schools"}),
    ("cuộc thi robotics", ["cuộc thi", "robotics"], {"mention": "FPT Schools"}),
    (None, [], {"mention": "FPT Schools"}),
    ("cuộc thi robotics", [], {"mention": "FPT", "ticker": "FPT", "entity_id": "FPT"}),
])
def test_robotics_contest_accepts_the_publisher_name_and_keeps_the_organizer(event, topics, entity):
    question = "FPT Schools có tin gì mới về cuộc thi robotics?"
    task = QueryTask(
        task_id="robotics", service="news", operation="latest",
        interpreted_question=question, entities=[entity],
        constraints={"event": event, "topics": topics},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    launch = "FPT Schools phát động cuộc thi AI & Robotics Challenge cho học sinh."
    wanted = article("contest", "FPT Schools phát động sân chơi Robotics", launch, tickers=["FPT"])
    classes = article("class", "FPT Schools mở lớp robotics", "FPT Schools mở lớp robotics.")
    other = article(
        "other", "Trường khác mở Robotics Challenge",
        "Trường khác mở Robotics Challenge. FPT Schools dự một hội thảo riêng.",
    )
    parent = article(
        "parent", "FPT mở cuộc thi robotics cho sinh viên",
        "FPT mở cuộc thi robotics cho sinh viên.", tickers=["FPT"],
    )
    result = NewsService().answer(query, [classes, other, parent, wanted], include_trace=True)
    assert [row["url"] for row in result["_news_retrieval_top"]] == [wanted.canonical_url]
    assert [claim["statement"] for claim in result["claims"]] == [launch]


def test_ipo_country_must_describe_the_requested_regulation():
    document = article(
        "cross-country",
        "Mỹ cập nhật quy định IPO cho doanh nghiệp niêm yết tại Mỹ",
        "Mỹ cập nhật quy định IPO cho doanh nghiệp niêm yết tại Mỹ. "
        "Bản tin cũng đề cập Việt Nam trong mục xuất khẩu cà phê.",
    )

    result = answer_ipo_question(document)

    assert not result["claims"]
    assert "no_citable_news_evidence" in result["warnings"]


def test_correct_ipo_headline_does_not_ground_a_later_foreign_rule():
    local_rule = "Việt Nam điều chỉnh quy định IPO cho doanh nghiệp."
    foreign_rule = "Mỹ cũng cập nhật quy định IPO cho doanh nghiệp niêm yết tại Mỹ."
    document = article("international", local_rule, f"{local_rule} {foreign_rule}")

    result = answer_ipo_question(document)

    assert [claim["statement"] for claim in result["claims"]] == [local_rule]


@pytest.mark.parametrize(
    "quote",
    [
        "Quốc hội Việt Nam thông qua quy định về chào bán cổ phiếu lần đầu ra công chúng.",
        "Cơ quan quản lý Việt Nam vừa sửa thủ tục đưa cổ phiếu lần đầu ra công chúng.",
    ],
)
def test_ipo_finds_both_literal_and_paraphrased_source_wording(quote: str):
    document = article("local-ipo", quote, quote)

    result = answer_ipo_question(document)

    assert [claim["statement"] for claim in result["claims"]] == [quote]
    [claim] = result["claims"]
    [evidence] = claim["evidence"]
    assert evidence["url"] == document.canonical_url
    assert document.text[evidence["char_start"]:evidence["char_end"]] == quote


@pytest.mark.parametrize(("event", "topics"), [
    (None, []),
    ("Công ty Ví Dụ bị xử lý vì khai sai thuế", ["xử phạt vì khai sai thuế"]),
    (None, ["khai sai thuế", "tiền phạt"]),
])
def test_tax_declaration_penalty_requires_a_grounded_cause_and_penalty(event, topics):
    question = (
        "Tìm tin mới về việc Công ty Ví Dụ bị xử lý vì khai sai thuế. "
        "Mức tiền phạt là bao nhiêu và lý do gì?"
    )
    quote = (
        "Công ty Ví Dụ bị phạt 1,25 tỷ đồng do hành vi khai sai dẫn đến thiếu số tiền "
        "thuế giá trị gia tăng phải nộp."
    )
    wanted = article("tax-penalty", "Khai sai thuế, Công ty Ví Dụ bị phạt", quote)
    different = article(
        "wrong-tax-penalty", "Công ty Ví Dụ bị phạt về báo cáo tài chính",
        "Công ty Ví Dụ bị phạt 300 triệu đồng vì nộp chậm báo cáo. "
        "Một doanh nghiệp khác kê khai sai thuế.",
    )
    wrong_company = article(
        "different-company", "Khai sai thuế, Công ty Khác bị phạt",
        "Công ty Khác bị phạt 2 tỷ đồng vì khai sai thuế. "
        "Công ty Ví Dụ đang mở rộng hoạt động kinh doanh.",
    )
    task = QueryTask(
        task_id="tax-penalty",
        service="news",
        operation="latest",
        interpreted_question=question,
        entities=[{"mention": "Công ty Ví Dụ"}],
        constraints={"event": event, "topics": topics},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)

    result = NewsService().answer(query, [different, wrong_company, wanted])

    assert len(query.search_focus.required_topic_groups) == 2
    assert [claim["statement"] for claim in result["claims"]] == [quote]
    assert result["claims"][0]["evidence"][0]["url"] == wanted.canonical_url


@pytest.mark.parametrize("event", [None, "bán riêng lẻ cổ phiếu"])
def test_private_share_offer_uses_sale_price_and_proposed_investor_count(event):
    question = (
        "Đợt bán riêng lẻ cổ phiếu của Ngân hàng Quân đội tháng 11/2026 có bao nhiêu cổ phần, "
        "giá bán bao nhiêu và dành cho mấy nhà đầu tư?"
    )
    offer = (
        "MB dự kiến chào bán 120 triệu cổ phiếu riêng lẻ cho 4 nhà đầu tư "
        "chuyên nghiệp với giá 15.500 đồng/cổ phiếu."
    )
    par = "Mỗi cổ phiếu có mệnh giá 10.000 đồng/cổ phiếu."
    shares = article(
        "private-shares", "MB chào bán riêng lẻ 120 triệu cổ phiếu",
        f"{offer} {par} Công ty Khác phát hành riêng lẻ 75 triệu cổ phiếu "
        "với giá 26.000 đồng/cổ phiếu. MB Capital tham gia đợt chào bán.",
    )
    bonds = article(
        "private-bonds", "Ngân hàng Quân đội chào bán trái phiếu riêng lẻ",
        "Ngân hàng Quân đội dự kiến chào bán riêng lẻ 300 trái phiếu "
        "với giá 10.000 đồng/trái phiếu.",
    )
    buyer = article(
        "different-issuer", "MB Capital dự kiến mua cổ phiếu Nam A Bank",
        "MB Capital tham gia đợt chào bán. Ngân hàng vừa công bố danh sách 7 nhà đầu tư "
        "chuyên nghiệp dự kiến mua 100 triệu cổ phiếu riêng lẻ với giá 13.200 đồng/cổ phiếu. "
        "Nam A Bank dự kiến chào bán riêng lẻ 100 triệu cổ phiếu với giá 13.200 đồng/cổ phiếu.",
    )
    task = QueryTask(
        task_id="private-shares", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "Ngân hàng Quân đội"}], constraints={"event": event},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    result = NewsService().answer(query, [bonds, buyer, shares], include_trace=True)

    assert query.tickers == ["MBB"]
    assert result["status"] == "success"
    assert [row["url"] for row in result["_news_retrieval_top"]] == [shares.canonical_url]
    assert [claim["statement"] for claim in result["claims"]] == [offer]
    [claim] = result["claims"]
    assert result["_news_answer_coverage"] == {
        key: [claim["id"]]
        for key in ("placement_quantity", "placement_price", "placement_investors")
    }


@pytest.mark.parametrize("topics", [[], ["phát hành cổ phiếu", "cổ đông hiện hữu"]])
def test_rights_offering_ignores_unrelated_status_from_same_article(topics):
    lead = "PVT Logistics chốt ngày 25/11 để cổ đông thực hiện quyền mua cổ phiếu."
    ratio = "Tỷ lệ thực hiện quyền là 1.000:718."
    unrelated = "Doanh nghiệp đã hoàn thành 62% kế hoạch lợi nhuận trong hai quý đầu năm."
    document = article(
        "rights-offering",
        "PVT Logistics chốt ngày chào bán cổ phiếu cho cổ đông hiện hữu",
        f"{lead} {ratio}\n\n{unrelated}",
        event_status="completed",
        event_status_quote=unrelated,
    )
    task = QueryTask(
        task_id="rights",
        service="news",
        operation="latest",
        interpreted_question=RIGHTS_QUESTION,
        entities=[{"mention": "PVT Logistics", "provenance": "explicit_user"}],
        constraints={"event": "đợt phát hành cho cổ đông hiện hữu", "topics": topics},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=RIGHTS_QUESTION)

    result = NewsService().answer(query, [document], snapshot_id="controlled-news")

    assert {claim["statement"] for claim in result["claims"]} == {lead, ratio}
    for claim in result["claims"]:
        assert claim["event_status"] == "unknown"
        assert claim["event_status_quote"] is None


def test_rights_offering_covers_only_asked_items():
    question = (
        "Công ty Ví Dụ chào bán cổ phiếu cho cổ đông hiện hữu. "
        "Ngày đăng ký cuối cùng và tỷ lệ thực hiện quyền là bao nhiêu?"
    )
    lead = "Công ty Ví Dụ chào bán 4,1 triệu cổ phiếu cho cổ đông."
    record = "Ngày đăng ký cuối cùng thực hiện quyền là 25/11/2026."
    ratio = "Tỷ lệ thực hiện quyền là 100:19."
    price = "Giá chào bán là 10.000 đồng/cổ phiếu."
    source = article(
        "asked-rights", "Công ty Ví Dụ chào bán cổ phiếu cho cổ đông",
        f"{lead} {record} {ratio} {price}",
    )
    task = QueryTask(
        task_id="rights",
        service="news",
        operation="latest",
        interpreted_question=question,
        entities=[{"mention": "Công ty Ví Dụ"}],
        constraints={"event": "chào bán cổ phiếu cho cổ đông hiện hữu"},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    result = NewsService().answer(query, [source], snapshot_id="controlled-news")

    assert result["status"] == "success"
    assert set(result["_news_answer_coverage"]) == {"offering_record_date", "offering_ratio"}
    assert {claim["statement"] for claim in result["claims"]} == {record, ratio}


@pytest.mark.asyncio
@pytest.mark.parametrize("include_subscription", [True, False])
async def test_rights_offering_details_stay_in_one_grounded_answer(include_subscription):
    question = (
        "Tìm tin về Công ty Ví Dụ phát hành cổ phiếu cho cổ đông hiện hữu. "
        "Đợt phát hành có điều khoản gì?"
    )
    price = "Công ty Ví Dụ chào bán cổ phiếu cho cổ đông với giá 10.000 đồng/cổ phiếu."
    record = "Ngày đăng ký cuối cùng thực hiện quyền là 25/11/2026."
    ratio = (
        "Cụ thể, Công ty Ví Dụ chào bán hơn 4,1 triệu cổ phiếu cho cổ đông "
        "với tỷ lệ thực hiện quyền là 100:19."
    )
    transfer = "Thời gian chuyển nhượng quyền mua từ ngày 2/12/2026 đến ngày 17/12/2026."
    subscription = (
        "Thời gian đăng ký đặt mua và nộp tiền mua cổ phiếu "
        "từ ngày 2/12/2026 đến ngày 22/12/2026."
    )
    body = " ".join([price, record, ratio, transfer, subscription if include_subscription else ""])
    source = article(
        "all-rights", "Công ty Ví Dụ chốt ngày chào bán gần 5 triệu cổ phiếu cho cổ đông",
        f"{body} Công ty đã hoàn thành 62% kế hoạch lợi nhuận quý III.",
    )
    task = QueryTask(
        task_id="rights",
        service="news",
        operation="latest",
        interpreted_question=question,
        entities=[{"mention": "Công ty Ví Dụ"}],
        constraints={"event": "Công ty Ví Dụ phát hành cổ phiếu cho cổ đông hiện hữu"},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    result = NewsService().answer(query, [source], snapshot_id="controlled-news")

    answer = await synthesize_news_result(question, result, None, user_id="test")

    assert answer["status"] == ("success" if include_subscription else "partial")
    assert "Số cổ phiếu chào bán và tỷ lệ thực hiện quyền mua" in answer["answer"]
    assert answer["answer"].count(ratio) == 1
    assert "10.000 đồng/cổ phiếu" in answer["answer"]
    assert "25/11/2026" in answer["answer"]
    assert "17/12/2026" in answer["answer"]
    assert "62%" not in answer["answer"]
    assert ("22/12/2026" in answer["answer"]) == include_subscription
    assert ("Chưa tìm được đoạn nguồn đủ căn cứ." in answer["answer"]) != include_subscription
    assert all(
        source.text[item["char_start"]:item["char_end"]] == item["quote"]
        for claim in answer["claims"] for item in claim["evidence"]
    )


@pytest.mark.parametrize(("question", "event", "topic", "has_entity"), [
    (
        "Tìm tin mới hôm nay về kiến nghị của VCCI đối với nghĩa vụ tái chế điện thoại "
        "ở Việt Nam, dẫn bài gốc.",
        "kiến nghị của VCCI đối với nghĩa vụ tái chế điện thoại ở Việt Nam",
        "nghĩa vụ tái chế điện thoại",
        True,
    ),
    (
        "VCCI vừa đề xuất thay đổi tỷ lệ tái chế điện thoại cũ thế nào? "
        "Tìm tin web hôm nay tại Việt Nam và dẫn bài gốc.",
        "đề xuất thay đổi tỷ lệ tái chế điện thoại cũ",
        "tái chế điện thoại",
        True,
    ),
    (
        "VCCI vừa đề xuất thay đổi tỷ lệ tái chế điện thoại cũ thế nào? "
        "Tìm tin web hôm nay tại Việt Nam và dẫn bài gốc.",
        None,
        "tái chế điện thoại cũ",
        True,
    ),
    (
        "VCCI vừa đề xuất thay đổi tỷ lệ tái chế điện thoại cũ thế nào? "
        "Tìm tin web hôm nay tại Việt Nam và dẫn bài gốc.",
        "tái chế điện thoại cũ",
        "tái chế điện thoại cũ",
        True,
    ),
    (
        "VCCI vừa đề xuất thay đổi tỷ lệ tái chế điện thoại cũ thế nào? "
        "Tìm tin web hôm nay tại Việt Nam và dẫn bài gốc.",
        None,
        None,
        False,
    ),
])
def test_recycling_proposal_matches_action_and_object_across_wording(
    question, event, topic, has_entity,
):
    task = QueryTask(
        task_id="recycling",
        service="news",
        operation="latest",
        interpreted_question=question,
        entities=[{"mention": "VCCI", "provenance": "explicit_user"}] if has_entity else [],
        time_scope={"kind": "date", "date": AS_OF.date()},
        constraints={"event": event, "topics": [topic] if topic else []},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    relevant_quote = "VCCI kiến nghị giảm tỷ lệ tái chế với điện thoại cũ từ 15% xuống 3%."
    relevant = article(
        "phone-recycling",
        "VCCI kiến nghị giảm tỷ lệ tái chế với điện thoại cũ tại Việt Nam",
        f"{relevant_quote} "
        "Hiệp hội bán lẻ kiến nghị tăng tỷ lệ tái chế điện thoại cũ tại Malaysia.",
    )
    unrelated = article(
        "plastic-recycling",
        "VCCI kiến nghị sửa quy định tái chế bao bì tại Việt Nam",
        "VCCI kiến nghị sửa quy định tái chế bao bì tại Việt Nam. "
        "Một hãng điện thoại di động vừa giới thiệu sản phẩm mới.",
    )
    wrong_author = article(
        "recycling-other-author",
        "Hiệp hội bán lẻ kiến nghị giảm tỷ lệ tái chế điện thoại tại Việt Nam",
        "Hiệp hội bán lẻ kiến nghị giảm tỷ lệ tái chế điện thoại tại Việt Nam. "
        "VCCI cũng góp ý trong một hội thảo về logistics.",
    )

    result = NewsService().answer(
        query, [unrelated, wrong_author, relevant], snapshot_id="controlled-news",
    )

    assert [claim["statement"] for claim in result["claims"]] == [relevant_quote]
    assert result["claims"][0]["source_url"] == relevant.canonical_url
    assert query.search_focus.fallback_search_query == "VCCI tái chế điện thoại"


def test_issuer_proposal_keeps_the_training_topic_and_location():
    event = "đề xuất của FPT đối với việc đào tạo nhân lực bán dẫn ở Đà Nẵng"
    question = f"Tìm tin mới về {event}."
    task = QueryTask(
        task_id="training",
        service="news",
        operation="latest",
        interpreted_question=question,
        entities=[{"mention": "FPT", "ticker": "FPT", "provenance": "explicit_user"}],
        constraints={"event": event, "topics": ["đào tạo nhân lực bán dẫn"]},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    relevant_quote = "FPT đề xuất mở chương trình đào tạo nhân lực bán dẫn tại Đà Nẵng."
    relevant = article("training", relevant_quote, relevant_quote)
    wrong_location = article(
        "training-other-location",
        "FPT đề xuất mở chương trình đào tạo nhân lực bán dẫn tại Hà Nội",
        "FPT đề xuất mở chương trình đào tạo nhân lực bán dẫn tại Hà Nội. "
        "FPT tổ chức một giải bóng rổ tại Đà Nẵng.",
    )

    result = NewsService().answer(
        query, [wrong_location, relevant], snapshot_id="controlled-news",
    )

    assert [claim["statement"] for claim in result["claims"]] == [relevant_quote]
    assert result["claims"][0]["source_url"] == relevant.canonical_url


@pytest.mark.parametrize("hints", [[], ["doanh nghiệp lập hai báo cáo tài chính gây thất thu"]])
def test_compact_topics_keep_accented_words_and_ignore_redundant_event_wording(hints):
    question = (
        "Tìm tin mới về lo ngại thất thu ngân sách khi doanh nghiệp lập hai báo cáo tài chính."
    )
    task = QueryTask(
        task_id="accounting",
        service="news",
        operation="latest",
        interpreted_question=question,
        unverified_hints=hints,
        constraints={
            "event": "lo ngại thất thu ngân sách khi doanh nghiệp lập hai báo cáo tài chính",
            "topics": ["thất thu ngân sách", "hai báo cáo tài chính"],
        },
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    quote = (
        "Đại biểu cho rằng doanh nghiệp lập hai báo cáo tài chính cho cùng một kỳ có thể "
        "gây thất thu ngân sách."
    )
    wanted = article("accounting", "Thảo luận về dự thảo Luật Kế toán", quote)
    unrelated = article(
        "unrelated-accounting", "Thảo luận về báo cáo tài chính và ngân sách",
        "Doanh nghiệp có hai báo cáo tài chính để phục vụ một đợt thanh tra. "
        "Đại biểu cảnh báo thất thu ngân sách từ khai thác khoáng sản.",
    )

    result = NewsService().answer(query, [unrelated, wanted], snapshot_id="controlled-news")

    assert [claim["statement"] for claim in result["claims"]] == [quote]
    assert query.search_focus.required_topic_groups == (
        ("that thu ngan sach",), ("hai bao cao tai chinh",),
    )


@pytest.mark.parametrize(("question", "event"), [
    (
        "Tìm trên web tin mới hôm nay về thành viên HĐQT TCBS xin từ nhiệm, dẫn bài gốc.",
        "thành viên HĐQT xin từ nhiệm",
    ),
    (
        "TCBS có tin gì mới về việc một thành viên rời hội đồng quản trị?",
        "thành viên rời hội đồng quản trị",
    ),
    ("TCBS có tin gì mới về việc một thành viên rời hội đồng quản trị?", None),
])
def test_resignation_binds_the_company_and_keeps_the_request_stage(question, event):
    task = QueryTask(
        task_id="resignation",
        service="news",
        operation="latest",
        interpreted_question=question,
        entities=[{"mention": "TCBS", "provenance": "explicit_user"}],
        constraints={"event": event},
    )
    query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    quote = "TCBS vừa công bố nhận được đơn từ nhiệm Thành viên HĐQT của ông Nguyễn Văn A."
    wanted = article("resignation", "Một thành viên HĐQT TCBS xin từ nhiệm", quote)
    different_role = article("other-role", "TCBS nhận đơn từ nhiệm", "Giám đốc TCBS xin từ nhiệm.")
    different_company = article(
        "other-company", "Một thành viên HĐQT FPT xin từ nhiệm",
        "FPT công bố nhận được đơn từ nhiệm của một thành viên HĐQT.",
    )
    different_action = article(
        "other-action", "Một thành viên HĐQT TCBS rời bảng xếp hạng",
        "Một thành viên HĐQT TCBS rời bảng xếp hạng nhà đầu tư.",
    )

    result = NewsService().answer(
        query, [different_role, different_company, different_action, wanted],
        snapshot_id="controlled-news",
    )

    assert [claim["statement"] for claim in result["claims"]] == [quote]
