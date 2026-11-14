"""Request focus never supplies facts, answers or invented market mechanisms."""

from dataclasses import FrozenInstanceError

import pytest
from app.contexts.news.application.search_focus import build_search_focus, fold_text

GROUPS = (("NVIDIA", "NVDA"), ("Hòa Phát", "HPG"), ("FPT", "FPT Corporation"))
QUESTION = (
    "TIN tức mới nhất của nvidia tui mới thấy tin tức bị mất 15 tỷ đô "
    "thì phải cho tui biết thực hư về tin này"
)


def test_noisy_user_claim_preserves_subject_loss_and_unverified_money():
    focus = build_search_focus(QUESTION, subject_alias_groups=GROUPS)
    assert focus.subject_groups == (("NVIDIA", "NVDA"),)
    assert focus.verification is True
    assert focus.amount_literals == ("15 tỷ đô",)
    assert any("mất" in group and "loss" in group and "giảm" in group
               for group in focus.event_groups)
    assert any('"15 tỷ đô"' in query for query in focus.search_queries)
    assert any('"15 billion dollars"' in query for query in focus.search_queries)
    assert any("15" not in query for query in focus.search_queries)
    for query in focus.search_queries:
        assert '"NVIDIA"' in query
        assert not set(fold_text(query).split()) & {"tui", "thay", "phai", "biet", "thuc", "hu"}
        assert not any(word in query.casefold() for word in ("ceo", "jensen", "cash", "market cap"))
    with pytest.raises(FrozenInstanceError):
        focus.verification = False


@pytest.mark.parametrize("question,literal", [
    ("Did NVIDIA lose $15 billion?", "$15 billion"),
    ("Kiểm chứng NVDA mất 15 tỷ USD", "15 tỷ USD"),
    ("FPT huy động 1.500 tỷ đồng đúng không?", "1.500 tỷ đồng"),
    ("HPG đầu tư 20 triệu EUR phải không?", "20 triệu EUR"),
    ("I heard FPT lost 15 billion US dollars", "15 billion US dollars"),
    ("NVIDIA lost USD 15 billion", "USD 15 billion"),
])
def test_money_is_retained_exactly_as_search_hint(question, literal):
    assert build_search_focus(question, subject_alias_groups=GROUPS).amount_literals == (literal,)


def test_unknown_words_do_not_become_company_entities():
    focus = build_search_focus(
        "cho tui biết thực hư tin này mất 15 tỷ đô", subject_alias_groups=GROUPS,
    )
    assert focus.subject_groups == ()
    assert focus.amount_literals == ("15 tỷ đô",)
    assert focus.search_queries == ()


def test_supplied_catalog_does_not_insert_unmentioned_entity():
    focus = build_search_focus(
        "Tin FPT về cổ tức", tickers=("FPT", "HPG"), subject_alias_groups=GROUPS,
    )
    assert focus.subject_groups == (("FPT", "FPT Corporation"),)
    assert not any("HPG" in query or "NVIDIA" in query for query in focus.search_queries)
    assert any("cổ tức" in group and "dividend" in group for group in focus.event_groups)


def test_ticker_without_alias_catalog_still_requires_literal_mention():
    assert build_search_focus("Tin TCB", tickers=("TCB", "HPG")).subject_groups == (("TCB",),)
    assert build_search_focus("công ty đó có tin gì?", tickers=("TCB",)).subject_groups == ()


def test_short_latest_request_is_not_recast_as_a_rumour():
    focus = build_search_focus("NVIDIA có tin gì mới?", subject_alias_groups=GROUPS)
    assert focus.subject_groups == (("NVIDIA", "NVDA"),)
    assert focus.verification is False and not focus.amount_literals and not focus.event_groups
    assert focus.search_queries == ('"NVIDIA" latest news',)


@pytest.mark.parametrize("question,expected", [
    ("Thực hư NVIDIA mất tiền?", True),
    ("Tui nghe NVIDIA có tin mới", True),
    ("NVIDIA ra mắt công cụ mới, không cần kiểm chứng", False),
    ("Không biết thực hư tin NVIDIA ra sao", True),
    ("NVIDIA có tin gì mới?", False),
    ("Verify NVIDIA loss", True),
])
def test_verification_intent_is_distinct_from_ordinary_latest(question, expected):
    assert build_search_focus(question, subject_alias_groups=GROUPS).verification is expected


def test_amount_not_invented_from_percentage_or_date():
    focus = build_search_focus("NVIDIA giảm 15% ngày 30/06/2025", subject_alias_groups=GROUPS)
    assert focus.amount_literals == ()
    assert focus.event_groups
    assert not any("15 billion" in query for query in focus.search_queries)


def test_no_inferred_bankruptcy_or_ceo_and_queries_are_bounded():
    focus = build_search_focus(QUESTION + " ?" * 3000, subject_alias_groups=GROUPS)
    assert len(focus.search_queries) <= 3
    assert all(len(query) <= 500 for query in focus.search_queries)
    assert all("bankruptcy" not in query and "CEO" not in query for query in focus.search_queries)


@pytest.mark.parametrize("question", [
    "Thực hư NVIDIA có 15 tỷ USD tiền mặt?",
    "NVIDIA ra mắt sản phẩm mới, có đúng không?",
])
def test_event_detection_does_not_turn_cash_or_product_launch_into_loss(question):
    focus = build_search_focus(question, subject_alias_groups=GROUPS)
    assert focus.event_groups == ()
    assert all("loss OR" not in query and "mất OR" not in query
               for query in focus.search_queries)
