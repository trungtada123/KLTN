import pytest
from datetime import UTC, datetime, timedelta

from app.contexts.news.application.topic_scope import (
    ambiguous_symbol, public_symbol_news, topic_scope,
)
from app.contexts.news.domain.models import NewsQuery


def make_query(question, *symbols):
    now = datetime.now(UTC)
    return NewsQuery(
        question=question, tickers=list(symbols), as_of=now, window_end=now,
        window_start=now - timedelta(days=7), source_ids=("cafef",),
        mode="snapshot", snapshot_id="frozen",
    )


@pytest.mark.parametrize("question,symbol", [
    ("Hội nghị G20 có gì mới?", "G20"), ("Thượng đỉnh G7", "G7"),
    ("Hội nghị COP29", "COP29"), ("Công nghệ AI", "AI"),
    ("Diễn đàn APEC", "APEC"), ("Hiệp định CPTPP", "CPTPP"),
])
def test_event(question, symbol):
    q = make_query(question, symbol)
    scoped = topic_scope(q, question)
    assert not scoped.tickers
    assert (symbol,) in scoped.search_focus.required_topic_groups
    assert scoped.snapshot_id == q.snapshot_id and scoped.source_ids == q.source_ids
    assert scoped.window_start == q.window_start and scoped.window_end == q.window_end


@pytest.mark.parametrize("question", [
    "Mã G20 có tin gì mới?", "Cổ phiếu G20", "G20 báo lãi", "Cổ tức G20",
    "Doanh nghiệp G20", "Tin tức về công ty G20", "Tình hình G20 chia cổ tức",
])
def test_explicit_issuer(question):
    q = make_query(question, "G20")
    assert topic_scope(q, question, empty_issuer=True) == q


def test_mixed():
    q = make_query("FPT tại hội nghị G20", "FPT", "G20")
    assert topic_scope(q, q.question).tickers == ["FPT"]
    assert topic_scope(make_query("FPT có hoạt động gì về AI?", "FPT"), "FPT có hoạt động gì về AI?").tickers == ["FPT"]


def test_empty_issuer():
    q = make_query("Tin tức mới về g20", "G20")
    assert ambiguous_symbol(q, q.question) and public_symbol_news(q.question)
    assert topic_scope(q, q.question) == q
    assert not topic_scope(q, q.question, empty_issuer=True).tickers
    assert not ambiguous_symbol(make_query("Tin mới về FPT", "FPT"), "Tin mới về FPT")


@pytest.mark.parametrize("question", [
    "Tài khoản của tôi có G20", "Tin về G20 tôi mua 200 cổ phiếu",
    "Tin về G20 20000", "Tin về G20 5%", "Tin về G20%", "Tin về 200",
    "Tin về G20 trong danh mục", "G20", "Mã PIN 1234",
])
def test_no_private_bypass(question):
    assert not public_symbol_news(question)
