"""Controlled relevance negatives; these invented reports are not live news."""
from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.focus_matching import focus_match
from app.contexts.news.application.planner import news_search_focus, plan_news_query, requires_news
from app.contexts.news.application.service import NewsService, _select_quotes
from app.contexts.news.domain.models import NewsDocument, NewsQueryFocus
from app.contexts.news.infrastructure.providers import (
    DiscoveryResult,
    LiveNewsCollector,
    _retained_excerpt,
)
from app.contexts.news.infrastructure.retrieval import retrieve_news
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID
from app.contexts.query.application.domain_requests import news_request_from_task
from app.contexts.query.application.news_synthesis import synthesize_news_result
from app.contexts.query.application.query_plan import QueryTask

NOW = datetime(2026, 11, 8, 10, tzinfo=UTC)
QUESTION = (
    "TIN tức mới nhất của nvidia tui mới thấy tin tức bị mất 15 tỷ đô thì phải "
    "cho tui biết thực hư về tin này"
)


def document(key, text, title="NVIDIA update"):
    return NewsDocument(
        id=key, source_id="cafef", source_name="Controlled publisher", source_type="media",
        canonical_url=f"https://cafef.vn/{key}-123.chn", title=title, text=text,
        published_at=NOW-timedelta(days=1), first_seen_at=NOW-timedelta(hours=1),
        ingested_at=NOW-timedelta(hours=1), available_at=NOW-timedelta(hours=1), country="INT",
    )


@pytest.mark.parametrize("label", ["tin kinh doanh", "kinh doanh", "tin doanh nghiệp"])
def test_latest_issuer_business_news_does_not_require_a_category_phrase_in_the_source(label):
    question = (
        "FPT có tin kinh doanh gì đáng chú ý trong 48 giờ qua? Tìm thêm trên web, "
        "ghi ngày đăng và dẫn link từng bài. Nếu không cập nhật được, nói rõ phần nào đã kiểm được."
    )
    task = QueryTask(
        task_id="news", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "FPT", "ticker": "FPT"}],
        time_scope={"kind": "rolling", "count": 48, "unit": "hours"},
        constraints={"source_mode": "live", "topics": [label], "event": label},
    )
    query = news_request_from_task(task, as_of=NOW, literal_question=question)
    official = document(
        "fpt-results",
        "Lũy kế 10 tháng, FPT ghi nhận doanh thu 44.959 tỷ đồng và lợi nhuận trước thuế 9.954 tỷ đồng.",
        title="FPT công bố doanh thu và lợi nhuận 10 tháng",
    ).model_copy(update={"country": "VN"})

    assert query.window_end - query.window_start == timedelta(hours=48)
    assert not query.topics and not query.search_focus.required_topic_groups
    assert [source.id for source in retrieve_news(query, [official]).documents] == [official.id]


def test_latest_issuer_preserves_user_requested_product_topic():
    question = "FPT có tin kinh doanh về nhà máy AI trong 48 giờ qua không?"
    task = QueryTask(
        task_id="news", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "FPT", "ticker": "FPT"}],
        time_scope={"kind": "rolling", "count": 48, "unit": "hours"},
        constraints={"source_mode": "live", "topics": ["tin kinh doanh", "nhà máy AI"]},
    )
    query = news_request_from_task(task, as_of=NOW, literal_question=question)
    assert query.topics == ["nhà máy ai"]
    assert query.search_focus.required_topic_groups


