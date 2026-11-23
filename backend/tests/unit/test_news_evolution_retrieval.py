"""Chronological retrieval fixtures; invented examples, never actual reporting."""

from datetime import UTC, datetime, timedelta

from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.domain.models import NewsDocument, NewsQueryFocus
from app.contexts.news.infrastructure.retrieval import retrieve_news

AS_OF = datetime(2026, 11, 8, 12, tzinfo=UTC)


def article(key, text, days, *, event_id=None, **updates):
    published = AS_OF - timedelta(days=days)
    return NewsDocument(
        id=key,
        source_id="fixture-publisher",
        source_name="Controlled publisher",
        source_type="media",
        canonical_url=f"https://example.invalid/fixture/{key}.html",
        title=text[:110],
        text=text,
        published_at=published,
        first_seen_at=published + timedelta(minutes=1),
        ingested_at=published + timedelta(minutes=1),
        available_at=published + timedelta(minutes=1),
        tickers=["FPT"],
        event_id=event_id,
    ).model_copy(update=updates)


def evolution_query(**updates):
    return plan_news_query("Diễn biến tin FPT", context_as_of=AS_OF).model_copy(update=updates)


def test_evolution_keeps_three_same_publisher_stages_outside_recent_window():
    initial = article("old", "FPT công bố dự án TEST-26.", 45, event_id="test-26")
    revision = article("change", "FPT điều chỉnh dự án TEST-26.", 25, event_id="test-26")
    final = article("final", "FPT hủy dự án TEST-26.", 1, event_id="test-26")
    response = retrieve_news(evolution_query(), [final, initial, revision])
    assert [doc.id for doc in response.documents] == ["old", "change", "final"]
    group = response.research_context["groups"][0]
    assert group["source_document_ids"] == ["old", "change", "final"]
    assert [entry["role"] for entry in group["timeline"]] == [
        "historical",
        "historical",
        "latest",
    ]
    assert group["has_linked_history"] and not group["history_truncated"]


def test_named_old_history_is_not_suppressed_by_a_coarse_recent_news_match():
    initial = article("factory-plan", "FPT NVIDIA AI Factory Vietnam announced investment.",
                      300, event_id="factory")
    operating = article("factory-operation", "FPT NVIDIA AI Factory Vietnam started service.",
                        200, event_id="factory")
    recent = article("factory-award", "FPT AI Factory nhận giải thưởng mới.", 1)
    question = "Diễn biến FPT AI Factory hợp tác NVIDIA tại Việt Nam như thế nào?"
    request = plan_news_query(question, context_as_of=AS_OF)
    selected = retrieve_news(request, [initial, operating, recent])
    assert {"factory-plan", "factory-operation"} <= {d.id for d in selected.documents}
    assert any(g["has_linked_history"] for g in selected.research_context["groups"])
    latest = plan_news_query("Tin FPT AI Factory mới nhất", context_as_of=AS_OF)
    latest_ids = {d.id for d in retrieve_news(latest, [initial, operating, recent]).documents}
    assert "factory-plan" not in latest_ids
    previous = plan_news_query(
        "So với lần xem trước FPT AI Factory có gì mới?", context_as_of=AS_OF,
    )
    previous_ids = {d.id for d in retrieve_news(previous, [initial, operating, recent]).documents}
    assert "factory-plan" not in previous_ids


def test_exact_project_partner_update_keeps_its_own_source_group():
    initial = article("plan", "FPT NVIDIA AI Factory Vietnam announced investment.", 300,
                      event_id="factory")
    operating = article("operation", "FPT NVIDIA AI Factory Vietnam started service.", 200,
                        event_id="factory")
    update = article("upgrade", "FPT NVIDIA AI Factory deployed new GPUs.", 20)
    recap = article("recap", "FPT NVIDIA AI Factory was announced last year.", 2,
                    title="FPT announces general technology strategy")
    unrelated = article("award", "FPT AI Factory nhận giải thưởng mới.", 1)
    request = evolution_query(
        window_start=AS_OF - timedelta(days=366),
        search_focus=NewsQueryFocus(event_anchors=("AI Factory", "NVIDIA")),
    )
    response = retrieve_news(request, [initial, operating, update, unrelated, recap])
    assert [doc.id for doc in response.documents] == ["plan", "operation", "upgrade"]
    assert response.research_context["unlinked_document_ids"] == ["upgrade"]


