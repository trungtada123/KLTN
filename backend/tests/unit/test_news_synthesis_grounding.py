"""Grounding gates for the structured final News/SSI composer."""

import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import app.contexts.query.infrastructure.gemini_text_to_sql as gemini_gateway_module
import pytest
from app.contexts.query.application.news_synthesis import (
    _render_edit,
    _synthesis_number_tokens,
    _validate_edit,
    compose_rules,
    evidence_facts,
    synthesize_news_result,
)
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    MAX_NEWS_SYNTHESIS_FACTS,
    MAX_NEWS_SYNTHESIS_INPUT_CHARS,
    MAX_NEWS_SYNTHESIS_REVIEW_CHARS,
    NEWS_SYNTHESIS_REVIEW_OUTPUT_RESERVE_CHARS,
    GeminiTextToSql,
    GeminiUnavailable,
    news_synthesis_request_chars,
    news_synthesis_review_request_chars,
)


def _news_result() -> dict:
    statement = "FPT công bố doanh thu 100 tỷ đồng trong báo cáo quý ngày 02/10/2026."
    return {
        "trace_id": "tr_grounded",
        "answer": "Câu trả lời cũ",
        "claims": [
            {
                "id": "claim_fpt",
                "ticker": "FPT",
                "statement": statement,
                "claim_type": "fact",
                "status": "reported",
                "support_status": "reported",
                "evidence": [
                    {
                        "source_document_id": "doc_fpt",
                        "source_hash": "a" * 64,
                        "source_url": "https://example.test/fpt",
                        "source": "CafeF",
                        "quote": statement,
                        "published_at": "2026-10-02T10:00:00+00:00",
                        "available_at": "2026-10-02T11:00:00+00:00",
                    }
                ],
            }
        ],
        "warnings": [],
        "dataset_snapshot_id": "news-grounded",
    }


@pytest.mark.parametrize(
    "text",
    [
        "FPT báo doanh thu 999 tỷ đồng.",
        "VNM báo doanh thu 100 tỷ đồng.",
        "FPT báo doanh thu 100 tỷ đồng trong năm 2027.",
        "FPT báo doanh thu 100 tỷ đồng hiện nay.",
        "FPT đã xác nhận doanh thu 100 tỷ đồng.",
        "Tin FPT là nguyên nhân khiến giá cổ phiếu tăng.",
    ],
)
def test_deterministic_gates_reject_fabricated_values_entities_time_status_and_price_cause(text):
    facts = evidence_facts(_news_result())
    candidate = {
        "paragraphs": [
            {"text": text, "fact_ids": ["f0"], "role": "answer"},
        ]
    }
    with pytest.raises(ValueError):
        _validate_edit(candidate, facts)


@pytest.mark.parametrize(
    ("source_date", "answer_date"),
    [
        ("January 2025", "tháng 1/2025"),
        ("January 2025", "tháng 01 năm 2025"),
        ("tháng 12 năm 2025", "December 2025"),
        ("01/2025", "tháng 1 năm 2025"),
        ("2025-01", "January 2025"),
    ],
)
def test_calendar_months_accept_equivalent_formats_and_preserve_source(source_date, answer_date):
    statement = f"FPT dự kiến cung cấp dịch vụ từ {source_date}."
    facts = evidence_facts(_news_result())
    facts[0]["statement"] = statement
    facts[0]["evidence"][0]["quote"] = statement
    paragraph = {
        "text": f"FPT dự kiến cung cấp dịch vụ từ {answer_date}.",
        "fact_ids": ["f0"],
        "role": "answer",
    }

    assert _validate_edit({"paragraphs": [paragraph]}, facts) == [paragraph]
    assert facts[0]["evidence"][0]["quote"] == statement


