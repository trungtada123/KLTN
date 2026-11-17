"""Final agent regressions: coverage, grounding, durable reuse and provenance."""

from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from app.contexts.query.application.news_synthesis import (
    PROMPT_VERSION,
    _conditional_analysis,
    _validate_edit,
    compose_rules,
    evidence_facts,
    synthesize_news_result,
)
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable


def result():
    claims = []
    for index, (source, quote) in enumerate(
        [
            ("CafeF", "FPT công bố doanh thu 100 tỷ đồng trong báo cáo."),
            ("VnExpress", "FPT mở rộng hoạt động công nghệ tại Việt Nam."),
        ]
    ):
        claims.append(
            {
                "id": f"cl_trace_{index}",
                "statement": quote,
                "claim_type": "fact",
                "status": "reported",
                "support_status": "reported",
                "ticker": "FPT",
                "evidence": [
                    {
                        "source_document_id": f"doc_{index}",
                        "source_hash": str(index) * 64,
                        "source_url": f"https://example.test/{index}",
                        "source": source,
                        "quote": quote,
                        "char_start": 0,
                        "char_end": len(quote),
                        "published_at": "2026-10-02T10:00:00+00:00",
                        "available_at": "2026-10-02T11:00:00+00:00",
                        "status": "reported",
                    }
                ],
            }
        )
    return {
        "trace_id": "tr_test",
        "claims": claims,
        "answer": "Raw publisher quotes",
        "warnings": [],
        "status": "success",
        "dataset_snapshot_id": "news-test",
    }


class Gateway:
    def __init__(self, enabled=True):
        self.is_enabled = enabled
        self.synthesize_news = AsyncMock(side_effect=self.edit)
        self.verify_news_synthesis = AsyncMock(
            return_value={"supported": True, "unsupported_indices": []}
        )

    def enabled(self):
        return self.is_enabled

    async def edit(self, question, facts, **kwargs):
        return {
            "paragraphs": [
                {"text": fact["statement"], "fact_ids": [fact["id"]], "role": "answer"}
                for fact in facts
            ]
        }


@pytest.mark.asyncio
async def test_targeted_news_renders_source_and_explains_the_missing_requested_item():
    data = result()
    data["_news_answer_coverage"] = {
        "dividend_amount": [data["claims"][0]["id"]],
        "payment_date": [],
    }
    data["status"] = "partial"
    gateway = Gateway()
    final = await synthesize_news_result("Tin tức FPT", data, gateway, user_id="test")
    assert "Mức cổ tức" in final["answer"] and "https://example.test/0" in final["answer"]
    assert "Lịch thanh toán cổ tức** — Chưa tìm được" in final["answer"]
    assert "https://example.test/1" not in final["answer"]
    assert final["status"] == "partial"
    gateway.synthesize_news.assert_not_awaited()


@pytest.mark.asyncio
async def test_dividend_answer_prefers_explicit_fiscal_basis_over_payment_year():
    data = result()
    lines = [
        "Năm 2025, FPT sẽ chia cổ tức bằng tiền mặt với tỷ lệ 20%.",
        "FPT chia cổ tức từ nguồn lợi nhuận năm 2024 với tỷ lệ 20% bằng tiền mặt.",
    ]
    for claim, line in zip(data["claims"], lines, strict=True):
        claim["statement"] = line
        claim["evidence"][0].update(quote=line, char_end=len(line))
    data["_news_answer_coverage"] = {"dividend_amount": [claim["id"] for claim in data["claims"]]}
    final = await synthesize_news_result(
        "Cổ tức tiền mặt năm 2024 của FPT là bao nhiêu?", data, Gateway(), user_id="test",
    )
    assert lines[1] in final["answer"]
    assert lines[0] not in final["answer"]


