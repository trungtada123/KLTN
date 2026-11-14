from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from app.api.v1.query import QueryRequest
from app.contexts.market.infrastructure.live_price_data import (
    MarketPriceRequestError,
    append_price_freshness,
    attach_price_metadata,
    cache_scope,
    read_price_rows,
    request_window,
)
from app.contexts.market.infrastructure.ssi_normalizers import SsiPayloadError
from app.contexts.query.application.service import QueryService

NOW = datetime(2026, 11, 8, 12, tzinfo=UTC)


def row(day, close, opened=None):
    return {
        "symbol": "FPT",
        "tradingDate": day,
        "open": opened or close,
        "close": close,
        "high": close + 10,
        "low": close - 10,
        "totalMatch": 123,
    }


@pytest.mark.asyncio
async def test_latest_uses_recent_window_and_reads_every_advertised_page():
    client = type("Client", (), {})()
    client.securities_summary = AsyncMock(
        side_effect=[
            {"pagesCount": 2, "data": [row("2026/11/05", 100)]},
            {"pagesCount": 2, "data": [row("2026/11/06", 110)]},
        ]
    )
    rows = await read_price_rows(client, "FPT", "Giá FPT mới nhất?", now=NOW)
    assert [r["trading_date"] for r in rows] == ["2026-11-05", "2026-11-06"]
    assert client.securities_summary.await_count == 2
    start, end = client.securities_summary.await_args_list[0].args[1:]
    assert (end.date() - start.date()).days == 10
    assert rows[-1]["_market_received_at"] == NOW.isoformat()


@pytest.mark.asyncio
async def test_exact_historical_date_uses_its_own_window_not_recent_quote():
    client = type("Client", (), {})()
    client.securities_summary = AsyncMock(return_value={"data": [row("2025/06/30", 100)]})
    rows = await read_price_rows(client, "FPT", "Giá đóng cửa FPT ngày 30/06/2025?", now=NOW)
    start, end = client.securities_summary.await_args.args[1:]
    assert str(start.date()) == str(end.date()) == "2025-06-30"
    assert rows[0]["trading_date"] == "2025-06-30"


@pytest.mark.asyncio
async def test_future_date_does_not_call_provider():
    client = type("Client", (), {})()
    client.securities_summary = AsyncMock()
    with pytest.raises(MarketPriceRequestError, match="tương lai"):
        await read_price_rows(client, "FPT", "Giá FPT ngày 30/06/2035?", now=NOW)
    client.securities_summary.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_specific_minute_never_becomes_another_daily_close():
    client = type("Client", (), {})()
    client.ohlc = AsyncMock(return_value={"data": []})
    client.securities_summary = AsyncMock()
    with pytest.raises(MarketPriceRequestError, match="đúng giờ"):
        await read_price_rows(client, "FPT", "Giá FPT lúc 10:30 hôm nay?", now=NOW)
    client.securities_summary.assert_not_awaited()


@pytest.mark.asyncio
async def test_minute_outage_retains_labelled_daily_source_without_calling_it_realtime():
    client = type("Client", (), {})()
    client.ohlc = AsyncMock(side_effect=TimeoutError)
    client.securities_summary = AsyncMock(return_value={"data": [row("2026/11/06", 100)]})
    rows = await read_price_rows(client, "FPT", "Giá FPT ngay bây giờ?", now=NOW)
    result = QueryService.answer_from_live_rows(
        QueryRequest(question="Giá FPT ngay bây giờ?"), rows, "FPT"
    )
    attach_price_metadata(result, rows)
    result = append_price_freshness(result)
    assert result["status"] == "partial"
    assert "06/11/2026" in result["answer"]
    assert "khớp lệnh tức thời" in result["answer"]
    assert result["claims"][0]["available_at"] == NOW.isoformat()


def test_open_and_historical_date_are_not_silently_replaced_with_latest_close():
    rows = [
        {
            "trading_date": "2025-06-30",
            "open": 95,
            "close": 100,
            "high": 110,
            "low": 90,
            "volume": 10,
        },
        {
            "trading_date": "2026-11-06",
            "open": 105,
            "close": 120,
            "high": 130,
            "low": 100,
            "volume": 20,
        },
    ]
    old = QueryService.answer_from_live_rows(
        QueryRequest(question="Giá mở cửa FPT ngày 30/06/2025?"), rows, "FPT"
    )
    assert old["claims"][0]["value"] == {"open": 95, "date": "30/06/2025"}
    missing = QueryService.answer_from_live_rows(
        QueryRequest(question="Giá FPT ngày 01/07/2025?"), rows, "FPT"
    )
    assert missing["claims"] == []
    assert "phiên khác" in missing["answer"]


