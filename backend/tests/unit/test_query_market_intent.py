"""News impact analysis must not silently replace the requested SSI price."""

from app.contexts.query.application.service import QueryService
from test_query_service import request


def test_news_impact_with_explicit_price_returns_the_price():
    rows = [
        {
            "trading_date": "2026/10/08",
            "close": 59700,
            "high": 60000,
            "low": 59000,
            "volume": 100000,
        }
    ]
    result = QueryService.answer_from_live_rows(
        request("Tin tức FPT và giá đóng cửa gần nhất, phân tích ảnh hưởng có điều kiện."),
        rows,
        "FPT",
    )
    assert result["status"] == "success"
    assert [claim["metric"] for claim in result["claims"]] == ["close"]
    assert result["claims"][0]["value"]["close"] == 59700
    assert result["claims"][0]["value"]["date"] == "08/10/2026"
    assert "59.700" in result["answer"]


def test_explicit_technical_request_in_news_keeps_the_history_requirement():
    rows = [
        {
            "trading_date": "2026/10/08",
            "close": 59700,
            "high": 60000,
            "low": 59000,
            "volume": 100000,
        }
    ]
    result = QueryService.answer_from_live_rows(
        request("Tin tức FPT và phân tích kỹ thuật RSI."), rows, "FPT"
    )
    assert result["status"] == "insufficient_evidence"
    assert result["claims"] == []
    assert "insufficient_price_history_for_indicators" in result["warnings"]
