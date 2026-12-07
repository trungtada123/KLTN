"""Price lookups reuse registered company aliases, not a symbol-only parser."""

import pytest
from app.contexts.query.application.service import QueryService


@pytest.mark.parametrize(
    "question,ticker",
    [
        ("giá techcombank bao nhiêu", "TCB"),
        ("Techcombank đang có giá bao nhiêu?", "TCB"),
        ("Giá của TECHCOMBANK mới nhất?", "TCB"),
        ("Cho tui giá vietcombank đi bạn", "VCB"),
        ("Giá cổ phiếu Hòa Phát bao nhiêu?", "HPG"),
        ("gia hoa phat gan nhat", "HPG"),
        ("Giá Ngân hàng Ngoại thương Việt Nam?", "VCB"),
        ("Giá Thế Giới Di Động phiên mới nhất?", "MWG"),
        ("Giá FPT Retail?", "FRT"),
        ("Giá FPT Telecom?", "FOX"),
        ("Giá HCM Securities?", "HCM"),
        ("Giá Techcombank (TCB) bao nhiêu VND?", "TCB"),
        ("gia F P T gan nhat?", "FPT"),
    ],
)
def test_one_supported_company_name_resolves_in_both_query_paths(question, ticker):
    service = QueryService()
    assert service.ticker_for(question) == ticker
    assert service.live_ticker_for(question) == ticker


@pytest.mark.parametrize(
    "question",
    [
        "Giá nhà tại TP HCM?",
        "Giá gas mới nhất?",
        "Giá hiện tại bao nhiêu VND?",
        "Giá ceo của công ty này?",
        "Giá Techcombank và Vietcombank?",
        "Giá FPT và Techcombank?",
    ],
)
def test_unresolved_or_multiple_companies_do_not_revive_a_rejected_symbol(question):
    service = QueryService()
    assert service.ticker_for(question) is None
    assert service.live_ticker_for(question) is None


@pytest.mark.parametrize("question", ["Giá SHS gần nhất?", "gia shs gan nhat"])
def test_unknown_dashboard_symbol_still_can_be_checked_against_ssi(question):
    assert QueryService().live_ticker_for(question) == "SHS"


def test_vnd_currency_does_not_hide_the_explicit_vnd_instrument():
    service = QueryService()
    assert service.ticker_for("Giá cổ phiếu VND bao nhiêu VND?") == "VND"