@pytest.mark.asyncio
async def test_targeted_news_shows_one_excerpt_for_two_supported_items():
    data = result()
    claim = data["claims"][0]
    data["_news_answer_coverage"] = {
        "dividend_amount": [claim["id"]], "payment_date": [claim["id"]],
    }
    final = await synthesize_news_result("Tin tức FPT", data, Gateway(), user_id="test")
    assert "Mức cổ tức và lịch thanh toán cổ tức" in final["answer"]
    assert final["answer"].count(claim["statement"]) == 1


@pytest.mark.asyncio
async def test_rules_final_agent_composes_all_articles_without_altering_evidence():
    data = result()
    original = deepcopy(data["claims"])
    gateway = Gateway(False)
    final = await synthesize_news_result("Tin tức FPT", data, gateway, user_id="test")
    assert "2 bài từ 2 nguồn xuất bản" in final["answer"]
    assert "Đánh giá bằng chứng" in final["answer"]
    assert "Raw publisher quotes" not in final["answer"]
    assert final["claims"] == original
    gateway.synthesize_news.assert_not_awaited()
    assert "news_final_synthesis_rules" in final["warnings"]


@pytest.mark.asyncio
async def test_model_cannot_replace_a_requested_excerpt_with_a_mention_of_its_article():
    data = result()
    first, detail = data["claims"]
    detail["evidence"][0].update(
        source_document_id=first["evidence"][0]["source_document_id"],
        source_url=first["evidence"][0]["source_url"],
    )
    data["_news_requested_detail_claim_ids"] = [detail["id"]]
    gateway = Gateway()
    gateway.synthesize_news = AsyncMock(return_value={"paragraphs": [{
        "text": first["statement"], "fact_ids": ["f0"], "role": "answer",
    }]})
    final = await synthesize_news_result("Tin tức FPT", data, gateway, user_id="test")
    assert detail["statement"] in final["answer"]
    assert "news_synthesis_rejected_mandatory" in final["warnings"]
    gateway.verify_news_synthesis.assert_not_awaited()


@pytest.mark.asyncio
async def test_final_llm_runs_once_then_reuses_disk_cache_across_gateway_recreation(tmp_path):
    first_gateway = Gateway()
    first = await synthesize_news_result(
        "Tin tức FPT", result(), first_gateway, user_id="test", cache_root=tmp_path
    )
    first_gateway.synthesize_news.assert_awaited_once()
    second_gateway = Gateway()
    changed_trace = result()
    changed_trace["trace_id"] = "tr_new"
    for claim in changed_trace["claims"]:
        claim["id"] += "_new"
    second = await synthesize_news_result(
        "Tin tức FPT", changed_trace, second_gateway, user_id="test", cache_root=tmp_path
    )
    second_gateway.synthesize_news.assert_not_awaited()
    second_gateway.verify_news_synthesis.assert_not_awaited()
    assert first["answer"] == second["answer"]
    assert "news_synthesis_cache_hit" in second["warnings"]
    changed = result()
    changed["claims"][0]["statement"] = "FPT công bố doanh thu 110 tỷ đồng trong báo cáo."
    changed["claims"][0]["evidence"][0]["source_hash"] = "c" * 64
    await synthesize_news_result(
        "Tin tức FPT", changed, second_gateway, user_id="test", cache_root=tmp_path
    )
    second_gateway.synthesize_news.assert_awaited_once()


@pytest.mark.asyncio
async def test_synthesis_cache_uses_interpretation_context_but_not_trace_ids(tmp_path):
    context = {"as_of": "2026-10-08", "snapshot_id": "news-2026-10-08"}
    first_gateway = Gateway()
    first = await synthesize_news_result(
        "Tin tức FPT",
        result(),
        first_gateway,
        user_id="test",
        cache_root=tmp_path,
        interpretation_context=context,
    )
    second_gateway = Gateway()
    retraced = result()
    retraced["trace_id"] = "tr_other"
    retraced["claims"][0]["id"] = "claim_other"
    second = await synthesize_news_result(
        "Tin tức FPT",
        retraced,
        second_gateway,
        user_id="test",
        cache_root=tmp_path,
        interpretation_context=context,
    )
    assert second["answer"] == first["answer"]
    second_gateway.synthesize_news.assert_not_awaited()

    await synthesize_news_result(
        "Tin tức FPT",
        retraced,
        second_gateway,
        user_id="test",
        cache_root=tmp_path,
        interpretation_context={**context, "as_of": "2026-10-09"},
    )
    second_gateway.synthesize_news.assert_awaited_once()