def test_unannotated_explicit_source_program_reference_connects_stages():
    original = article(
        "registered",
        "FPT công bố chương trình DR-26/01. Ông An đăng ký mua 10 triệu cổ phiếu.",
        29,
    )
    outcome = article(
        "purchased",
        "Kết quả chương trình DR-26/01: ông An đã mua 6 triệu cổ phiếu FPT.",
        1,
    )
    response = retrieve_news(evolution_query(), [outcome, original])
    assert [doc.id for doc in response.documents] == ["registered", "purchased"]
    group = response.research_context["groups"][0]
    assert any("dr-26/01" in basis for basis in group["link_basis"])
    assert all(doc.event_id is None for doc in response.documents)
    assert all(doc.event_id is None for doc in (original, outcome))


def test_multiple_project_references_do_not_join_distinct_events():
    first = article("one", "FPT công bố dự án SAO-26.", 1)
    other = article(
        "two",
        "FPT hoàn thành dự án MÂY-26. Đây không phải dự án SAO-26.",
        1,
    )
    response = retrieve_news(evolution_query(), [first, other])
    groups = response.research_context["groups"]
    assert len(groups) == 2
    assert all(len(group["source_document_ids"]) == 1 for group in groups)
    assert response.research_context["missing_linked_history"]


def test_same_program_different_traders_cannot_be_one_transaction_history():
    one = article(
        "trader-a", "FPT công bố chương trình DR-26/01. Ông Nguyễn Văn An đăng ký mua cổ phiếu.",
        29,
    )
    other = article(
        "trader-b", "Trong chương trình DR-26/01, ông Lê Văn Bình đã mua cổ phiếu FPT.", 1,
    )
    groups = retrieve_news(evolution_query(), [one, other]).research_context["groups"]
    assert len(groups) == 1
    assert groups[0]["source_document_ids"] == ["trader-b"]
    assert not groups[0]["has_linked_history"]


def test_same_issuer_without_a_source_reference_is_not_event_linkage():
    contract = article("contract", "FPT công bố hợp tác phát triển phần mềm.", 2)
    award = article("award", "FPT nhận giải thưởng về dịch vụ.", 1)
    response = retrieve_news(evolution_query(), [contract, award])
    assert len(response.research_context["groups"]) == 2
    assert response.research_context["missing_linked_history"]


def test_explicitly_asked_old_project_is_retained_beside_recent_unrelated_project():
    old = article("old-project", "FPT công bố dự án SAO-26.", 40)
    recent = article("new-project", "FPT công bố dự án MAY-26.", 1)
    request = plan_news_query(
        "Diễn biến dự án SAO-26 và MAY-26 của FPT có phải cùng một việc?",
        context_as_of=AS_OF,
    )
    response = retrieve_news(request, [old, recent])
    assert {doc.id for doc in response.documents} == {"old-project", "new-project"}
    assert len(response.research_context["groups"]) == 2
    assert all(not group["has_linked_history"] for group in response.research_context["groups"])


def test_source_revisions_retain_original_even_when_superseded():
    initial = article("original", "FPT công bố kế hoạch hợp tác.", 40)
    changed = article(
        "revision",
        "FPT đã dừng kế hoạch hợp tác.",
        1,
        canonical_url=initial.canonical_url,
        supersedes=[initial.id],
    )
    response = retrieve_news(evolution_query(), [changed, initial])
    assert [doc.id for doc in response.documents] == ["original", "revision"]
    assert any(
        "revision" in value for value in response.research_context["groups"][0]["link_basis"]
    )