@pytest.mark.parametrize(
    "answer_date",
    ["tháng 2025", "tháng 0/2025", "tháng 13/2025", "tháng 2/2025", "February 2025"],
)
def test_calendar_month_requires_the_pair_even_when_the_year_and_month_exist_elsewhere(answer_date):
    facts = evidence_facts(_news_result())
    facts[0]["statement"] = (
        "FPT dự kiến cung cấp dịch vụ từ January 2025. FPT đã thông báo việc này vào February 2024."
    )
    facts[0]["evidence"][0]["quote"] = facts[0]["statement"]
    paragraph = {
        "text": f"FPT dự kiến cung cấp dịch vụ từ {answer_date}.",
        "fact_ids": ["f0"],
        "role": "answer",
    }

    with pytest.raises(ValueError, match="time"):
        _validate_edit({"paragraphs": [paragraph]}, facts)


@pytest.mark.parametrize(
    ("statement", "supported", "unsupported"),
    [
        (
            "FPT will be ready to provide services starting January 2025.",
            "Từ tháng 1/2025, FPT dự kiến sẽ cung cấp dịch vụ.",
            "FPT sẵn sàng cung cấp dịch vụ từ tháng 1/2025.",
        ),
        (
            "Sau khi hoàn thành Dung Quất 2 vào tháng 9/2025, sản lượng thép sẽ tăng.",
            "Dự án Dung Quất 2 dự kiến hoàn thành vào tháng 9/2025.",
            "Sau đó, dự án Dung Quất 2 được ghi nhận hoàn thành vào tháng 9/2025.",
        ),
        (
            "HPG đưa lò vào vận hành, tiến tới hoàn thành toàn bộ dự án trong tháng 9/2025.",
            "HPG đặt mục tiêu hoàn thành toàn bộ dự án trong tháng 9/2025.",
            "HPG đã hoàn thành toàn bộ dự án trong tháng 9/2025.",
        ),
    ],
)
def test_calendar_milestone_preserves_projected_status(statement, supported, unsupported):
    facts = evidence_facts(_news_result())
    facts[0]["statement"] = statement
    facts[0]["evidence"][0]["quote"] = statement
    paragraph = {"text": supported, "fact_ids": ["f0"], "role": "answer"}

    assert _validate_edit({"paragraphs": [paragraph]}, facts) == [paragraph]
    paragraph["text"] = unsupported
    with pytest.raises(ValueError, match="projected calendar milestone"):
        _validate_edit({"paragraphs": [paragraph]}, facts)


def test_calendar_milestone_allows_an_actual_update_for_a_previous_plan():
    facts = evidence_facts(_news_result())
    facts[0]["statement"] = "Dự án dự kiến hoàn thành vào tháng 9/2025."
    actual = "Vào tháng 9/2025, dự án đã hoàn thành."
    facts[0]["evidence"][0]["quote"] = actual
    paragraph = {"text": actual, "fact_ids": ["f0"], "role": "answer"}

    assert _validate_edit({"paragraphs": [paragraph]}, facts) == [paragraph]


@pytest.mark.parametrize("unsupported", [
    "TCBS cho biết một thành viên Hội đồng quản trị đã từ nhiệm.",
    "Một thành viên Hội đồng quản trị của TCBS đã rời chức vụ.",
    "TCBS đã chấp thuận đơn từ nhiệm của một thành viên Hội đồng quản trị.",
])
def test_board_resignation_request_does_not_establish_approval_or_departure(unsupported):
    facts = evidence_facts(_news_result())
    request = "TCBS vừa công bố nhận được đơn từ nhiệm Thành viên HĐQT."
    facts[0]["statement"] = request
    facts[0]["evidence"][0]["quote"] = request
    paragraph = {"text": unsupported, "fact_ids": ["f0"], "role": "answer"}

    with pytest.raises(ValueError, match="board resignation request"):
        _validate_edit({"paragraphs": [paragraph]}, facts)

    paragraph["text"] = "TCBS cho biết một thành viên Hội đồng quản trị đã xin từ nhiệm."
    assert _validate_edit({"paragraphs": [paragraph]}, facts) == [paragraph]

    facts[0]["evidence"][0]["quote"] = unsupported
    paragraph["text"] = unsupported
    assert _validate_edit({"paragraphs": [paragraph]}, facts) == [paragraph]