@pytest.mark.parametrize("topic", ["phương án cổ tức", "phương án trả cổ tức", "kế hoạch cổ tức"])
@pytest.mark.parametrize("planned_topics", [[], ["cổ tức"]])
def test_archived_dividend_plan_matches_reporting_variants_on_the_exact_publication_day(
    topic, planned_topics,
):
    question = (
        f"Chỉ xem kho tin đã lưu. Tìm tin về {topic} của HPG đăng đúng ngày "
        "08/04/2025, cho mình link bài gốc."
    )
    task = QueryTask(
        task_id="news", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "HPG", "ticker": "HPG"}],
        time_scope={"kind": "date", "date": "2025-04-08"},
        constraints={"source_mode": "saved", "event": topic, "topics": planned_topics},
    )
    query = news_request_from_task(task, as_of=NOW, literal_question=question)
    published = datetime(2025, 4, 8, 13, 30, 5, tzinfo=UTC)
    wanted = document(
        "dividend-plan", "Hòa Phát điều chỉnh phương án trả cổ tức bằng cổ phiếu với tỷ lệ 20%.",
        title="HPG thông qua phương án chi trả cổ tức",
    ).model_copy(update={"published_at": published, "country": "VN", "tickers": ["HPG"]})
    rejected = [
        document(
            "next-day", "Hòa Phát công bố kế hoạch trả cổ tức khác cho cổ đông.",
            title="HPG công bố kế hoạch cổ tức mới",
        ).model_copy(update={
            "published_at": published + timedelta(days=1), "country": "VN", "tickers": ["HPG"],
        }),
        document(
            "different-issuer", "Techcombank điều chỉnh phương án trả cổ tức bằng cổ phiếu với tỷ lệ 20%.",
            title="TCB thông qua phương án cổ tức",
        ).model_copy(update={"published_at": published, "country": "VN", "tickers": ["TCB"]}),
        document(
            "different-event", "Hòa Phát thông qua phương án phát hành cổ phiếu riêng lẻ cho nhà đầu tư.",
            title="HPG huy động vốn",
        ).model_copy(update={"published_at": published, "country": "VN", "tickers": ["HPG"]}),
    ]

    assert query.window_basis == "publication" and query.explicit_window
    assert query.window_start == datetime(2025, 4, 7, 17, tzinfo=UTC)
    assert query.window_end == datetime(2025, 4, 8, 17, tzinfo=UTC)
    assert [row.id for row in retrieve_news(query, [*rejected, wanted]).documents] == [wanted.id]
    result = NewsService().answer(query, [*rejected, wanted])
    assert result["status"] == "success"
    assert result["claims"]
    assert {
        evidence["source_document_id"]
        for claim in result["claims"] for evidence in claim["evidence"]
    } == {wanted.id}


@pytest.mark.parametrize("qualifier", ["tiền mặt", "bằng cổ phiếu"])
def test_dividend_plan_aliases_keep_explicit_payment_qualifiers(qualifier):
    topic = f"phương án cổ tức {qualifier}"
    question = f"Chỉ xem kho tin đã lưu. Tìm tin {topic} của HPG đăng đúng ngày 08/04/2025."
    task = QueryTask(
        task_id="news", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "HPG", "ticker": "HPG"}],
        time_scope={"kind": "date", "date": "2025-04-08"},
        constraints={"source_mode": "saved", "event": topic},
    )
    query = news_request_from_task(task, as_of=NOW, literal_question=question)
    unrelated = document(
        "unqualified-dividend", "Hòa Phát điều chỉnh phương án trả cổ tức cho cổ đông.",
        title="HPG điều chỉnh cổ tức",
    ).model_copy(update={
        "published_at": datetime(2025, 4, 8, 13, 30, tzinfo=UTC),
        "country": "VN", "tickers": ["HPG"],
    })
    assert not retrieve_news(query, [unrelated]).documents


def test_live_steel_partnership_matches_equivalent_reporting_and_excludes_unrelated_topics():
    question = "Tin gì mới về hợp tác sản xuất thép của Hòa Phát trong 48 giờ qua?"
    topic = "hợp tác sản xuất thép"
    task = QueryTask(
        task_id="news", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "Hòa Phát", "ticker": "HPG"}],
        time_scope={"kind": "rolling", "count": 48, "unit": "hours"},
        constraints={"source_mode": "live", "topics": [topic], "event": topic},
    )
    query = news_request_from_task(task, as_of=NOW, literal_question=question)
    articles = [
        document("steel-partner", "Hòa Phát phối hợp với đối tác phát triển các mác thép mới."),
        document("steel-sales", "Hòa Phát công bố sản lượng thép và dự báo nhu cầu."),
        document("other-partnership", "Hòa Phát hợp tác đào tạo nhân sự ngành công nghệ."),
    ]
    articles = [row.model_copy(update={"country": "VN", "title": row.text}) for row in articles]
    assert [row.id for row in retrieve_news(query, articles).documents] == ["steel-partner"]