@pytest.mark.parametrize(
    "question,expected",
    [
        ("Cập nhật lại giá SHS mới nhất giúp tôi.", "SHS"),
        ("gia shs gan nhat", "SHS"),
        ("Giá SHS lúc 10:30 hôm nay?", "SHS"),
        ("Giá mới nhất là bao nhiêu?", None),
        ("GIA MOI NHAT BAO NHIEU?", None),
        ("Tin tức mới nhất", None),
    ],
)
def test_live_symbol_candidate_is_not_limited_to_dashboard_display_list(question, expected):
    assert QueryService().live_ticker_for(question) == expected


def test_price_format_keeps_provider_decimals_instead_of_silently_rounding():
    rows = [
        {
            "symbol": "FPT",
            "trading_date": "2025-06-30",
            "close": "91223.199",
            "open": "90991.668",
            "high": "92000",
            "low": "90000",
            "volume": "10",
        }
    ]
    result = QueryService.answer_from_live_rows(
        QueryRequest(question="Giá đóng cửa FPT ngày 30/06/2025?"), rows, "FPT"
    )
    assert "91.223,199 VND" in result["answer"]
    assert result["claims"][0]["value"]["close"] == 91223.199


def test_cache_keys_separate_history_current_and_requested_clock():
    keys = {
        cache_scope(q)
        for q in [
            "Giá FPT?",
            "Lịch sử giá FPT?",
            "Giá FPT lúc 10:30 hôm nay?",
            "Giá FPT lúc 10:40 hôm nay?",
        ]
    }
    assert len(keys) == 4
    with pytest.raises(MarketPriceRequestError):
        request_window("Giá FPT ngày 31/02/2025?", NOW)


@pytest.mark.asyncio
async def test_simple_price_is_not_rewritten_by_llm(monkeypatch):
    from app.api.v1 import query

    editor = AsyncMock()
    monkeypatch.setattr(query, "synthesize_news_result", editor)
    result = {
        "answer": "Giá đóng cửa FPT: 100 VND, phiên 06/11/2026.",
        "claims": [
            {
                "ticker": "FPT",
                "metric": "close",
                "market_data": {
                    "kind": "daily_summary",
                    "trading_date": "2026-11-06",
                    "fetched_at": NOW.isoformat(),
                    "cache_hit": True,
                },
            }
        ],
    }
    final = await query._compose_final_answer(
        QueryRequest(question="Giá FPT mới nhất?"), result, None
    )
    assert "06/11/2026" in final["answer"] and "cache nội bộ" in final["answer"]
    assert "08/11/2026 là Chủ nhật" in final["answer"]
    editor.assert_not_awaited()


@pytest.mark.asyncio
async def test_verified_minute_success_retains_actual_event_time_and_source_label():
    client = type("Client", (), {})()
    client.ohlc = AsyncMock(
        return_value={
            "data": [
                {
                    "symbol": "FPT",
                    "timestamp": "2026-11-08T10:30:00+07:00",
                    "open": "99",
                    "close": "100",
                    "high": "101",
                    "low": "98",
                    "volume": "123",
                }
            ],
        }
    )
    client.securities_summary = AsyncMock()
    question = "Giá FPT lúc 10:30 hôm nay?"
    rows = await read_price_rows(client, "FPT", question, now=NOW)
    assert rows[0]["_market_event_at"] == "2026-11-08T03:30:00+00:00"
    result = QueryService.answer_from_live_rows(QueryRequest(question=question), rows, "FPT")
    attach_price_metadata(result, rows)
    append_price_freshness(result)
    assert result["status"] == "success"
    assert "nến một phút" in result["answer"]
    assert "bản tổng hợp theo ngày" not in result["answer"]
    client.securities_summary.assert_not_awaited()