def test_direct_answer_requires_known_fact_ids_and_every_source():
    facts = evidence_facts(_news_result())
    with pytest.raises(ValueError, match="uncited"):
        _validate_edit(
            {
                "paragraphs": [
                    {
                        "text": "FPT báo doanh thu 100 tỷ đồng.",
                        "fact_ids": ["fake"],
                        "role": "answer",
                    }
                ]
            },
            facts,
        )
    expanded = _news_result()
    second = deepcopy(expanded["claims"][0])
    second["id"] = "claim_fpt_second"
    second["statement"] = "FPT mở rộng hoạt động công nghệ tại Việt Nam."
    second["evidence"][0]["source_document_id"] = "doc_fpt_second"
    second["evidence"][0]["source_url"] = "https://example.test/fpt-second"
    second["evidence"][0]["quote"] = second["statement"]
    expanded["claims"].append(second)
    two_facts = evidence_facts(expanded)
    with pytest.raises(ValueError, match="dropped source"):
        _validate_edit(
            {
                "paragraphs": [
                    {
                        "text": "FPT công bố doanh thu 100 tỷ đồng trong báo cáo quý.",
                        "fact_ids": ["f0"],
                        "role": "answer",
                    }
                ]
            },
            two_facts,
        )


def test_impact_question_requires_a_separate_conditional_paragraph():
    facts = evidence_facts(_news_result())
    answer = {
        "paragraphs": [
            {
                "text": "FPT công bố doanh thu 100 tỷ đồng trong báo cáo quý.",
                "fact_ids": ["f0"],
                "role": "answer",
            }
        ]
    }
    with pytest.raises(ValueError, match="conditional analysis"):
        _validate_edit(answer, facts, question="Tác động thế nào?")

    answer["paragraphs"].append(
        {
            "text": "Nếu doanh thu được ghi nhận, kết quả kinh doanh có thể thay đổi.",
            "fact_ids": ["f0"],
            "role": "conditional_analysis",
        }
    )
    assert len(_validate_edit(answer, facts, question="Tác động thế nào?")) == 2


def test_terminal_sentence_period_does_not_turn_a_year_into_a_new_number():
    result = {
        "claims": [
            {
                "ticker": "FPT",
                "metric": "close",
                "value": 59700,
                "available_at": "2026-10-08",
                "source": "SSI FCData",
                "dataset_snapshot_id": "ssi-live",
            }
        ]
    }
    source_answer = "FPT đóng cửa ở mức 59.700 VND trong phiên 08/10/2026"
    facts = evidence_facts(result, source_answer)
    accepted = _validate_edit(
        {
            "paragraphs": [
                {
                    "text": "Giá đóng cửa gần nhất của FPT là 59.700 VND trong phiên 08/10/2026.",
                    "fact_ids": ["f0"],
                    "role": "answer",
                }
            ]
        },
        facts,
        market_answer=source_answer,
    )
    assert accepted[0]["fact_ids"] == ["f0"]


def test_signed_numeric_gate_preserves_negative_market_values_and_ignores_date_dashes():
    result = {
        "claims": [
            {
                "ticker": "FPT",
                "metric": "MACD",
                "value": -1246.83,
                "source": "SSI FCData",
                "available_at": "2026-10-08",
                "dataset_snapshot_id": "ssi-live",
                "statement": "FPT MACD = -1246.83",
            }
        ]
    }
    answer = "SSI ghi nhận MACD của FPT là -1246.83."
    facts = evidence_facts(result, answer)
    valid = {
        "paragraphs": [
            {"text": answer, "fact_ids": ["f0"], "role": "answer"}
        ]
    }
    assert _validate_edit(valid, facts, market_answer=answer)[0]["fact_ids"] == ["f0"]

    positive_flip = {
        "paragraphs": [
            {
                "text": "SSI ghi nhận MACD của FPT là 1246.83.",
                "fact_ids": ["f0"],
                "role": "answer",
            }
        ]
    }
    with pytest.raises(ValueError, match="invented number"):
        _validate_edit(positive_flip, facts, market_answer=answer)

    assert _synthesis_number_tokens("Giá trị ngày 2026-10-08") == set()
    assert _synthesis_number_tokens("- 1246.83") == {"1246.83"}
    assert _synthesis_number_tokens("+1246.83") == _synthesis_number_tokens("1246.83")


