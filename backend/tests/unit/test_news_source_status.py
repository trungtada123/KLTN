"""Source modes and no-update notices describe exactly what was checked."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.api.v1.news_query import unavailable
from app.contexts.news.application.source_status import (
    dated_publisher_answer_supported,
    discovery_outcome,
    source_status_lines,
)


@pytest.mark.parametrize("question,force,day,status,expected", [
    ("Theo CafeF ngày 04/12/2026, dự án đã chốt gì?", False, 4, "success", True),
    ("Theo CafeF ngày 04/12/2026, hãy tìm thêm trên web.", False, 4, "success", False),
    ("Theo CafeF ngày 04/12/2026, dự án đã chốt gì?", True, 4, "success", False),
    ("Theo CafeF ngày 03/12/2026, dự án đã chốt gì?", False, 3, "success", False),
    ("Theo CafeF ngày 04/12/2026, dự án đã chốt gì?", False, 4, "partial", False),
])
def test_dated_publisher_completion_requires_same_day_cited_evidence(question, force, day, status, expected):
    from datetime import date

    url = "https://cafef.vn/mot-bai-bao.chn"
    result = {
        "status": status, "answer": f"Đã phê duyệt. [Nguồn]({url})",
        "claims": [{"evidence": [{"url": url, "published_at": "2026-12-03T19:00:00+00:00",
                                  "quote": "đã phê duyệt"}]}],
    }
    assert dated_publisher_answer_supported(
        result, source_ids=["cafef"], requested_day=date(2026, 12, day), question=question, force_refresh=force,
    ) is expected
from app.contexts.query.application.news_synthesis import (
    _final_source_status,
    _research_notices,
    compose_rules,
    evidence_facts,
    synthesize_news_result,
)
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable
from test_news_research_composition import research_result


@pytest.mark.parametrize(
    "warnings",
    [
        [],
        [
            "Some articles have no verified publisher publication date; the date remains unknown.",
        ],
        ["No relevant RSS or search discoveries were available."],
    ],
)
def test_zero_new_articles_or_unknown_publication_is_not_provider_failure(warnings):
    status = discovery_outcome(mode="live", historical=False, attempted=True, warnings=warnings)
    assert status["status"] == "complete"
    assert status["counts"]["new_urls"] == 0
    text = " ".join(source_status_lines(status))
    assert text == ""
    assert "không có tin mới" not in text


@pytest.mark.parametrize(
    "warnings",
    [
        ["RSS discovery failed for Vietstock."],
        [
            "Some article downloads exceeded the remaining collection time.",
        ],
        ["Original-article backfill failed for cafef: ReadTimeout."],
    ],
)
def test_source_failures_are_partial_even_when_saved_articles_can_answer(warnings):
    status = discovery_outcome(
        mode="live", historical=False, attempted=True, warnings=warnings, counts={"new_urls": 2}
    )
    assert status["status"] == "partial"
    assert status["counts"]["new_urls"] == 2
    assert "Một số nguồn chưa đọc được" in " ".join(source_status_lines(status))


def test_revisions_reused_and_new_urls_remain_separate():
    outcome = discovery_outcome(
        mode="live",
        historical=False,
        attempted=True,
        counts={"new_urls": 1, "new_versions": 2, "reused_incoming": 3, "saved_versions": 3},
        collector_stats={"reused_cached": 4},
    )
    assert outcome["counts"] == {"new_urls": 1, "new_versions": 2, "reused": 7, "saved_versions": 3}


def test_all_provider_failure_is_failed_not_a_successful_empty_update():
    outcome = discovery_outcome(mode="live", historical=False, attempted=True,
        collector_stats={"attempted_discovery_provider_count": 6,
            "successful_discovery_provider_count": 0, "discovery_failures": 6})
    assert outcome["status"] == "failed"
    assert "Chưa cập nhật được tin trên web" in " ".join(source_status_lines(outcome))


@pytest.mark.parametrize(
    "warning,expected",
    [
        ("news_storage_unavailable", "lỗi truy cập dữ liệu"),
        ("news_snapshot_not_found", "Không tìm thấy bộ nguồn"),
        ("news_snapshot_integrity_failed", "kiểm tra toàn vẹn chưa đạt"),
    ],
)
def test_storage_or_snapshot_error_is_not_reported_as_absence_of_news(warning, expected):
    result = unavailable(SimpleNamespace(dataset_snapshot_id=None), warning)
    assert expected in result["answer"]
    assert result["claims"] == []
    assert result["warnings"] == [warning]


@pytest.mark.parametrize("historical,expected", [(False, "not_requested"), (True, "historical")])
def test_snapshot_and_past_modes_explicitly_state_no_web(historical, expected):
    status = discovery_outcome(mode="snapshot", historical=historical, attempted=False)
    assert status["status"] == expected
    assert "không tìm" in " ".join(source_status_lines(status))


@pytest.mark.parametrize("status", ["partial", "failed", "not_requested", "complete"])
def test_no_selected_new_source_is_qualified_by_actual_collection_status(status):
    context = {
        "compare_previous": True,
        "missing_linked_history": True,
        "unlinked_document_ids": ["old"],
        "source_status": {"status": status},
        "comparison_baseline": {"as_of": "2026-11-07T00:00:00Z", "snapshot_id": "owned"},
        "new_document_ids": [],
    }
    text = " ".join(_research_notices("So với lần xem trước FPT có gì mới?", [], context))
    assert "chưa đủ các mốc nguồn liên kết" not in text
    assert "cùng doanh nghiệp không đủ" not in text
    if status in {"partial", "failed"}:
        assert "chưa thể kết luận không có tin mới" in text
    elif status == "not_requested":
        assert "không kiểm tra tin mới trên web" in text
    else:
        assert "trong phạm vi đã kiểm" in text


def test_missing_previous_read_is_not_missing_linked_event_history():
    context = {"compare_previous": True, "missing_linked_history": True}
    text = " ".join(_research_notices("So với lần xem trước FPT có gì mới?", [], context))
    assert "Chưa có mốc đọc trước" in text
    assert "chưa đủ các mốc nguồn liên kết" not in text
    assert "không có tin mới" not in text


def test_explicit_history_request_keeps_history_limit_even_with_prior_read_comparison():
    context = {"compare_previous": True, "missing_linked_history": True}
    text = " ".join(
        _research_notices(
            "So với lần xem trước, diễn biến dự án FPT từ lúc công bố thế nào?", [], context
        )
    )
    assert "chưa đủ các mốc nguồn liên kết" in text


def test_newly_captured_old_publication_is_not_described_as_new_event():
    result = research_result()
    result["_news_research"].update(
        compare_previous=True,
        comparison_baseline={"as_of": "2026-11-07T00:00:00Z", "snapshot_id": "owned"},
        new_document_ids=["old"],
        source_status={"status": "complete"},
    )
    text = compose_rules(
        result, evidence_facts(result), question="So với lần xem trước FPT có gì mới?"
    )
    assert "01/10/2026" in text
    assert "không tự chứng minh sự kiện vừa xảy ra" in text
    assert "ngày đăng và diễn biến thực tế vẫn được ghi riêng" in text


def test_annotation_update_is_not_misrepresented_as_a_new_article():
    from datetime import UTC, datetime

    from app.api.v1.query import _news_evidence_changes

    boundary = datetime(2026, 11, 7, tzinfo=UTC)
    changes = _news_evidence_changes([{"evidence": [
        {"source_document_id": "old", "available_at": "2026-11-01T00:00:00Z",
         "annotation_known_at": "2026-11-08T00:00:00Z"},
        {"source_document_id": "new", "available_at": "2026-11-08T00:00:00Z",
         "annotation_known_at": "2026-11-08T00:00:00Z"},
    ]}], boundary)
    assert changes == {"new_document_ids": ["new"], "updated_annotation_ids": ["old"]}
    text = " ".join(_research_notices("So với lần xem trước FPT có gì mới?", [], {
        "compare_previous": True, "comparison_baseline": {"as_of": boundary.isoformat(),
        "snapshot_id": "owned"}, "new_document_ids": [], "updated_annotation_ids": ["old"],
        "source_status": {"status": "not_requested"},
    }))
    assert "không phải bài mới" in text
    assert "chưa có phiên bản mới" not in text


@pytest.mark.asyncio
async def test_llm_outage_preserves_sources_and_keeps_method_failure_in_diagnostics():
    result = research_result()
    original = deepcopy(result["claims"])
    result["_news_discovery"] = discovery_outcome(
        mode="live", historical=False, attempted=True, failed=True
    )
    gateway = SimpleNamespace(
        enabled=lambda: True,
        synthesize_news=AsyncMock(side_effect=GeminiUnavailable("private error")),
    )
    final = await synthesize_news_result("Diễn biến FPT", result, gateway, user_id="test")
    assert final["claims"] == original
    assert "Chưa cập nhật được tin trên web" not in final["answer"]
    assert final["_news_discovery"]["status"] == "failed"
    assert "news_final_synthesis_unavailable" in final["warnings"]
    assert "Cách tổng hợp" not in final["answer"]
    assert "https://example.org/outcome" in final["answer"]
    assert "private error" not in final["answer"]


@pytest.mark.asyncio
async def test_rejected_ai_edit_remains_diagnostic_while_source_facts_are_retained():
    result = research_result()
    result["_news_discovery"] = discovery_outcome(
        mode="snapshot", historical=False, attempted=False
    )
    gateway = SimpleNamespace(
        enabled=lambda: True,
        synthesize_news=AsyncMock(
            return_value={
                "paragraphs": [
                    {
                        "text": "FPT đã mua 999999 cổ phiếu.",
                        "role": "answer",
                        "fact_ids": ["fact_old"],
                    }
                ]
            }
        ),
    )
    final = await synthesize_news_result("Diễn biến FPT", result, gateway, user_id="test")
    assert "news_final_synthesis_rejected" in final["warnings"]
    assert "Cách tổng hợp" not in final["answer"]
    assert "999999" not in final["answer"]
    assert "https://example.org/old" in final["answer"]


def test_collection_telemetry_stays_in_trace_instead_of_answer():
    result = research_result()
    result["answer"] = "Thông tin có nguồn."
    result["warnings"] = ["news_final_synthesis_rules"]
    outcome = discovery_outcome(mode="live", historical=False, attempted=True)
    outcome["cited_versions"] = {"total": 4, "collected_this_turn": 4, "previously_saved": 0}
    result["_news_discovery"] = deepcopy(outcome)

    final = _final_source_status(result)

    assert final["answer"] == "Thông tin có nguồn."
    assert final["_news_discovery"] == outcome
    assert final["warnings"] == ["news_final_synthesis_rules"]


def test_finished_verification_keeps_missing_amount_limit_without_running_heading():
    result = research_result()
    result["answer"] = "### Tin đáng chú ý\n\nCác nguồn liên quan."
    result["_news_discovery"] = {"status": "complete"}
    result["_news_search_focus"] = {
        "verification": True, "unverified_amount_literals": ["15 tỷ đô"],
    }

    final = _final_source_status(result)

    assert "Chưa xác minh được số tiền bạn nêu." in final["answer"]
    assert "Nguồn liên quan đến thông tin cần kiểm chứng" in final["answer"]
    assert "Đang đối chiếu" not in final["answer"]


@pytest.mark.parametrize("discovery_status", ["partial", "failed"])
def test_historical_supported_answer_keeps_auxiliary_source_errors_only_in_trace(discovery_status):
    result = research_result()
    answer = "Cổ tức năm 2024 là 20% bằng cổ phiếu."
    result["answer"] = answer
    result["_news_answer_coverage"] = {"dividend_amount": ["claim-old"]}
    result["warnings"] = ["RSS discovery failed for Vietstock."]
    result["_news_discovery"] = {"status": discovery_status, "attempted": True}
    before = deepcopy(result)

    final = _final_source_status(result, question="HPG đổi phương án cổ tức 2024 thế nào?")

    assert final["answer"] == answer
    assert final["claims"] == before["claims"]
    assert final["warnings"] == before["warnings"]
    assert final["_news_discovery"] == before["_news_discovery"]


@pytest.mark.parametrize(("question", "scope"), [
    ("FPT có tin gì trong 48 giờ qua?", "48 giờ qua"),
    ("Tin FPT trong 48h", "48 giờ qua"),
    ("FPT news in the last 2 days", "2 ngày qua"),
    ("Hôm nay FPT có tin gì?", "hôm nay"),
    ("Hôm qua FPT có tin gì?", "hôm qua"),
    ("FPT news yesterday?", "hôm qua"),
    ("Tin FPT đăng lúc 19 giờ hôm qua có gì?", "hôm qua"),
    ("Tin mới nhất về FPT", "mới nhất"),
])
@pytest.mark.parametrize("discovery_status", ["partial", "failed"])
def test_latest_news_keeps_exact_freshness_limit_even_with_supported_saved_facts(
    question, scope, discovery_status,
):
    result = research_result()
    result["answer"] = "Thông tin đã lưu có nguồn."
    result["_news_discovery"] = {"status": discovery_status}

    final = _final_source_status(result, question=question)

    assert scope in final["answer"]
    assert "Chưa" in final["answer"]
    assert "Thông tin đã lưu có nguồn." in final["answer"]


def test_failed_refresh_without_any_answer_keeps_failure_not_absence_of_news():
    result = research_result()
    result["claims"] = []
    result["status"] = "insufficient_evidence"
    result["answer"] = "Chưa tìm được bài phù hợp."
    result["_news_discovery"] = {"status": "failed"}

    final = _final_source_status(result, question="Cổ tức FPT năm 2024?")

    assert "Chưa cập nhật được tin trên web" in final["answer"]
    assert "không có tin mới" not in final["answer"]


def test_market_fact_alone_cannot_hide_failure_to_collect_news():
    result = research_result()
    result["claims"] = [{
        "claim_type": "market_metric", "statement": "Giá đã có nguồn.",
        "evidence": [{"source_document_id": "market:ssi"}],
    }]
    result["answer"] = "Giá cổ phiếu đã có nguồn."
    result["_news_discovery"] = {"status": "failed"}

    final = _final_source_status(result, question="Giá và thông báo cổ tức 2024 của FPT?")

    assert "Chưa cập nhật được tin trên web" in final["answer"]


@pytest.mark.asyncio
async def test_missing_actual_payment_stays_next_to_payment_date_without_general_source_notice():
    result = research_result()
    [payment] = result["claims"][:1]
    payment["statement"] = "Ngày thanh toán dự kiến là 22/10/2025."
    payment["evidence"][0]["quote"] = payment["statement"]
    result["claims"] = [payment]
    result["_news_discovery"] = {"status": "partial", "attempted": True}
    result["_news_answer_coverage"] = {"payment_date": [payment["id"]], "actual_payment": []}
    result["status"] = "partial"
    result["warnings"] = ["news_answer_coverage_incomplete", "RSS discovery failed for Vietstock."]

    final = await synthesize_news_result(
        "Cổ tức năm 2024 dự kiến trả ngày nào và có xác nhận đã trả chưa?",
        result, SimpleNamespace(enabled=lambda: False), user_id="test",
    )

    assert "22/10/2025" in final["answer"]
    assert "chưa xác nhận cổ tức đã được thanh toán" in final["answer"]
    assert "Một số nguồn chưa đọc được" not in final["answer"]
    assert "news_answer_coverage_incomplete" in final["warnings"]
    assert "RSS discovery failed for Vietstock." in final["warnings"]