@pytest.mark.asyncio
async def test_current_price_with_an_old_minute_has_an_explicit_delay_warning():
    client = type("Client", (), {})()
    client.ohlc = AsyncMock(
        return_value={
            "data": [
                {
                    "symbol": "FPT",
                    "timestamp": "2026-11-08T10:30:00+07:00",
                    "open": "99",
                    "close": "100",
                    "high": "101",
                    "low": "98",
                    "volume": "123",
                }
            ]
        }
    )
    rows = await read_price_rows(client, "FPT", "Giá FPT ngay bây giờ?", now=NOW)
    result = QueryService.answer_from_live_rows(
        QueryRequest(question="Giá FPT ngay bây giờ?"), rows, "FPT"
    )
    attach_price_metadata(result, rows)
    append_price_freshness(result)
    assert result["status"] == "partial"
    assert "hơn 5 phút" in result["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("symbol", [None, "VCB"])
async def test_minute_without_verified_symbol_never_becomes_requested_ticker(symbol):
    client = type("Client", (), {})()
    candle = {
        "timestamp": "2026-11-08T10:30:00+07:00",
        "open": "99",
        "close": "100",
        "high": "101",
        "low": "98",
        "volume": "123",
    }
    if symbol is not None:
        candle["symbol"] = symbol
    client.ohlc = AsyncMock(return_value={"data": [candle]})
    client.securities_summary = AsyncMock()
    with pytest.raises(MarketPriceRequestError, match="đúng giờ"):
        await read_price_rows(client, "FPT", "Giá FPT lúc 10:30 hôm nay?", now=NOW)
    client.securities_summary.assert_not_awaited()


def test_current_close_cache_does_not_reuse_minute_candle():
    assert cache_scope("Giá FPT hiện tại?") != cache_scope("Giá đóng cửa FPT hiện tại?")
    assert cache_scope("Giá đóng cửa FPT hiện tại?") == cache_scope("Giá đóng cửa FPT?")
    assert cache_scope("Lịch sử giá FPT hiện tại?") == cache_scope("Lịch sử giá FPT?")


@pytest.mark.asyncio
async def test_intraday_history_keeps_requested_range_instead_of_only_today():
    client = type("Client", (), {})()
    client.ohlc = AsyncMock()
    client.securities_summary = AsyncMock(return_value={"data": [row("2026/11/05", 100)]})
    rows = await read_price_rows(
        client, "FPT", "Biến động giá FPT trong phiên từ 05/11/2026 đến 06/11/2026?", now=NOW
    )
    start, end = client.securities_summary.await_args.args[1:]
    assert (str(start.date()), str(end.date())) == ("2026-11-05", "2026-11-06")
    assert rows[0]["_market_intraday_note"] == "minute_history_unavailable"
    client.ohlc.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "second", [{"pagesCount": 1, "data": [row("2026/11/06", 101)]}, {"pagesCount": 2, "data": []}]
)
async def test_incomplete_or_changing_summary_pagination_is_rejected(second):
    client = type("Client", (), {})()
    client.securities_summary = AsyncMock(
        side_effect=[
            {"pagesCount": 2, "data": [row("2026/11/05", 100)]},
            second,
        ]
    )
    with pytest.raises(SsiPayloadError, match="pagination|advertised"):
        await read_price_rows(client, "FPT", "Giá FPT?", now=NOW)


@pytest.mark.asyncio
async def test_full_unadvertised_summary_page_requires_a_completion_page():
    client = type("Client", (), {})()
    client.securities_summary = AsyncMock(
        side_effect=[
            {"data": [row("2026/11/05", 100)] * 1000},
            {"data": []},
        ]
    )
    rows = await read_price_rows(client, "FPT", "Giá FPT?", now=NOW)
    assert len(rows) == 1
    assert client.securities_summary.await_count == 2


@pytest.mark.asyncio
async def test_zero_advertised_pages_is_empty_data_only():
    client = type("Client", (), {})()
    client.securities_summary = AsyncMock(return_value={"pagesCount": 0, "data": []})
    assert await read_price_rows(client, "FPT", "Giá FPT?", now=NOW) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["trước ngày", "sau ngày", "before", "after", "đến ngày"])
async def test_single_ambiguous_date_boundary_requests_a_bounded_range(boundary):
    client = type("Client", (), {})()
    client.securities_summary = AsyncMock()
    with pytest.raises(MarketPriceRequestError, match="khoảng từ ngày") as error:
        await read_price_rows(client, "FPT", f"Giá FPT {boundary} 05/11/2026?", now=NOW)
    assert error.value.code == "market_open_date_boundary_unsupported"
    client.securities_summary.assert_not_awaited()
