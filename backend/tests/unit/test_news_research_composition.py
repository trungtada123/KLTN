"""Research answers change depth without dropping source/version constraints."""

from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from app.contexts.query.application.news_synthesis import (
    _render_edit,
    _validate_edit,
    compose_rules,
    evidence_facts,
    synthesize_news_result,
)
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    GeminiUnavailable,
    news_synthesis_request_data,
)


def research_result():
    rows = [
        ("old", "2026-10-01T02:00:00Z", "FPT đăng ký mua 100 cổ phiếu trong đợt DR-26/01."),
        (
            "update",
            "2026-10-15T02:00:00Z",
            "FPT điều chỉnh đăng ký còn 80 cổ phiếu trong đợt DR-26/01.",
        ),
        ("outcome", "2026-11-01T02:00:00Z", "FPT báo cáo đã mua 70 cổ phiếu trong đợt DR-26/01."),
    ]
    claims = []
    for identity, published, statement in rows:
        claims.append(
            {
                "id": f"claim-{identity}",
                "statement": statement,
                "claim_type": "fact",
                "status": "reported",
                "support_status": "reported",
                "ticker": "FPT",
                "event_id": "verified-DR-26/01",
                "event_status": "unknown",
                "evidence": [
                    {
                        "source_document_id": identity,
                        "source_hash": "a" * 64,
                        "source_url": f"https://example.org/{identity}",
                        "source": "Nguồn A",
                        "quote": statement,
                        "published_at": published,
                        "available_at": published,
                        "char_start": 0,
                        "char_end": len(statement),
                    }
                ],
            }
        )
    return {
        "trace_id": "tr-research",
        "answer": "Uncomposed",
        "claims": claims,
        "warnings": [],
        "status": "success",
        "dataset_snapshot_id": "research-frozen",
        "_news_research": {
            "mode": "evolution",
            "groups": [
                {
                    "group_id": "event:verified-DR-26/01",
                    "has_linked_history": True,
                    "history_truncated": False,
                    "source_document_ids": [x[0] for x in rows],
                    "timeline": [
                        {
                            "source_document_id": identity,
                            "published_at": published,
                            "role": "historical" if index < 2 else "latest",
                        }
                        for index, (identity, published, _statement) in enumerate(rows)
                    ],
                }
            ],
        },
    }


def test_latest_is_brief_but_keeps_every_source_and_source_count():
    data = research_result()
    data["_news_research"]["mode"] = "latest"
    facts = evidence_facts(data)
    brief = compose_rules(data, facts, question="Tin FPT mới nhất")
    legacy = compose_rules(data, facts)
    assert "3 bài từ 1 nguồn xuất bản" in brief
    assert brief.count("### ") < legacy.count("### ")
    for identity in ("old", "update", "outcome"):
        assert f"https://example.org/{identity}" in brief
    assert "xác nhận độc lập" in brief
    assert "Ý nghĩa và điều cần theo dõi" not in brief


def test_history_facts_are_annotated_in_projection_without_mutating_claims():
    data = research_result()
    before = deepcopy(data["claims"])
    facts = evidence_facts(data)
    assert [fact["research_role"] for fact in facts] == ["historical", "historical", "latest"]
    projected = news_synthesis_request_data("Diễn biến FPT", facts)["facts"]
    assert projected[0]["research_role"] == "historical"
    assert data["claims"] == before


def test_chronology_shows_previous_registration_adjustment_and_result_separately():
    data = research_result()
    # Input order must not become source chronology.
    data["claims"] = list(reversed(data["claims"]))
    answer = compose_rules(data, evidence_facts(data), question="Diễn biến giao dịch FPT")
    timeline = answer.split("### Diễn biến từ nguồn đã lưu", 1)[1]
    assert (
        timeline.index("01/10/2026") < timeline.index("15/10/2026") < timeline.index("01/11/2026")
    )
    assert "đăng ký mua 100" in answer and "còn 80" in answer and "đã mua 70" in answer
    assert "thông tin lịch sử" in answer
    assert "Nguồn đăng sau không tự xác nhận trạng thái ở hiện tại" in answer