def test_archived_brand_ranking_matches_separate_issuer_articles_and_the_named_ranker():
    question = "Trong kho tin, Forbes Việt Nam vinh danh thương hiệu ACB và SHB ở hạng nào?"
    task = QueryTask(
        task_id="news", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": ticker, "ticker": ticker} for ticker in ("ACB", "SHB")],
        constraints={"source_mode": "saved", "event": "Forbes Việt Nam vinh danh thương hiệu"},
    )
    query = news_request_from_task(task, as_of=NOW, literal_question=question)
    docs = [
        document("acb-brand", "Forbes Việt Nam vinh danh ACB trong Top 3 thương hiệu ngân hàng."),
        document("shb-brand", "SHB đứng thứ 10 trong bảng xếp hạng thương hiệu của Forbes Việt Nam."),
        document("other-ranker", "Brand Finance xếp hạng SHB trong Top 10 thương hiệu."),
        document("unrelated-rank", "Forbes Việt Nam xếp hạng ACB theo số lượng chi nhánh."),
    ]
    docs = [row.model_copy(update={"country": "VN", "title": row.text}) for row in docs]
    assert {row.id for row in retrieve_news(query, docs).documents} == {"acb-brand", "shb-brand"}


def test_verification_never_fills_topk_with_other_entities_or_other_nvidia_events():
    wanted = document("wealth", "NVIDIA CEO Jensen Huang lost 15.1 billion dollars in wealth.")
    wrong_entity = document("trial", "A businessman lost 15 billion dollars.", "Shark trial")
    wrong_event = document("product", "NVIDIA announced 6G tools with one million downloads.")
    query = plan_news_query(QUESTION, context_as_of=NOW)
    result = retrieve_news(query, [wrong_entity, wrong_event, wanted])
    assert [d.id for d in result.documents] == [wanted.id]
    # A remembered amount can be wrong; retain the event for comparison instead
    # of treating the request number as fact or an exact-value hard filter.
    variant = plan_news_query(QUESTION.replace("15", "17"), context_as_of=NOW)
    assert [d.id for d in retrieve_news(variant, [wanted]).documents] == [wanted.id]


@pytest.mark.parametrize("text", [
    "NVIDIA giới thiệu sản phẩm, tăng tiền mặt lên 15 tỷ USD.",
    "NVIDIA tools reduce network latency and improve downloads.",
    "Người khác mất 15 tỷ USD. Không có doanh nghiệp được yêu cầu.",
])
def test_cash_word_and_nonfinancial_reductions_are_not_money_loss_evidence(text):
    assert not focus_match(news_search_focus(QUESTION), text)


def test_quote_choice_keeps_event_actor_amount_and_discards_same_article_sidebar():
    source = document("mixed", (
        "NVIDIA CEO Jensen Huang lost 15.1 billion dollars in personal wealth. "
        "NVIDIA introduced research tools for building next-generation 6G networks. "
        "Another company lost 15 billion dollars after a trial."
    ))
    query = plan_news_query(QUESTION, context_as_of=NOW)
    quotes = _select_quotes(source, query)
    assert len(quotes) == 1
    start, end, quote = quotes[0]
    assert "personal wealth" in quote and source.text[start:end] == quote


def test_discovery_queries_preserve_user_amount_instead_of_first_four_noisy_words():
    query = plan_news_query(QUESTION, context_as_of=NOW, mode="live")
    variants = LiveNewsCollector._search_queries(query, QUESTION, [])
    assert len(variants) <= 4
    assert any("15" in q and "tỷ" in q for q in variants)
    assert all("tui" not in q and "thuc hu" not in q for q in variants)
    assert any("15" not in q for q in variants)


@pytest.mark.parametrize("question", [
    "Thực hư tin NVIDIA mất 15 tỷ USD là sao?",
    "Tui nghe NVIDIA mất 17 tỷ đô, có đúng không?",
])
def test_verification_goes_to_news_not_live_market_without_domestic_symbol(question):
    assert requires_news(question)


