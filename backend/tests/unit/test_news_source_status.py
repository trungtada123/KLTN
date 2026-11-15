"""Source modes and no-update notices describe exactly what was checked."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.api.v1.news_query import unavailable
from app.contexts.news.application.source_status import discovery_outcome, source_status_lines
from app.contexts.query.application.news_synthesis import (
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
    assert "đã cập nhật web" in text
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
    assert "chưa đầy đủ" in " ".join(source_status_lines(status))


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
    assert "chưa thể kết luận" in " ".join(source_status_lines(outcome))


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
async def test_llm_outage_preserves_sources_and_labels_both_partial_discovery_and_fallback():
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
    assert "cập nhật web chưa thực hiện được" in final["answer"]
    assert "Mô hình đang gián đoạn" in final["answer"]
    assert "https://example.org/outcome" in final["answer"]
    assert "private error" not in final["answer"]


@pytest.mark.asyncio
async def test_rejected_ai_edit_is_visible_but_source_facts_are_not_discarded():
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
    assert "Bản tổng hợp AI chưa đạt kiểm tra bằng chứng" in final["answer"]
    assert "999999" not in final["answer"]
    assert "https://example.org/old" in final["answer"]