def test_user_requested_duration_can_frame_an_answer_without_supporting_a_fact_value():
    facts = evidence_facts(_news_result())
    question = "Tin tức FPT trong 7 ngày gần đây?"
    accepted = _validate_edit(
        {
            "paragraphs": [
                {
                    "text": (
                        "Trong 7 ngày gần đây, FPT công bố doanh thu 100 tỷ đồng "
                        "trong báo cáo quý."
                    ),
                    "fact_ids": ["f0"],
                    "role": "answer",
                }
            ]
        },
        facts,
        question=question,
    )
    assert accepted[0]["fact_ids"] == ["f0"]

    with pytest.raises(ValueError, match="invented number"):
        _validate_edit(
            {
                "paragraphs": [
                    {
                        "text": (
                            "Trong 7 ngày gần đây, FPT công bố doanh thu 7 tỷ đồng "
                            "trong báo cáo quý."
                        ),
                        "fact_ids": ["f0"],
                        "role": "answer",
                    }
                ]
            },
            facts,
            question=question,
        )


@pytest.mark.asyncio
async def test_malformed_calendar_month_falls_back_to_the_original_timeline():
    class Gateway:
        def enabled(self) -> bool:
            return True

        async def synthesize_news(self, question, facts, **kwargs):
            return {"paragraphs": [{
                "text": "FPT sẵn sàng cung cấp dịch vụ từ tháng 2025.",
                "fact_ids": ["f0"],
                "role": "answer",
            }]}

        verify_news_synthesis = AsyncMock()

    data = _news_result()
    statement = "FPT will be ready to provide services starting January 2025."
    data["claims"][0]["statement"] = statement
    data["claims"][0]["evidence"][0]["quote"] = statement
    gateway = Gateway()

    final = await synthesize_news_result(
        "FPT dự kiến cung cấp dịch vụ khi nào?", data, gateway, user_id="test",
    )

    assert statement in final["answer"]
    assert "tháng 2025" not in final["answer"]
    assert "news_synthesis_rejected_time" in final["warnings"]
    gateway.verify_news_synthesis.assert_not_awaited()


@pytest.mark.asyncio
async def test_semantic_review_rejection_falls_back_without_changing_claims():
    class Gateway:
        def enabled(self) -> bool:
            return True

        async def synthesize_news(self, question, facts, **kwargs):
            return {
                "paragraphs": [
                    {
                        "text": "FPT công bố lợi nhuận 100 tỷ đồng trong báo cáo quý.",
                        "fact_ids": ["f0"],
                        "role": "answer",
                    }
                ]
            }

        verify_news_synthesis = AsyncMock(
            return_value={"supported": False, "unsupported_indices": [0]}
        )

    data = _news_result()
    original_claims = deepcopy(data["claims"])
    final = await synthesize_news_result("Tin FPT", data, Gateway(), user_id="test")
    assert final["claims"] == original_claims
    assert "lợi nhuận 100" not in final["answer"]
    assert "news_final_synthesis_rejected" in final["warnings"]
    assert "2 bài" not in final["answer"]