def test_late_known_unknown_date_or_future_annotation_cannot_create_history():
    old = article("old", "FPT công bố kế hoạch.", 45, event_id="known")
    late = article(
        "late",
        "FPT thực hiện kế hoạch.",
        1,
        event_id="known",
        available_at=AS_OF + timedelta(seconds=1),
    )
    unknown = article("unknown", "FPT hủy kế hoạch.", 1, event_id="known", published_at=None)
    future_annotation = article(
        "annotation",
        "FPT đang xem xét kế hoạch.",
        1,
        event_id="known",
        annotation_known_at=AS_OF + timedelta(seconds=1),
    )
    response = retrieve_news(evolution_query(), [old, late, unknown, future_annotation])
    assert [doc.id for doc in response.documents] == ["annotation"]
    assert response.documents[0].event_id is None
    assert response.research_context["missing_linked_history"]
    assert "publication_time_unknown_excluded" in response.warnings
    assert "event_annotation_not_known_as_of_ignored" in response.warnings


def test_only_old_plan_is_labelled_historical_not_current_implementation():
    plan = article("only-plan", "FPT dự kiến ký hợp đồng sau khi đàm phán.", 40)
    response = retrieve_news(evolution_query(), [plan])
    assert response.documents == [plan]
    assert response.research_context["no_recent_update"]
    assert response.research_context["missing_linked_history"]
    assert response.research_context["groups"][0]["timeline"][0]["role"] == "historical"


def test_evolution_document_budget_marks_truncation_without_losing_both_ends():
    docs = [
        article(f"stage-{i}", f"FPT công bố giai đoạn {i}.", 20 - i, event_id="stage")
        for i in range(10)
    ]
    response = retrieve_news(evolution_query(top_k=4), docs)
    assert len(response.documents) <= 4
    assert {"stage-0", "stage-9"} <= {doc.id for doc in response.documents}
    assert response.research_context["groups"][0]["history_truncated"]


def test_dividend_history_prioritizes_revision_ahead_of_other_event_endpoints():
    plan = article(
        "plan", "FPT đề xuất cổ tức năm 2025 dự kiến là 10% tiền mặt.",
        45, event_id="main-dividend",
    )
    revision = article(
        "revision",
        "FPT thông qua nghị quyết thay đổi phương án cổ tức năm 2025 thành 20% bằng cổ phiếu.",
        25, event_id="main-dividend",
    )
    notice = article(
        "notice", "FPT thông báo ngày giao dịch cổ phiếu phát hành để trả cổ tức năm 2025.",
        4, event_id="main-dividend",
    )
    reprint = article(
        "reprint", revision.text, 3, event_id="main-dividend", origin_group="other-site",
    )
    other_round = article(
        "other-round", "FPT thông báo cổ tức năm 2025 đợt 2.", 2, event_id="round-2",
    )
    other_year = article(
        "other-year", "FPT đề xuất cổ tức năm 2024 để thay đổi phương án chi trả.",
        1, event_id="main-dividend",
    )
    distractor = article("distractor", "FPT công bố kế hoạch thay đổi nhân sự năm 2025.", 1)
    query = plan_news_query(
        "Phương án cổ tức năm 2025 của FPT đã thay đổi thế nào?",
        context_as_of=AS_OF,
        top_k=3,
    )
    documents = [other_round, revision, reprint, plan, notice, distractor, other_year]
    response = retrieve_news(query, documents)

    assert [doc.id for doc in response.documents] == ["plan", "revision", "notice"]
    first_group = response.research_context["groups"][0]
    assert response.research_context["event_scope"] == "cổ tức năm 2025"
    assert first_group["focus_match"] and not first_group["history_truncated"]
    assert first_group["source_document_ids"] == ["plan", "revision", "notice"]

    wider_response = retrieve_news(query.model_copy(update={"top_k": 8}), documents)
    wider_groups = wider_response.research_context["groups"]
    assert [group["source_document_ids"] for group in wider_groups] == [
        ["plan", "revision", "notice"], ["other-round"],
    ]