def test_unrelated_status_annotation_is_not_assigned_to_the_requested_event():
    quote = "NVIDIA CEO lost 15 billion dollars in personal wealth."
    unrelated = "Another founder announced a 470 million dollar political contribution."
    source = document("two-events", quote+" "+unrelated).model_copy(update={
        "event_status": "announced", "event_status_quote": unrelated,
    })
    result = NewsService().answer(plan_news_query(QUESTION, context_as_of=NOW), [source])
    assert len(result["claims"]) == 1
    claim = result["claims"][0]
    assert claim["statement"] == quote
    assert claim["event_status"] == "unknown" and claim["event_status_quote"] is None


@pytest.mark.asyncio
async def test_collector_admits_entity_plus_event_before_allocating_download_budget(monkeypatch):
    wanted = DiscoveryResult(
        source_id="cafef", url="https://cafef.vn/wealth-123.chn",
        title="NVIDIA leader lost wealth", summary="NVIDIA leader lost 15 billion dollars.",
    )
    others = [DiscoveryResult(
        source_id="cafef", url=f"https://cafef.vn/other-{i}.chn",
        title="Thông tin mới nhất", summary="Cho tui biết tỷ phú khác mất tiền thế nào.",
    ) for i in range(6)]

    class Search:
        async def search(self, *_args):
            return [*others, wanted], []

    collector = LiveNewsCollector(search_provider=Search(), max_articles=2)
    downloaded = []

    async def feeds(*_args):
        return []

    async def download(_fetcher, candidate, *_args, **_kwargs):
        downloaded.append(candidate.url)
        return None

    monkeypatch.setattr(collector, "_feed_candidates", feeds)
    monkeypatch.setattr(collector, "_download_candidate", download)
    await collector.collect(plan_news_query(QUESTION, context_as_of=NOW, mode="live"))
    assert downloaded == [wanted.url]


def test_broad_latest_news_still_uses_source_subject_without_requiring_a_loss():
    source = document("new-tool", "NVIDIA introduced a research tool for 6G networks.")
    query = plan_news_query("NVIDIA có tin gì mới?", context_as_of=NOW)
    assert [d.id for d in retrieve_news(query, [source]).documents] == [source.id]


def test_named_project_focus_filters_both_articles_and_quoted_sentences():
    question = "Tìm trên web tin mới về trung tâm đổi mới sáng tạo của FPT ở Gunma."
    task = QueryTask(
        task_id="project", service="news", operation="latest", interpreted_question=question,
        entities=[{"mention": "FPT", "ticker": "FPT"}],
        constraints={"event": "trung tâm đổi mới sáng tạo ở Gunma", "source_mode": "live"},
    )
    query = news_request_from_task(task, as_of=NOW, literal_question=question)
    lead = "FPT lựa chọn Gunma để phát triển trung tâm đổi mới sáng tạo."
    unrelated = "FPT đã trao giải bóng rổ cho một đội học sinh địa phương."
    wanted = document("gunma", f"{lead} {unrelated}", lead).model_copy(update={"country": "VN"})
    wrong = document(
        "other-hub", "FPT phát triển trung tâm đổi mới sáng tạo tại Osaka.",
        "Trung tâm đổi mới sáng tạo của FPT tại Osaka",
    ).model_copy(update={"country": "VN"})
    assert query.search_focus.event_anchors == ("trung tam doi moi sang tao", "gunma")
    assert [d.id for d in retrieve_news(query, [wrong, wanted]).documents] == ["gunma"]
    assert [span[2] for span in _select_quotes(wanted, query)] == [lead]
    variants = LiveNewsCollector._search_queries(query, question, [wrong])
    assert variants == list(query.search_focus.search_queries)
    assert all("Gunma" in variant and "đổi mới sáng tạo" in variant for variant in variants)
    assert all("Osaka" not in variant for variant in variants)