@pytest.mark.asyncio
async def test_market_only_standard_claims_are_grounded_without_news_coverage_labels():
    class Gateway:
        def enabled(self) -> bool:
            return True

        async def synthesize_news(self, question, facts, **kwargs):
            return {
                "paragraphs": [
                    {
                        "text": (
                            "SSI ghi nhận giá đóng cửa FPT là 62.100 VND "
                            "trong phiên 08/10/2026."
                        ),
                        "fact_ids": ["f0"],
                        "role": "answer",
                    }
                ]
            }

        verify_news_synthesis = AsyncMock(
            return_value={"supported": True, "unsupported_indices": []}
        )

    data = {
        "trace_id": "tr_market",
        "answer": "FPT: 62.100 VND (SSI).",
        "claims": [
            {
                "id": "metric_close",
                "ticker": "FPT",
                "metric": "close",
                "value": 62100,
                "available_at": "2026-10-08",
                "source": "SSI FCData",
                "dataset_snapshot_id": "ssi-fcdata-live",
            }
        ],
        "warnings": [],
    }
    metric_facts = evidence_facts(data, "FPT: 62.100 VND (SSI) trong phiên 08/10/2026")
    assert metric_facts[0]["kind"] == "market_metric"
    final = await synthesize_news_result(
        "Giá đóng cửa FPT",
        data,
        Gateway(),
        user_id="test",
        market_answer="FPT: 62.100 VND (SSI) trong phiên 08/10/2026",
    )
    assert "62.100 VND" in final["answer"]
    assert "SSI FCData" in final["answer"]
    assert "bài từ" not in final["answer"]
    assert "### Trả lời" in final["answer"]


@pytest.mark.asyncio
async def test_market_and_news_can_be_synthesized_in_one_cited_answer_paragraph():
    class Gateway:
        def enabled(self) -> bool:
            return True

        async def synthesize_news(self, question, facts, **kwargs):
            return {
                "paragraphs": [
                    {
                        "text": (
                            "FPT công bố doanh thu 100 tỷ đồng trong báo cáo quý; "
                            "SSI ghi nhận giá đóng cửa 62.100 VND trong phiên 08/10/2026."
                        ),
                        "fact_ids": ["f0", "f1"],
                        "role": "answer",
                    }
                ]
            }

        verify_news_synthesis = AsyncMock(
            return_value={"supported": True, "unsupported_indices": []}
        )

    data = _news_result()
    data["claims"].append(
        {
            "id": "metric_close",
            "ticker": "FPT",
            "metric": "close",
            "value": 62100,
            "available_at": "2026-10-08",
            "source": "SSI FCData",
            "dataset_snapshot_id": "ssi-snapshot",
        }
    )
    market_answer = "FPT đóng cửa ở mức 62.100 VND trong phiên 08/10/2026"
    final = await synthesize_news_result(
        "Tin và giá FPT",
        data,
        Gateway(),
        user_id="test",
        market_answer=market_answer,
    )
    assert "100 tỷ đồng" in final["answer"]
    assert "62.100 VND" in final["answer"]
    assert "CafeF" in final["answer"]
    assert "SSI FCData" in final["answer"]
    assert "news_final_synthesis_llm" in final["warnings"]


def test_news_only_fact_cannot_borrow_market_numbers_from_a_global_market_answer():
    news = _news_result()
    facts = evidence_facts(news)
    with pytest.raises(ValueError, match="invented number"):
        _validate_edit(
            {
                "paragraphs": [
                    {
                        "text": "FPT công bố doanh thu 100 tỷ đồng và giá đóng cửa 62.100 VND.",
                        "fact_ids": ["f0"],
                        "role": "answer",
                    }
                ]
            },
            facts,
            market_answer="FPT đóng cửa ở mức 62.100 VND trong phiên 08/10/2026",
        )


@pytest.mark.parametrize(
    ("status", "event_status", "expected"),
    [
        ("disputed", "unknown", "Nguồn đang có thông tin mâu thuẫn"),
        ("reported", "cancelled", "sự kiện bị hủy"),
        ("reported", "retracted", "thông tin bị rút lại"),
        ("reported", "unknown", "chưa xác minh trạng thái tiếp theo"),
    ],
)
def test_rendered_facts_preserve_disputed_cancelled_retracted_and_unknown_status(
    status, event_status, expected
):
    data = _news_result()
    claim = data["claims"][0]
    claim["status"] = status
    claim["support_status"] = status
    claim["event_status"] = event_status
    if event_status in {"cancelled", "retracted"}:
        claim["event_status_quote"] = claim["statement"]
    facts = evidence_facts(data)
    paragraph = {
        "text": claim["statement"],
        "fact_ids": ["f0"],
        "role": "answer",
    }
    rendered = _render_edit([paragraph], facts, "")
    assert expected in rendered


