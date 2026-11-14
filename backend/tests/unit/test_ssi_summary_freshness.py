from datetime import UTC, date, datetime

import pytest
from app.contexts.market.infrastructure.ssi_normalizers import (
    SsiPayloadError,
    normalize_daily_summary,
)

OBSERVED = datetime(2026, 11, 8, 8, tzinfo=UTC)


def summary(*rows: dict[str, object], **bounds: object) -> list[dict[str, object]]:
    return normalize_daily_summary(
        {"data": list(rows)}, ticker="FPT", observed_at=OBSERVED, **bounds
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026/11/06", "2026-11-06"),
        ("2026-11-06", "2026-11-06"),
        ("06/11/2026", "2026-11-06"),
        ("2026-11-06T23:30:00Z", "2026-11-07"),
        ("2026-11-07T01:30:00+09:00", "2026-11-06"),
        ("2026-11-06 14:30:00", "2026-11-06"),
    ],
)
def test_summary_dates_are_vietnam_trading_dates(raw: str, expected: str) -> None:
    rows = summary({"symbol": "FPT", "tradingDate": raw, "close": "100.00"})
    assert rows[0]["trading_date"] == expected
    assert rows[0]["close"] == "100.00"


def test_summary_keeps_new_timestamped_rows_and_sorts_by_trading_date() -> None:
    rows = summary(
        {"symbol": "FPT", "tradingDate": "2026-11-06T14:30:00+07:00", "close": "101"},
        {"symbol": "FPT", "tradingDate": "2026/11/05", "close": "100"},
    )
    assert [row["close"] for row in rows] == ["100", "101"]


def test_summary_requires_actual_matching_symbol() -> None:
    rows = summary(
        {"symbol": "VCB", "tradingDate": "2026-11-07", "close": "999"},
        {"tradingDate": "2026-11-07", "close": "999"},
        {"symbol": " fpt ", "tradingDate": "2026-11-06", "close": "100"},
    )
    assert rows == [{"symbol": "FPT", "trading_date": "2026-11-06", "close": "100"}]
    with pytest.raises(SsiPayloadError, match="no valid rows"):
        summary({"symbol": "VCB", "tradingDate": "2026-11-06", "close": "100"})


@pytest.mark.parametrize("close", ["NaN", "Infinity", "-Infinity", "0", "-1", "invalid", ""])
def test_summary_rejects_invalid_supplied_closes_instead_of_selecting_older(close: str) -> None:
    with pytest.raises(SsiPayloadError):
        summary(
            {"symbol": "FPT", "tradingDate": "2026-11-05", "close": "99"},
            {"symbol": "FPT", "tradingDate": "2026-11-06", "close": close},
        )


def test_summary_bounds_and_observation_exclude_future_rows() -> None:
    rows = summary(
        {"symbol": "FPT", "tradingDate": "2026-11-04", "close": "98"},
        {"symbol": "FPT", "tradingDate": "2026-11-05", "close": "99"},
        {"symbol": "FPT", "tradingDate": "2026-11-06", "close": "100"},
        {"symbol": "FPT", "tradingDate": "2026-11-07", "close": "101"},
        {"symbol": "FPT", "tradingDate": "2026-11-09", "close": "102"},
        start=date(2026, 11, 5),
        end=datetime(2026, 11, 6, 23, tzinfo=UTC),
    )
    # The UTC end falls on November 7 in Vietnam.
    assert [row["close"] for row in rows] == ["99", "100", "101"]
    with pytest.raises(SsiPayloadError, match="no valid rows"):
        summary({"symbol": "FPT", "tradingDate": "2026-11-08T08:00:01Z", "close": "102"})


def test_summary_rejects_conflicting_latest_duplicate() -> None:
    with pytest.raises(SsiPayloadError, match="conflicting"):
        summary(
            {"symbol": "FPT", "tradingDate": "2026-11-05", "close": "99"},
            {"symbol": "FPT", "tradingDate": "2026/11/06", "close": "100"},
            {"symbol": "FPT", "tradingDate": "2026-11-06T14:00:00+07:00", "close": "101"},
        )


def test_summary_deduplicates_equivalent_numbers_and_preserves_fields() -> None:
    rows = summary(
        {
            "symbol": "FPT",
            "tradingDate": "2026-11-06",
            "close": "100",
            "open": "98",
            "high": "102",
            "low": "97",
            "totalMatch": "1234",
            "priceChange": "1.5",
            "priceChangePercentage": "1.52",
        },
        {"symbol": "FPT", "tradingDate": "2026/11/06", "close": "100.00"},
    )
    assert rows == [
        {
            "symbol": "FPT",
            "trading_date": "2026-11-06",
            "close": "100.00",
            "open": "98",
            "high": "102",
            "low": "97",
            "volume": "1234",
            "price_change": "1.5",
            "price_change_percentage": "1.52",
        }
    ]


def test_summary_preserves_partial_fields_and_rejects_invalid_date() -> None:
    assert summary({"symbol": "FPT", "tradingDate": "2026-11-06", "volume": "1234"}) == [
        {"symbol": "FPT", "trading_date": "2026-11-06", "volume": "1234"}
    ]
    with pytest.raises(SsiPayloadError, match="tradingDate"):
        summary({"symbol": "FPT", "tradingDate": "not-a-date", "close": "100"})


def test_summary_rejects_reversed_bounds() -> None:
    with pytest.raises(SsiPayloadError, match="end must not precede start"):
        summary(start=date(2026, 11, 7), end=date(2026, 11, 6))
