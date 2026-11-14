"""Price routing is independent of spelling, issuer availability and providers."""

from types import SimpleNamespace

import pytest
from app.contexts.market.application.price_request import parse_price_request
from app.contexts.news.application.planner import (
    requires_market,
    requires_news,
    resolve_tickers,
)
from app.contexts.query.application.conversation_history import (
    _detect_task,
    _time_scope,
    resolve_followup,
)
from app.integrations.financial_intent import classify_financial_intent


@pytest.mark.parametrize(
    "question",
    [
        "cho mình xin giá fpt mới nhất với ạ, cảm ơn nha",
        "gia F P T gan nhat bn v ban?",
        "Cập nhật lại giá SHS mới nhất giúp tôi.",
        "Giá SHS lúc 10:30 hôm nay",
        "Giá mới nhất là bao nhiêu?",
        "Gia moi nhat la bao nhieu?",
        "Giá khớp lệnh HPG ngay bây giờ?",
        "refresh the latest price please",
    ],
)
def test_pure_price_request_routes_only_to_market_even_without_a_ticker(question):
    assert requires_market(question)
    assert not requires_news(question)


@pytest.mark.parametrize(
    "question",
    [
        "Tin tức fpt và giá đóng cửa gần nhất?",
        "Tin HPG và giá mới nhất",
        "Tin và giá mới nhất là bao nhiêu?",
        "Cập nhật tin tức SHS và giá hiện tại",
    ],
)
def test_explicit_news_and_price_keeps_both_agents(question):
    assert requires_news(question)
    assert requires_market(question)


@pytest.mark.parametrize(
    "question",
    [
        "Thực hư tin NVIDIA mất 15 tỷ USD là sao?",
        "NVIDIA có tin gì mới?",
        "Cập nhật FPT mới nhất",
        "Tin chuyên gia đánh giá triển vọng FPT ra sao?",
    ],
)
def test_verification_news_and_ordinary_vietnamese_compounds_remain_news(question):
    assert requires_news(question)
    assert not requires_market(question)


def test_price_routing_does_not_turn_lowercase_article_words_into_ticker_evidence():
    assert resolve_tickers("chuyen gia danh gia", user_query=True) == []
    assert resolve_tickers("latest gas prices and a bid for a contract") == []
    assert resolve_tickers("tin fpt", user_query=True) == ["FPT"]


@pytest.mark.parametrize(
    "question",
    [
        "Đọc BCTC hợp nhất năm 2025 của FPT",
        "Phân tích báo cáo tài chính quý 2 năm 2026 của HPG",
    ],
)
def test_explicit_financial_report_routing_still_has_its_own_intent(question):
    assert classify_financial_intent(question) == "financial"


class _PreviousTurnRead:
    def __init__(self, previous):
        self.previous = previous

    def scalars(self, _statement):
        return [self.previous]


def _ticker_followup(previous_question, next_question="Còn VCB thì sao?"):
    previous = SimpleNamespace(
        id="previous-price-turn",
        request_context={
            "followup": {
                "task": _detect_task(previous_question),
                "tickers": ["FPT"],
                "topics": [],
                "time_scope": _time_scope(previous_question, {}),
            },
            "resolved_context": {},
        },
        request_options={},
    )
    return resolve_followup(
        _PreviousTurnRead(previous), "conversation", next_question, {}, None
    )


@pytest.mark.parametrize(
    "question",
    ["Giá đóng cửa FPT gần nhất?", "gia dong cua fpt gan nhat?"],
)
def test_ticker_followup_preserves_explicit_close(question):
    resolved = _ticker_followup(question)
    intent = parse_price_request(resolved.resolved_question)
    assert resolved.context["context"]["ticker"] == "VCB"
    assert intent.explicit_close
    assert not intent.wants_intraday
    assert "FPT" not in resolved.resolved_question


def test_ticker_followup_preserves_current_price_and_relative_now():
    resolved = _ticker_followup("Giá FPT hiện tại là bao nhiêu?")
    intent = parse_price_request(resolved.resolved_question)
    assert intent.wants_intraday
    assert not intent.explicit_close
    assert resolved.context["followup"]["time_scope"] == {"kind": "relative", "value": "now"}


def test_ticker_followup_keeps_close_metric_and_the_exact_historical_day():
    resolved = _ticker_followup("Giá đóng cửa FPT ngày 07/10/2026?")
    intent = parse_price_request(resolved.resolved_question)
    assert intent.explicit_close
    assert intent.requested_date.isoformat() == "2026-10-07"
    assert resolved.context["followup"]["time_scope"] == {
        "kind": "date", "value": "07/10/2026"
    }


def test_existing_stored_latest_price_task_remains_usable():
    resolved = _ticker_followup("Giá FPT gần nhất?")
    assert resolved.context["followup"]["task"] == "latest_price"
    assert requires_market(resolved.resolved_question)
    assert not requires_news(resolved.resolved_question)


def test_spaced_ticker_followup_replaces_previous_ticker_without_changing_close_intent():
    resolved = _ticker_followup("gia dong cua fpt gan nhat?", "con V C B thi sao?")
    assert resolved.context["context"]["ticker"] == "VCB"
    assert parse_price_request(resolved.resolved_question).explicit_close


def test_followup_preserves_a_date_range_even_with_a_dash_separator():
    scope = _time_scope("Lịch sử giá FPT 01/10/2026 - 07/10/2026", {})
    assert scope == {"kind": "date_range", "value": ["01/10/2026", "07/10/2026"]}


def test_literal_reply_can_supply_a_live_symbol_outside_dashboard_list():
    resolved = _ticker_followup("Giá FPT gần nhất?", "SHS")
    assert resolved.context["context"]["ticker"] == "SHS"
    assert resolved.resolved_question == "Giá gần nhất của SHS"