def test_render_deduplicates_unknown_notes_and_price_caution_but_keeps_disputed_notes_local():
    data = _news_result()
    data["claims"][0]["event_status"] = "unknown"
    facts = evidence_facts(data)
    repeated_unknown = {
        "text": facts[0]["statement"],
        "fact_ids": ["f0"],
        "role": "answer",
    }
    baseline = compose_rules(data, facts)
    rendered = _render_edit([repeated_unknown, repeated_unknown], facts, baseline)
    assert rendered.count("chưa xác minh trạng thái tiếp theo") == 1
    assert rendered.count("Các tin riêng lẻ chưa chứng minh nguyên nhân") == 1

    disputed_data = _news_result()
    disputed_data["claims"][0]["support_status"] = "disputed"
    disputed_data["claims"][0]["status"] = "disputed"
    second = deepcopy(disputed_data["claims"][0])
    second["id"] = "claim_disputed"
    second["statement"] = "FPT's synthetic update remains disputed."
    second["evidence"][0]["source_document_id"] = "doc_disputed"
    second["evidence"][0]["source_url"] = "https://example.test/disputed"
    second["evidence"][0]["quote"] = second["statement"]
    disputed_data["claims"].append(second)
    disputed_facts = evidence_facts(disputed_data)
    disputed_paragraphs = [
        {
            "text": fact["statement"],
            "fact_ids": [fact["id"]],
            "role": "answer",
        }
        for fact in disputed_facts
    ]
    disputed_answer = _render_edit(
        disputed_paragraphs,
        disputed_facts,
        compose_rules(disputed_data, disputed_facts),
    )
    assert disputed_answer.count("Nguồn đang có thông tin mâu thuẫn") == 2


@pytest.mark.asyncio
async def test_gateway_prompt_exposes_coverage_limits_and_compact_source_values(monkeypatch):
    gateway = GeminiTextToSql()
    monkeypatch.setattr(gateway, "_allow", lambda *args, **kwargs: None)
    model = AsyncMock(return_value='{"paragraphs": []}')
    monkeypatch.setattr(gateway, "_generate", model)
    facts = evidence_facts(_news_result())

    await gateway.synthesize_news("Tin FPT", facts, user_id="test")

    prompt = model.call_args.args[0]
    assert '"doc_fpt": ["f0"]' in prompt
    assert '"paragraph_count": "1..24"' in prompt
    assert '"fact_ids_per_paragraph": "1..12"' in prompt
    assert '"number_lexemes"' in prompt
    assert '"date_lexemes"' in prompt
    assert "Copy nguyên dạng các number_lexemes" in prompt
    assert "bên so sánh" in prompt


