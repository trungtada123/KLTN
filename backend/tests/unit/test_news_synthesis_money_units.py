"""Preserve monetary denominations when the final editor paraphrases evidence."""

from unittest.mock import AsyncMock

import pytest
from app.contexts.query.application.news_synthesis import (
    _synthesis_number_tokens,
    _validate_edit,
    _validate_money_units,
    evidence_facts,
    synthesize_news_result,
)


def result(statement):
    return {
        "trace_id": "tr_money_units",
        "status": "success",
        "answer": "Source evidence",
        "claims": [{
            "id": "claim_money",
            "statement": statement,
            "claim_type": "fact",
            "status": "reported",
            "support_status": "reported",
            "evidence": [{
                "source_document_id": "doc_money",
                "source_hash": "a" * 64,
                "source_url": "https://example.test/money",
                "source": "Controlled publisher",
                "quote": statement,
                "published_at": "2026-11-06T10:11:00+00:00",
                "available_at": "2026-11-08T11:00:00+00:00",
            }],
        }],
        "warnings": [],
        "dataset_snapshot_id": "money-units",
    }


def edit(text):
    return {"paragraphs": [{"text": text, "fact_ids": ["f0"], "role": "answer"}]}


@pytest.mark.parametrize("amount", ["15 ty", "15 tỷ EUR", "15 tỷ đồng", "15 tỷ đô"])
def test_scaled_source_money_cannot_drop_or_change_currency(amount):
    facts = evidence_facts(result("Tài sản của Jensen Huang giảm 15 tỷ USD."))
    with pytest.raises(ValueError, match="monetary unit"):
        _validate_edit(edit(f"Tài sản của Jensen Huang giảm {amount}."), facts)


@pytest.mark.parametrize("source_amount,edited_amount", [
    ("15 tỷ USD", "15 tỷ đô la Mỹ"),
    ("15 USD", "15 đô la Mỹ"),
    ("US$15 billion", "15 billion USD"),
    ("$15 billion", "15 billion dollars"),
    ("15 tỷ đồng", "15 tỷ VND"),
    ("15 million EUR", "15 million euros"),
])
def test_supported_currency_names_and_prefixes_are_equivalent(source_amount, edited_amount):
    facts = evidence_facts(result(f"Tài sản giảm {source_amount}."))
    assert _validate_edit(edit(f"Tài sản giảm {edited_amount}."), facts)


@pytest.mark.parametrize("source_amount,edited_amount", [
    ("15 USD", "15"),
    ("US$15 billion", "15 billion"),
    ("15 tỷ VND", "15 tỷ USD"),
])
def test_unscaled_or_prefixed_money_also_retains_currency(source_amount, edited_amount):
    facts = evidence_facts(result(f"Tài sản giảm {source_amount}."))
    with pytest.raises(ValueError, match="monetary unit"):
        _validate_edit(edit(f"Tài sản giảm {edited_amount}."), facts)


def test_ordinary_nonmonetary_figures_keep_the_existing_checks():
    facts = evidence_facts(result("Nền tảng có 15 công cụ và 1 million lượt tải."))
    assert _validate_edit(edit("Nền tảng có 15 công cụ và 1 million lượt tải."), facts)
    with pytest.raises(ValueError, match="invented number"):
        _validate_edit(edit("Nền tảng có 17 công cụ và 1 million lượt tải."), facts)
    assert _synthesis_number_tokens("-15 tỷ USD ngày 2026-11-06.") == {"-15 ty"}


@pytest.mark.parametrize("date", ["15/11/2026", "2026-11-15"])
def test_date_number_does_not_require_a_currency_matching_an_amount(date):
    text = f"Price 15 USD on {date}."
    _validate_money_units(text, text)


@pytest.mark.asyncio
async def test_dropped_currency_rejects_editor_and_returns_exact_source_fallback(tmp_path):
    statement = "Tài sản của Jensen Huang giảm 15 tỷ USD."
    gateway = type("Gateway", (), {})()
    gateway.enabled = lambda: True
    gateway.synthesize_news = AsyncMock(
        return_value=edit("Tài sản của Jensen Huang giảm 15 ty.")
    )
    gateway.verify_news_synthesis = AsyncMock(
        return_value={"supported": True, "unsupported_indices": []}
    )
    final = await synthesize_news_result(
        "Tin tài sản mới", result(statement), gateway,
        user_id="test", cache_root=tmp_path,
    )
    assert statement in final["answer"]
    assert "news_final_synthesis_rejected" in final["warnings"]
    assert "news_synthesis_rejected_numbers" in final["warnings"]
    gateway.verify_news_synthesis.assert_not_awaited()
