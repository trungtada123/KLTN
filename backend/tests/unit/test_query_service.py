from datetime import UTC, datetime
from types import SimpleNamespace

from app.contexts.query.application.service import QueryService


def request(question: str, ticker: str | None = None, as_of=None) -> SimpleNamespace:
    return SimpleNamespace(
        question=question,
        context=SimpleNamespace(ticker=ticker, as_of=as_of),
        dataset_snapshot_id=None,
    )


def test_market_query_returns_price_claim() -> None:
    result = QueryService().answer(request("Giá FPT hiện tại là bao nhiêu?"))
    assert result["status"] == "success"
    assert result["claims"][0]["ticker"] == "FPT"
    assert result["claims"][0]["metric"] == "close"
    assert "VND" in result["answer"]


def test_market_query_routes_indicator_and_fundamental() -> None:
    service = QueryService()
    assert service.answer(request("RSI của FPT?"))["claims"][0]["metric"] == "RSI14"
    assert service.answer(request("P/E VCB là bao nhiêu?"))["claims"][0]["metric"] == "P/E"


def test_query_returns_complete_technical_bundle() -> None:
    result = QueryService().answer(request("Phân tích kỹ thuật FPT"))
    assert result["status"] == "success"
    assert "technical_bundle" in result["warnings"]
    assert {claim["metric"] for claim in result["claims"]} >= {"RSI14", "SMA20", "MACD"}


def test_market_top_can_filter_gainers() -> None:
    result = QueryService().answer(request("Các mã tăng mạnh trên thị trường"))
    assert result["status"] == "success"
    assert all(float(claim["value"]) > 0 for claim in result["claims"])


def test_market_query_normalizes_spaced_ticker_and_compares_two_symbols() -> None:
    service = QueryService()
    assert service.answer(request("giá của F P T hiện tại"))["claims"][0]["ticker"] == "FPT"
    result = service.answer(request("So sánh giá FPT và VCB"))
    assert result["status"] == "success"
    assert {claim["ticker"] for claim in result["claims"]} == {"FPT", "VCB"}


def test_market_query_abstains_without_known_ticker() -> None:
    result = QueryService().answer(request("Tin tức thị trường hôm nay?"))
    assert result["status"] == "insufficient_evidence"
    assert result["claims"] == []
    assert "OHLCV" in result["answer"]
    assert "RSI/MACD" in result["answer"]


def test_market_query_honors_point_in_time_cutoff() -> None:
    cutoff = datetime(2026, 8, 1, 8, tzinfo=UTC)
    result = QueryService().answer(request("Giá FPT?", as_of=cutoff))
    claim = result["claims"][0]
    assert claim["available_at"] <= cutoff.isoformat()
    assert "fundamentals_as_of_limited" in result["warnings"]


def test_market_query_does_not_use_newer_fundamentals_for_old_cutoff() -> None:
    cutoff = datetime(2025, 1, 3, 8, tzinfo=UTC)
    result = QueryService().answer(request("P/E của FPT?", as_of=cutoff))
    assert result["status"] == "insufficient_evidence"
    assert "fundamentals_not_available_at_as_of" in result["warnings"]


def test_market_query_rejects_unserved_snapshot_id() -> None:
    result = QueryService().answer(
        SimpleNamespace(
            question="Giá FPT?",
            context=SimpleNamespace(ticker=None, as_of=None),
            dataset_snapshot_id="snapshot-that-is-not-active",
        )
    )
    assert result["status"] == "insufficient_evidence"
    assert "snapshot_scope_mismatch" in result["warnings"]


def test_live_query_calculates_technical_indicators_from_ssi_closes() -> None:
    rows = [
        {
            "trading_date": f"2026/01/{(index % 28) + 1:02d}",
            "close": 100 + index,
            "high": 102 + index,
            "low": 99 + index,
            "volume": 1000 + index,
        }
        for index in range(220)
    ]
    # Use unique, ordered dates while keeping a compact direct test fixture.
    rows = [
        {**row, "trading_date": f"2026/{(index // 28) + 1:02d}/{(index % 28) + 1:02d}"}
        for index, row in enumerate(rows)
    ]
    result = QueryService.answer_from_live_rows(request("Phân tích kỹ thuật FPT"), rows, "FPT")

    assert result["status"] == "success"
    assert {claim["metric"] for claim in result["claims"]} >= {
        "SMA20",
        "SMA50",
        "SMA200",
        "RSI14",
        "MACD",
    }
    assert "Giá đóng cửa gần nhất" not in result["answer"]


def test_live_query_abstains_when_requested_data_is_not_in_ssi_summary() -> None:
    rows = [
        {
            "trading_date": "2026/09/21",
            "close": 120000,
            "high": 121000,
            "low": 119000,
            "volume": 100000,
        }
    ]
    result = QueryService.answer_from_live_rows(
        request("Doanh thu FPT năm nay bao nhiêu?"), rows, "FPT"
    )

    assert result["status"] == "insufficient_evidence"
    assert result["claims"] == []
    assert "fundamentals" in result["answer"]


def test_live_query_does_not_default_unknown_intent_to_latest_close() -> None:
    result = QueryService.answer_from_live_rows(
        request("Có nên mua FPT không?"),
        [
            {
                "trading_date": "2026/09/21",
                "close": 120000,
                "high": 121000,
                "low": 119000,
                "volume": 100000,
            }
        ],
        "FPT",
    )

    assert result["status"] == "insufficient_evidence"
    assert result["claims"] == []


def test_live_query_limits_one_year_history_to_trading_sessions() -> None:
    rows = [
        {
            "trading_date": f"2026/{(index // 28) + 1:02d}/{(index % 28) + 1:02d}",
            "close": 100 + index,
            "high": 102 + index,
            "low": 99 + index,
            "volume": 1000 + index,
        }
        for index in range(300)
    ]

    result = QueryService.answer_from_live_rows(request("Lịch sử giá FPT 1y"), rows, "FPT")

    assert result["claims"][0]["metric"] == "year"
    assert result["claims"][0]["value"]["bars"] == 252