def _default_eight_document_facts(*, quote_chars: int = 600) -> list[dict]:
    claims = []
    for document in range(8):
        for span in range(3):
            prefix = (
                f"FPT công bố doanh thu 100 tỷ đồng trong báo cáo ngày 08/10/2026; "
                f"đoạn {span} của bài {document} ghi nhận kế hoạch và thời điểm thực hiện"
            )
            quote = (prefix + "; thông tin chi tiết được nguồn đăng tải và cập nhật "
                     * ((quote_chars // max(1, len(prefix))) + 2))[: quote_chars - 1] + "."
            claims.append(
                {
                    "id": f"claim_{document}_{span}",
                    "ticker": "FPT",
                    "statement": quote,
                    "claim_type": "fact",
                    "status": "reported",
                    "support_status": "reported",
                    "event_id": f"event_{document}",
                    "event_status": "unknown",
                    "evidence": [
                        {
                            "source_document_id": f"doc_{document}",
                            "source_hash": str(document) * 64,
                            "source_content_hash": str(span) * 64,
                            "source_url": f"https://news.example/{document}",
                            "source": f"Publisher {document}",
                            "quote": quote,
                            "char_start": span * quote_chars,
                            "char_end": (span + 1) * quote_chars,
                            "published_at": "2026-10-08T00:00:00+00:00",
                            "updated_at": None,
                            "available_at": "2026-10-08T00:10:00+00:00",
                            "annotation_known_at": None,
                            "effective_from": None,
                            "effective_to": None,
                            "status": "reported",
                            "event_id": f"event_{document}",
                            "event_status": "unknown",
                            "event_status_quote": None,
                        }
                    ],
                }
            )
    return evidence_facts({"claims": claims})


def _prompt_payload(prompt: str) -> dict:
    return json.loads(prompt[prompt.rfind("\n") + 1 :])


@pytest.mark.asyncio
async def test_default_eight_by_three_draft_and_cited_review_fit_compact_budgets(monkeypatch):
    gateway = GeminiTextToSql()
    monkeypatch.setattr(gateway, "_allow", lambda *args, **kwargs: None)
    model = AsyncMock(
        side_effect=[
            '{"paragraphs": []}',
            '{"supported": true, "unsupported_indices": []}',
        ]
    )
    monkeypatch.setattr(gateway, "_generate", model)
    facts = _default_eight_document_facts()
    paragraphs = [
        {"text": fact["statement"], "fact_ids": [fact["id"]], "role": "answer"}
        for fact in facts[::3]
    ]

    draft_size = news_synthesis_request_chars("Tin FPT", facts)
    review_size = news_synthesis_review_request_chars("Tin FPT", paragraphs, facts)
    assert len(facts) == MAX_NEWS_SYNTHESIS_FACTS // 2
    assert draft_size < MAX_NEWS_SYNTHESIS_INPUT_CHARS
    assert review_size < MAX_NEWS_SYNTHESIS_REVIEW_CHARS

    await gateway.synthesize_news("Tin FPT", facts, user_id="test")
    draft_prompt = model.call_args_list[0].args[0]
    draft_payload = _prompt_payload(draft_prompt)
    assert len(draft_prompt) == draft_size
    assert len(draft_payload["facts"]) == 24
    assert len(draft_payload["coverage_plan"]["document_to_allowed_fact_ids"]) == 8
    assert "source_hash" not in draft_prompt
    assert "source_content_hash" not in draft_prompt
    assert "char_start" not in draft_prompt
    assert "number_lexemes" in draft_payload["facts"][0]
    assert "date_lexemes" in draft_payload["facts"][0]
    assert draft_payload["facts"][0]["statement"] == facts[0]["statement"]
    assert "quote" not in draft_payload["facts"][0]["evidence"][0]
    assert draft_payload["facts"][0]["evidence"][0]["published_at"] == (
        "2026-10-08T00:00:00+00:00"
    )
    assert draft_payload["facts"][0]["evidence"][0]["status"] == "reported"
    assert draft_payload["facts"][0]["mandatory"] is False

    await gateway.verify_news_synthesis(
        "Tin FPT", paragraphs, facts, user_id="test"
    )
    review_prompt = model.call_args_list[1].args[0]
    review_payload = _prompt_payload(review_prompt)
    assert len(review_payload["facts"]) == 8
    assert [fact["id"] for fact in review_payload["facts"]] == [
        fact["id"] for fact in facts[::3]
    ]
    assert news_synthesis_review_request_chars("Tin FPT", paragraphs, facts) == (
        len(review_prompt) + NEWS_SYNTHESIS_REVIEW_OUTPUT_RESERVE_CHARS
    )
    assert model.call_args_list[1].kwargs["max_output_tokens"] == 512


@pytest.mark.asyncio
async def test_oversized_draft_and_review_are_rejected_before_quota_or_provider(monkeypatch):
    gateway = GeminiTextToSql()
    allow = Mock()
    model = AsyncMock()
    monkeypatch.setattr(gateway, "_allow", allow)
    monkeypatch.setattr(gateway, "_generate", model)
    facts = evidence_facts(_news_result())
    oversized_context = {"history": "x" * MAX_NEWS_SYNTHESIS_INPUT_CHARS}

    with pytest.raises(GeminiUnavailable, match="synthesis input exceeded its budget"):
        await gateway.synthesize_news(
            "Tin FPT", facts, user_id="test", interpretation_context=oversized_context
        )
    with pytest.raises(GeminiUnavailable, match="review input exceeded its budget"):
        await gateway.verify_news_synthesis(
            "Tin FPT",
            [{"text": facts[0]["statement"], "fact_ids": ["f0"], "role": "answer"}],
            facts,
            user_id="test",
            interpretation_context=oversized_context,
        )

    allow.assert_not_called()
    model.assert_not_awaited()


@pytest.mark.asyncio
async def test_gemini_json_synthesis_uses_api_header_schema_and_output_budget(monkeypatch):
    captured = {}

    class Response:
        status_code = 200

        def json(self):
            return {
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": '{"paragraphs": []}'}]},
                    }
                ]
            }

        def raise_for_status(self):
            return None

    class Client:
        def __init__(self, *, timeout):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, *, headers, json):
            captured.update(url=url, headers=headers, body=json)
            return Response()

    monkeypatch.setattr(
        gemini_gateway_module,
        "get_settings",
        lambda: SimpleNamespace(gemini_model="gemini-test", gemini_api_key="test-key"),
    )
    monkeypatch.setattr(gemini_gateway_module.httpx, "AsyncClient", Client)
    gateway = GeminiTextToSql()

    text = await gateway._generate(
        "test prompt",
        response_schema={"type": "OBJECT"},
        max_output_tokens=1800,
    )

    assert text == '{"paragraphs": []}'
    assert captured["url"].endswith("/gemini-test:generateContent")
    assert "?" not in captured["url"]
    assert captured["headers"] == {"x-goog-api-key": "test-key"}
    assert captured["body"]["generationConfig"]["responseMimeType"] == "application/json"
    assert captured["body"]["generationConfig"]["responseSchema"] == {"type": "OBJECT"}
    assert captured["body"]["generationConfig"]["maxOutputTokens"] == 1800
    assert captured["timeout"] == 12


