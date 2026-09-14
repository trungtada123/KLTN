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


def test_market_query_abstains_without_known_ticker() -> None:
    result = QueryService().answer(request("Tin tức thị trường hôm nay?"))
    assert result["status"] == "insufficient_evidence"
    assert result["claims"] == []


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