@pytest.mark.parametrize(
    "edit",
    [
        {
            "paragraphs": [
                {
                    "text": "FPT công bố doanh thu 999 tỷ đồng trong báo cáo.",
                    "fact_ids": ["f0"],
                    "role": "answer",
                }
            ]
        },
        {
            "paragraphs": [
                {
                    "text": "FPT công bố doanh thu 100 tỷ đồng trong báo cáo.",
                    "fact_ids": ["fake"],
                    "role": "answer",
                }
            ]
        },
        {
            "paragraphs": [
                {
                    "text": "FPT công bố doanh thu 100 tỷ đồng trong báo cáo.",
                    "fact_ids": ["f0"],
                    "role": "answer",
                }
            ]
        },
        {
            "paragraphs": [
                {
                    "text": "FPT công bố doanh thu 100 tỷ đồng trong báo cáo. Nên mua ngay.",
                    "fact_ids": ["f0", "f1"],
                    "role": "answer",
                }
            ]
        },
        {
            "paragraphs": [
                {
                    "text": "FPT công bố doanh thu 100 tỷ đồng https://evil.test",
                    "fact_ids": ["f0"],
                    "role": "answer",
                }
            ]
        },
    ],
)
def test_final_editor_rejects_invented_values_sources_lost_articles_and_recommendations(edit):
    with pytest.raises(ValueError):
        _validate_edit(edit, evidence_facts(result()))


def test_editor_accepts_grounded_paraphrase_for_semantic_review():
    facts = evidence_facts(result())
    accepted = _validate_edit(
        {
            "paragraphs": [
                {
                    "text": "FPT cho biết doanh thu đạt 100 tỷ đồng trong báo cáo.",
                    "fact_ids": ["f0"],
                    "role": "answer",
                },
                {
                    "text": facts[1]["statement"],
                    "fact_ids": ["f1"],
                    "role": "answer",
                },
            ]
        },
        facts,
    )
    assert len(accepted) == 2


@pytest.mark.asyncio
async def test_gateway_failure_preserves_full_rules_answer_and_original_claims():
    gateway = Gateway()
    gateway.synthesize_news.side_effect = GeminiUnavailable("test unavailable")
    data = result()
    original = deepcopy(data["claims"])
    final = await synthesize_news_result("Tin tức FPT", data, gateway, user_id="test")
    assert final["claims"] == original
    assert "2 bài từ 2 nguồn xuất bản" in final["answer"]
    assert "news_final_synthesis_unavailable" in final["warnings"]


@pytest.mark.asyncio
async def test_market_evidence_reaches_same_final_agent_and_keeps_its_provenance():
    data = result()
    data["claims"].append(
        {
            "claim_type": "market_metric",
            "ticker": "FPT",
            "metric": "close",
            "value": 62100,
            "source": "SSI",
            "dataset_snapshot_id": "ssi-live",
        }
    )
    gateway = Gateway()
    final = await synthesize_news_result(
        "Giá và tin tức FPT", data, gateway, user_id="test", market_answer="FPT: 62.100 VND (SSI)."
    )
    passed_facts = gateway.synthesize_news.call_args.args[1]
    assert passed_facts[-1]["value"] == 62100
    assert passed_facts[-1]["source"] == "SSI"
    assert final["claims"][-1]["dataset_snapshot_id"] == "ssi-live"
    assert "62.100 VND" in final["answer"]
    assert "SSI" in final["answer"]