@pytest.mark.asyncio
async def test_latest_topic_only_discovers_exact_hits_and_checks_incomplete_snippets(monkeypatch):
    question = "Tìm tin mới về trung tâm đổi mới sáng tạo tại Gunma."
    query = plan_news_query(question, context_as_of=NOW, mode="live").model_copy(update={
        "search_focus": NewsQueryFocus(
            required_topic_groups=(("đổi mới sáng tạo",), ("Gunma",)),
            search_queries=("đổi mới sáng tạo Gunma",),
        ),
    })
    exact = DiscoveryResult(
        "cafef", "https://cafef.vn/gunma-123.chn", "Trung tâm đổi mới sáng tạo tại Gunma",
    )
    short = DiscoveryResult(
        "cafef", "https://cafef.vn/innovation-124.chn", "Thúc đẩy đổi mới và sáng tạo",
    )
    wrong = DiscoveryResult("cafef", "https://cafef.vn/osaka-125.chn", "Triển lãm tại Osaka")

    class Search:
        async def search(self, query, _sources, query_variants):
            assert query == "đổi mới sáng tạo Gunma"
            assert not query_variants
            return [wrong, short, exact], []

    collector = LiveNewsCollector(search_provider=Search(), max_articles=4)
    downloaded = []

    async def feeds(*_args):
        return []

    async def download(_fetcher, candidate, *_args, **_kwargs):
        downloaded.append(candidate.url)
        text = (
            "Tỉnh Gunma công bố kế hoạch đổi mới sáng tạo."
            if candidate == exact else "Chương trình đổi mới sáng tạo diễn ra ở Osaka."
        )
        return document("probe", text, candidate.title)

    monkeypatch.setattr(collector, "_feed_candidates", feeds)
    monkeypatch.setattr(collector, "_download_candidate", download)
    documents, warnings = await collector.collect(query)
    assert downloaded == [exact.url, short.url]
    assert [item.title for item in documents] == [exact.title]
    assert not warnings


def test_broad_company_news_excludes_school_match_without_excluding_sponsorship():
    match = document(
        "school-game", "THPT FPT vào bán kết bóng rổ sau khi đánh bại trường bạn.",
        "THPT FPT vào bán kết bóng rổ",
    ).model_copy(update={"country": "VN"})
    sponsor = document(
        "sponsorship", "FPT ký hợp đồng tài trợ giải bóng rổ học sinh.",
        "FPT ký hợp đồng tài trợ giải bóng rổ học sinh",
    ).model_copy(update={"country": "VN"})
    round_only = document(
        "school-round", "Tại Hà NộiTHPT FPT Tây Hà Nội thi đấu bán kết giải bóng rổ trẻ.",
        "Bán kết nam: FPT Tây Hà Nội gặp Cầu Giấy",
    ).model_copy(update={"country": "VN"})
    query = plan_news_query("Trong kho tin đã lưu, FPT có tin gì mới?", context_as_of=NOW)
    general = retrieve_news(query, [match, round_only, sponsor])
    assert [d.id for d in general.documents] == ["sponsorship"]
    sports = plan_news_query("Tin bóng rổ học sinh của FPT", context_as_of=NOW)
    assert "school-round" in {d.id for d in retrieve_news(sports, [round_only, sponsor]).documents}


@pytest.mark.asyncio
async def test_no_event_evidence_says_unverified_instead_of_returning_unrelated_news():
    source = document("product", "NVIDIA introduced a research tool for 6G networks.")
    query = plan_news_query(QUESTION, context_as_of=NOW)
    result = NewsService().answer(query, [source])
    result["_news_discovery"] = {"mode": "live", "effective_mode": "live", "status": "failed",
                                  "attempted": True, "counts": {}}

    class Disabled:
        def enabled(self):
            return False

    final = await synthesize_news_result(QUESTION, result, Disabled(), user_id="test")
    assert final["claims"] == []
    assert "Chưa xác minh được thông tin bạn nêu" in final["answer"]
    assert "6G" not in final["answer"]
    assert final["status"] == "insufficient_evidence"


def test_foreign_name_does_not_change_domestic_issuer_rules():
    query = plan_news_query("Tin FPT mới nhất", context_as_of=NOW)
    assert SOURCE_BY_ID["fpt"].origin_group == "fpt-group"
    unrelated = document("other", "NVIDIA lost 15 billion dollars.")
    assert not retrieve_news(query, [unrelated]).documents