def test_missing_previous_view_is_not_replaced_with_oldest_publication_date():
    data = research_result()
    data["_news_research"].update(compare_previous=True, comparison_baseline=None)
    answer = compose_rules(
        data, evidence_facts(data), question="So với lần xem trước FPT có gì mới?"
    )
    assert "Chưa có mốc đọc trước" in answer
    assert "tổng hợp đầu" in answer
    assert "Mốc đối chiếu là lần đọc đã lưu" not in answer


def test_owned_baseline_remains_distinct_from_publication_and_collection():
    data = research_result()
    data["_news_research"].update(
        compare_previous=True,
        comparison_baseline={
            "as_of": "2026-10-20T02:00:00Z",
            "snapshot_id": "owned-previous",
            "new_document_ids": ["outcome"],
        },
    )
    facts = evidence_facts(data)
    assert [fact["new_since_baseline"] for fact in facts] == [False, False, True]
    answer = compose_rules(data, facts, question="So với lần xem trước FPT có gì mới?")
    assert "lần đọc đã lưu ngày 20/10/2026" in answer
    assert "không tự chứng minh sự kiện vừa xảy ra" in answer


def test_unknown_history_and_unlinked_projects_do_not_become_completed_chain():
    data = research_result()
    data["_news_research"].update(missing_linked_history=True, unlinked_document_ids=["outcome"])
    answer = compose_rules(data, evidence_facts(data), question="Diễn biến dự án FPT thế nào?")
    assert "Chưa tìm thấy cập nhật không có nghĩa" in answer
    assert "cùng doanh nghiệp không đủ" in answer


def test_impact_uses_sourced_premise_and_conditional_followup_not_immediate_profit():
    data = research_result()
    data["_news_research"]["mode"] = "impact"
    for claim in data["claims"]:
        claim["statement"] = "FPT công bố kế hoạch hợp tác dự kiến, chưa ký hợp đồng chính thức."
        claim["evidence"][0]["quote"] = claim["statement"]
    answer = compose_rules(
        data, evidence_facts(data), question="Hợp tác FPT ảnh hưởng lợi nhuận ra sao?"
    )
    assert "Dữ kiện làm căn cứ" in answer
    assert "https://example.org/old" in answer
    assert "còn phụ thuộc" in answer
    assert "báo cáo doanh thu, chi phí theo kỳ" in answer
    assert "chưa đủ để kết luận lợi nhuận tăng ngay" in answer


def test_accepted_editor_keeps_chronology_notes_without_legacy_report_tail():
    data = research_result()
    facts = evidence_facts(data)
    paragraphs = [
        {"text": fact["statement"], "fact_ids": [fact["id"]], "role": "answer"}
        for fact in reversed(facts)
    ]
    paragraphs = _validate_edit({"paragraphs": paragraphs}, facts)
    question = "Diễn biến giao dịch FPT"
    answer = _render_edit(
        paragraphs,
        facts,
        compose_rules(data, facts, question=question),
        question=question,
        research_context=data["_news_research"],
    )
    assert answer.index("đăng ký mua 100") < answer.index("còn 80") < answer.index("đã mua 70")
    assert "### Độ phủ" not in answer
    assert "### Cách đọc và điều cần theo dõi" not in answer


@pytest.mark.asyncio
async def test_provider_failure_keeps_source_history_and_limits_without_retry():
    data = research_result()
    original = deepcopy(data["claims"])
    gateway = type("Gateway", (), {})()
    gateway.enabled = lambda: True
    gateway.synthesize_news = AsyncMock(side_effect=GeminiUnavailable("offline"))
    final = await synthesize_news_result("Diễn biến giao dịch FPT", data, gateway, user_id="test")
    assert final["claims"] == original
    assert "news_final_synthesis_unavailable" in final["warnings"]
    assert "https://example.org/outcome" in final["answer"]
    gateway.synthesize_news.assert_awaited_once()
