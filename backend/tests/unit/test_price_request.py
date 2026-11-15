from dataclasses import FrozenInstanceError
from datetime import date

import pytest
from app.contexts.market.application.price_request import (
    fold_price_text,
    parse_price_request,
)


@pytest.mark.parametrize(
    "question",
    [
        "cho mình xin giá fpt mới nhất với ạ, cảm ơn nha",
        "gia F P T gan nhat bn v ban?",
        "Giá FPT hiện tại là bao nhiêu?",
    ],
)
def test_noisy_latest_price_preserves_latest_intent(question):
    intent = parse_price_request(question)
    assert intent.mode == "latest"
    assert intent.is_price_request
    assert intent.requested_date is None
    assert not intent.requires_history


@pytest.mark.parametrize("question", ["Giá đóng cửa FPT gần nhất?", "gia dong cua fpt?"])
def test_explicit_close_is_not_collapsed_to_current_price(question):
    intent = parse_price_request(question)
    assert intent.mode == "close"
    assert intent.explicit_close
    assert not intent.wants_intraday


@pytest.mark.parametrize(
    ("token", "expected"),
    [("07/10/2026", date(2026, 10, 7)), ("2026-10-07", date(2026, 10, 7))],
)
def test_single_historical_date_is_exact(token, expected):
    intent = parse_price_request(f"Giá đóng cửa FPT ngày {token}?")
    assert intent.mode == "historical"
    assert intent.requested_date == expected
    assert intent.explicit_close
    assert intent.date_tokens == (token,)
    assert not intent.invalid_date
    assert not intent.is_date_range


@pytest.mark.parametrize(
    "question",
    [
        "Lịch sử giá FPT từ 01/10/2026 đến 07/10/2026?",
        "gia FPT 2026-10-01 - 2026-10-07",
        "Giá FPT từ 07/10/2026 đến nay?",
        "Giá FPT trước ngày 07/10/2026?",
    ],
)
def test_range_or_date_boundary_is_never_reduced_to_one_exact_date(question):
    intent = parse_price_request(question)
    assert intent.is_date_range
    assert intent.requested_date is None
    assert intent.requires_history


@pytest.mark.parametrize("token", ["31/02/2026", "2026-13-01"])
def test_invalid_date_is_retained_for_caller_to_reject(token):
    intent = parse_price_request(f"Giá FPT ngày {token}")
    assert intent.mode == "historical"
    assert intent.date_tokens == (token,)
    assert intent.invalid_date
    assert intent.requested_date is None


def test_future_date_is_not_silently_replaced_by_today():
    intent = parse_price_request("Giá FPT ngày 01/01/2099")
    assert intent.requested_date == date(2099, 1, 1)
    assert not intent.invalid_date


def test_vietnamese_pronoun_toi_is_not_a_date_range_boundary():
    intent = parse_price_request("Cho tôi xin giá FPT ngày 07/10/2026?")
    assert intent.requested_date == date(2026, 10, 7)
    assert not intent.is_date_range


@pytest.mark.parametrize(
    "question",
    [
        "Giá khớp lệnh FPT ngay bây giờ?",
        "gia fpt realtime",
        "Giá FPT lúc 10:30 hôm nay?",
        "Giá FPT lúc 10h30 hôm nay?",
    ],
)
def test_intraday_and_explicit_clock_are_preserved(question):
    intent = parse_price_request(question)
    assert intent.wants_intraday
    assert intent.mode == "latest"


def test_today_close_still_means_close_and_keeps_today_constraint():
    intent = parse_price_request("Giá đóng cửa FPT hôm nay?")
    assert intent.wants_today
    assert intent.mode == "close"
    assert not intent.wants_intraday
    assert intent.requested_date is None


@pytest.mark.parametrize(
    "question",
    [
        "Cập nhật lại giá FPT giúp mình",
        "lam moi gia fpt",
        "lấy giá mới nhất của FPT",
        "refresh FPT price",
    ],
)
def test_natural_refresh_is_distinct_from_an_ordinary_cached_lookup(question):
    assert parse_price_request(question).force_refresh
    assert not parse_price_request("Giá FPT gần nhất?").force_refresh


@pytest.mark.parametrize(
    "question",
    [
        "Lịch sử giá FPT",
        "Phân tích kỹ thuật FPT",
        "RSI14 FPT",
        "MACD FPT",
        "SMA 200 FPT",
        "Giá FPT trong 7 ngày qua",
        "Giá FPT 1 tuần qua",
        "Biến động FPT từ đầu tháng đến nay",
    ],
)
def test_history_and_technical_requests_do_not_become_one_latest_price(question):
    assert parse_price_request(question).requires_history


def test_folding_and_immutability_do_not_rewrite_the_question():
    question = "  GIÁ ĐÓNG CỬA F P T  "
    assert fold_price_text(question) == "gia dong cua f p t"
    intent = parse_price_request(question)
    assert question == "  GIÁ ĐÓNG CỬA F P T  "
    with pytest.raises(FrozenInstanceError):
        intent.mode = "latest"  # type: ignore[misc]


def test_unrelated_request_has_no_price_cue():
    assert not parse_price_request("Tin tức FPT").is_price_request