def test_named_dividend_installment_and_cutoff_keep_only_the_known_program():
    first = article(
        "first", "FPT đề xuất cổ tức đợt 1 năm 2025 ở mức 10% tiền mặt.",
        4, event_id="round-1",
    )
    later = article(
        "later", "FPT thông qua nghị quyết điều chỉnh cổ tức đợt 1 năm 2025 thành 20% cổ phiếu.",
        1, event_id="round-1", available_at=AS_OF + timedelta(seconds=1),
    )
    other_round = article(
        "other", "FPT thông qua nghị quyết điều chỉnh cổ tức đợt 2 năm 2025 thành 20% cổ phiếu.",
        1, event_id="round-2",
    )
    query = plan_news_query(
        "Diễn biến cổ tức đợt 1 năm 2025 của FPT như thế nào?",
        context_as_of=AS_OF,
    )

    response = retrieve_news(query, [first, later, other_round])

    assert response.documents == [first]
    assert response.research_context["missing_linked_history"]


def test_history_of_one_project_code_prioritizes_reschedule_and_excludes_other_projects():
    original = article("first", "FPT công bố dự án SAO-26 sẽ vận hành vào tháng 6.", 40)
    revision = article("new-date", "FPT quyết định lùi lịch dự án SAO-26 sang tháng 9.", 20)
    outcome = article("result", "Dự án SAO-26 của FPT đã đi vào vận hành.", 1)
    other = article(
        "not-the-target", "FPT dời lịch dự án MÂY-26. Đây không phải dự án SAO-26.", 1,
        title="FPT dời lịch dự án MÂY-26",
    )
    other_code = article("prefix-collision", "FPT công bố dự án SAO-26/2.", 1)
    query = plan_news_query(
        "Dự án SAO-26 của FPT đổi lịch thế nào?",
        context_as_of=AS_OF,
        top_k=2,
    )

    response = retrieve_news(query, [original, outcome, other, revision, other_code])

    assert [doc.id for doc in response.documents] == ["first", "new-date"]
    assert response.research_context["event_scope"] == "SAO-26"
    [group] = response.research_context["groups"]
    assert group["history_truncated"] and group["focus_match"]

    full = retrieve_news(
        query.model_copy(update={"top_k": 8}), [original, outcome, other, revision, other_code],
    )
    assert [doc.id for doc in full.documents] == ["first", "new-date", "result"]


def test_identical_reprints_from_one_origin_are_not_historical_stages():
    first = article("first", "FPT công bố chương trình COPY-26.", 2, event_id="copy")
    reprint = article("reprint", first.text, 1, event_id="copy")
    response = retrieve_news(evolution_query(), [first, reprint])
    assert len(response.documents) == 1
    assert response.research_context["missing_linked_history"]


def test_explicit_window_does_not_use_a_newer_linked_article_after_its_end():
    initial = article("old", "FPT công bố dự án.", 20, event_id="project")
    requested = article("requested", "FPT điều chỉnh dự án.", 5, event_id="project")
    after_end = article("after-end", "FPT hủy dự án.", 1, event_id="project")
    query = evolution_query(
        explicit_window=True,
        window_start=AS_OF - timedelta(days=6),
        window_end=AS_OF - timedelta(days=4),
    )
    response = retrieve_news(query, [initial, requested, after_end])
    assert [doc.id for doc in response.documents] == ["old", "requested"]
    assert response.research_context["groups"][0]["timeline"][0]["role"] == "historical"


def test_latest_query_retains_existing_supersession_and_origin_caps():
    initial = article("old", "FPT công bố kế hoạch.", 1, event_id="plan")
    changed = article(
        "new", "FPT điều chỉnh kế hoạch.", 0.5, event_id="plan", supersedes=[initial.id]
    )
    response = retrieve_news(plan_news_query("Tin FPT", context_as_of=AS_OF), [initial, changed])
    assert response.documents == [changed]
    assert response.research_context is None