def test_bounded_excerpt_retains_secondary_subject_at_end_without_joining_sentences():
    text = ("Other company reports a financial development. " * 90
            + "NVIDIA CEO Jensen Huang lost 15 billion dollars in personal wealth.")
    retained = _retained_excerpt(text)
    assert len(retained) <= 2000
    assert "Phần giữa bài đã được lược" in retained
    assert "NVIDIA CEO Jensen Huang lost 15 billion dollars in personal wealth." in retained
    assert retained.splitlines()[0] in text and retained.splitlines()[-1] in text
    assert _retained_excerpt(text) == retained
    assert _retained_excerpt("Short exact source.") == "Short exact source."


def test_verified_body_after_recommendation_cards_remains_eligible():
    retained = (
        "Other company news. - 06-11-2026NVIDIA launches a tool "
        "- 05-11-2026NVIDIA research updates\n"
        "Main body about another subject.\n"
        "NVIDIA CEO lost 15 billion dollars in personal wealth."
    )
    wanted = document("body-after-cards", retained, "Other companies lose wealth")
    query = plan_news_query(QUESTION, context_as_of=NOW)
    assert [d.id for d in retrieve_news(query, [wanted]).documents] == [wanted.id]
    # Mere recommendations do not make an otherwise unrelated article valid.
    unrelated = document("cards-only", retained.split("\n")[:1][0], "Other companies")
    assert not retrieve_news(query, [unrelated]).documents


def _recovered_focus(phrase, topics=(), *, mode="saved"):
    return news_request_from_task(
        QueryTask(
            task_id="news", service="news", operation="verify",
            interpreted_question=f"Tin đã lưu về {phrase}",
            entities=[{"mention": "FPT", "ticker": "FPT", "entity_id": "FPT"}],
            constraints={"event": phrase, "topics": list(topics), "source_mode": mode},
        ),
        as_of=NOW, require_literal_event=True,
    )


@pytest.mark.parametrize("text", [
    "FPT công bố tin về giá cổ phiếu và tiến độ kinh doanh.",
    "FPT AI Factory mở rộng hạ tầng. Một sản phẩm khác nhận giải thưởng ở hạng mục AI.",
    "FPT AI Factory được vinh danh trong lễ trao giải nhưng bài viết không nêu hạng mục cụ thể.",
    "FPT AI Factory mở rộng hạ tầng và có hạng mục xây mới.",
])
def test_recovered_award_declines_unrelated_issuer_news_or_missing_category(text):
    query = _recovered_focus("FPT AI Factory", ["giải thưởng", "hạng mục"])
    source = document("company-news", text, "Bản tin FPT")
    result = NewsService().answer(query, [source])
    assert result["status"] == "insufficient_evidence"
    assert not result["claims"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("phrase", "topics", "quote"), [
    ("FPT AI Factory", ["giải thưởng", "hạng mục"],
     "FPT AI Factory được vinh danh ở hạng mục Sáng tạo AI xuất sắc."),
    ("trung tâm dữ liệu Sao Mai", [],
     "FPT khai trương trung tâm dữ liệu Sao Mai để phục vụ khách hàng miền Trung."),
])
async def test_recovered_topic_cites_only_direct_passages(phrase, topics, quote):
    query = _recovered_focus(phrase, topics)
    unrelated = "FPT công bố một sự kiện khác cùng ngày."
    source = document("direct-evidence", f"{unrelated} {quote}", "Bản tin FPT")
    result = NewsService().answer(query, [source])
    assert result["status"] == "success"
    assert [claim["statement"] for claim in result["claims"]] == [quote]
    result["_news_discovery"] = {"mode": "snapshot", "effective_mode": "snapshot"}

    class Disabled:
        def enabled(self):
            return False

    final = await synthesize_news_result(query.question, result, Disabled(), user_id="test")
    assert "Số tiền bạn nhớ" not in final["answer"]
    assert "Nguồn liên quan đến thông tin cần kiểm chứng" in final["answer"]
    assert quote in final["answer"] and unrelated not in final["answer"]


def test_recovered_search_variants_focus_on_literal_topic():
    query = _recovered_focus("FPT AI Factory", ["giải thưởng"], mode="live")
    variants = LiveNewsCollector._search_queries(query, query.question, [])
    assert 2 <= len(variants) <= 4
    assert all('"FPT AI Factory"' in variant for variant in variants)
    assert all("latest news" not in variant for variant in variants)