def test_synthesis_groups_only_verified_shared_event_ids():
    data = result()
    data["claims"][0]["event_id"] = "verified-merger"
    data["claims"][1]["event_id"] = "verified-merger"
    answer = compose_rules(data, evidence_facts(data))
    assert "Cùng mã sự kiện: 2 bài, 2 nguồn xuất bản" in answer
    assert "2 bài từ 2 nguồn xuất bản" in answer

    data["claims"][1]["event_id"] = "different-event"
    answer = compose_rules(data, evidence_facts(data))
    assert answer.count("Cùng mã sự kiện: 1 bài, 1 nguồn xuất bản") == 2


def test_editor_can_selectively_cover_each_article_but_must_keep_mandatory_claims():
    data = result()
    extra = deepcopy(data["claims"][0])
    extra["id"] = "cl_trace_extra"
    extra["statement"] = "FPT reported a separate synthetic distribution update."
    extra["status"] = "reported"
    extra["support_status"] = "reported"
    extra["evidence"][0]["quote"] = extra["statement"]
    extra["evidence"][0]["char_end"] = len(extra["statement"])
    mandatory = deepcopy(extra)
    mandatory["id"] = "cl_trace_disputed"
    mandatory["statement"] = "FPT's synthetic distribution update remains disputed."
    mandatory["status"] = "disputed"
    mandatory["support_status"] = "disputed"
    mandatory["evidence"][0]["quote"] = mandatory["statement"]
    mandatory["evidence"][0]["char_end"] = len(mandatory["statement"])
    data["claims"].extend([extra, mandatory])
    facts = evidence_facts(data)
    for fact in facts:
        fact["event_group_id"] = "event:shared"
        fact["event_group_kind"] = "event"

    selected = {
        "paragraphs": [
            {
                "text": facts[0]["statement"],
                "fact_ids": [facts[0]["id"]],
                "role": "answer",
            },
            {
                "text": facts[1]["statement"],
                "fact_ids": [facts[1]["id"]],
                "role": "answer",
            },
            {
                "text": facts[3]["statement"],
                "fact_ids": [facts[3]["id"]],
                "role": "answer",
            },
        ]
    }
    accepted = _validate_edit(selected, facts)
    assert {key for item in accepted for key in item["fact_ids"]} == {
        facts[0]["id"],
        facts[1]["id"],
        facts[3]["id"],
    }

    selected["paragraphs"].pop()
    with pytest.raises(ValueError, match="mandatory evidence|dropped source"):
        _validate_edit(selected, facts)


def test_editor_cannot_group_distinct_events_or_drop_an_article():
    facts = evidence_facts(result())
    facts[0]["event_group_id"] = "event:a"
    facts[1]["event_group_id"] = "event:b"
    crossing = {
        "paragraphs": [
            {
                "text": facts[0]["statement"] + " " + facts[1]["statement"],
                "fact_ids": [facts[0]["id"], facts[1]["id"]],
                "role": "answer",
            }
        ]
    }
    assert _validate_edit(crossing, facts)[0]["fact_ids"] == ["f0", "f1"]

    omitted = {
        "paragraphs": [
            {
                "text": facts[0]["statement"],
                "fact_ids": [facts[0]["id"]],
                "role": "answer",
            }
        ]
    }
    with pytest.raises(ValueError, match="dropped source"):
        _validate_edit(omitted, facts)


def test_synthesis_cache_prompt_version_is_bumped_for_new_contract():
    assert PROMPT_VERSION == "news-final-v10-calendar-months"


def test_conditional_analysis_is_topic_specific_and_does_not_call_every_share_story_a_price_story():
    facts = evidence_facts(result())
    no_price = _conditional_analysis("Tin tức cổ phiếu FPT", facts)
    assert not any("Mốc giá trong bài" in note for note in no_price)

    price = _conditional_analysis("Tin tức giá cổ phiếu FPT", facts)
    assert any("Mốc giá trong bài" in note for note in price)

    etf_facts = deepcopy(facts)
    etf_facts[0]["statement"] = "FPT may be removed from the ETF Diamond basket."
    etf = _conditional_analysis("Tin tức FPT ETF", etf_facts)
    assert any("Dòng tiền quỹ" in note for note in etf)