@pytest.mark.asyncio
async def test_gemini_client_does_not_retry_client_errors_or_accept_safety_refusals(monkeypatch):
    calls = 0

    class Response:
        def __init__(self, status_code, payload=None):
            self.status_code = status_code
            self.payload = payload

        def json(self):
            return self.payload

        def raise_for_status(self):
            return None

    class Client:
        def __init__(self, *, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, *, headers, json):
            nonlocal calls
            calls += 1
            if calls == 1:
                return Response(400)
            return Response(
                200,
                {
                    "candidates": [
                        {
                            "finishReason": "SAFETY",
                            "content": {"parts": [{"text": "blocked"}]},
                        }
                    ]
                },
            )

    monkeypatch.setattr(
        gemini_gateway_module,
        "get_settings",
        lambda: SimpleNamespace(gemini_model="gemini-test", gemini_api_key="test-key"),
    )
    monkeypatch.setattr(gemini_gateway_module.httpx, "AsyncClient", Client)
    gateway = GeminiTextToSql()

    with pytest.raises(GeminiUnavailable, match="400"):
        await gateway._generate("bad request")
    assert calls == 1
    with pytest.raises(GeminiUnavailable, match="declined"):
        await gateway._generate("safety refusal")
    assert calls == 2


@pytest.mark.asyncio
async def test_no_claims_preserve_the_existing_answer_without_calling_the_gateway():
    gateway = AsyncMock()
    gateway.enabled.return_value = True
    data = {"answer": "Không có bằng chứng mới.", "claims": [], "warnings": []}
    final = await synthesize_news_result("Tin FPT", data, gateway, user_id="test")
    assert final["answer"] == "Không có bằng chứng mới."
    gateway.synthesize_news.assert_not_awaited()
