from unittest.mock import AsyncMock, patch

import pytest
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    GeminiRateLimitError,
    GeminiTextToSql,
    GeminiUnavailable,
    execute_readonly_sql,
    validate_readonly_select,
)
from app.core.config import get_settings
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


def test_gemini_sql_validator_accepts_single_select() -> None:
    assert validate_readonly_select(" SELECT ticker, close FROM price_bars ") == (
        "SELECT ticker, close FROM price_bars"
    )


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE price_bars SET close = 0",
        "SELECT * FROM price_bars; DELETE FROM instruments",
        "DROP TABLE price_bars",
        "PRAGMA table_info(price_bars)",
        "SELECT ticker FROM instruments -- comment",
        "WITH p AS (SELECT ticker FROM instruments) SELECT ticker FROM p",
        "SELECT ticker FROM instruments UNION SELECT id FROM users",
        "SELECT i.ticker FROM instruments i, users u",
        "SELECT pg_sleep(10)",
    ],
)
def test_gemini_sql_validator_rejects_mutation_or_multiple_statements(sql: str) -> None:
    with pytest.raises(ValueError):
        validate_readonly_select(sql)


def test_execute_readonly_sql_is_bounded_and_market_scoped() -> None:
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("create table instruments (ticker text)")
        connection.exec_driver_sql("insert into instruments values ('FPT'), ('VCB')")
    with Session(engine) as session:
        rows = execute_readonly_sql(session, "SELECT ticker FROM instruments")
    assert rows == [{"ticker": "FPT"}, {"ticker": "VCB"}]


def test_execute_readonly_sql_rejects_non_market_tables() -> None:
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("create table users (id text)")
    with Session(engine) as session:
        with pytest.raises(ValueError, match="Market"):
            execute_readonly_sql(session, "SELECT id FROM users")


def test_market_schema_documents_queryable_fields_and_private_scope() -> None:
    from app.api.v1.query import query_schema
    from app.contexts.query.infrastructure.gemini_text_to_sql import QUERY_SCHEMA

    schema = query_schema()
    assert "market_cap" in QUERY_SCHEMA
    assert "dividend_yield" in QUERY_SCHEMA
    assert "portfolio_snapshots" in QUERY_SCHEMA
    assert "không được truy vấn" in QUERY_SCHEMA
    assert "SMA, RSI, MACD" in schema["capabilities"][2]
    assert "P/E" in str(schema["capabilities"])


def test_execute_readonly_sql_rejects_unknown_join_even_when_market_table_is_present() -> None:
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("create table instruments (ticker text)")
    with Session(engine) as session:
        with pytest.raises(ValueError, match="Market"):
            execute_readonly_sql(
                session,
                "SELECT i.ticker FROM instruments i JOIN users u ON u.id = i.ticker",
            )


def test_gemini_request_budget_reserves_three_calls_per_question(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "gemini_requests_per_minute", 15)
    monkeypatch.setattr(settings, "gemini_requests_per_day", 500)
    client = GeminiTextToSql()
    for _ in range(5):
        client._allow("user-a")
    with pytest.raises(GeminiRateLimitError):
        client._allow("user-a")


@pytest.mark.asyncio
async def test_gemini_provider_http_error_is_sanitized(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_enabled", True)
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")
    client = GeminiTextToSql()
    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as post:
        import httpx

        post.side_effect = httpx.ConnectError("secret endpoint detail")
        with pytest.raises(GeminiUnavailable, match="provider unavailable"):
            await client._generate("hello")


def test_execute_readonly_sql_enforces_max_rows_bounds() -> None:
    engine = create_engine("sqlite://")
    with Session(engine) as session:
        with pytest.raises(ValueError, match="max_rows"):
            execute_readonly_sql(session, "SELECT 1 FROM instruments", max_rows=0)


@pytest.mark.asyncio
async def test_live_query_cache_reuses_recent_data_but_refresh_bypasses_it(monkeypatch) -> None:
    from app.api.v1 import query as query_api

    query_api._live_cache.clear()
    query_api._live_locks.clear()
    load = AsyncMock(return_value=("FPT", [{"close": 120000}]))
    monkeypatch.setattr(query_api.service, "ticker_for", lambda _question: "FPT")
    monkeypatch.setattr(query_api, "_load_live_rows", load)

    first = await query_api._live_rows("Giá FPT?", "telegram:1", object())
    second = await query_api._live_rows("Lịch sử FPT", "telegram:1", object())
    refreshed = await query_api._live_rows("Giá FPT?", "telegram:1", object(), force_refresh=True)

    assert first == second == refreshed
    # Recent prices and long history have separate source windows/cache keys.
    assert load.await_count == 3
    assert load.await_args_list[0].args[0] == "Giá FPT?"
    assert load.await_args_list[1].args[0] == "Lịch sử FPT"
    assert load.await_args_list[2].args[0] == "Giá FPT?"


@pytest.mark.asyncio
async def test_live_comparison_reads_each_explicit_ticker(monkeypatch) -> None:
    from app.api.v1 import query as query_api

    rows_by_ticker = {
        "FPT": [
            {
                "trading_date": "2026/09/21",
                "close": 120000,
                "high": 121000,
                "low": 119000,
                "volume": 100000,
            }
        ],
        "VCB": [
            {
                "trading_date": "2026/09/21",
                "close": 60000,
                "high": 61000,
                "low": 59000,
                "volume": 200000,
            }
        ],
    }

    async def load(question: str, _user_id: str, _vault: object, **_kwargs):
        ticker = "FPT" if "FPT" in question else "VCB"
        return ticker, rows_by_ticker[ticker]

    monkeypatch.setattr(query_api, "_live_rows", load)
    request = query_api.QueryRequest(question="So sánh giá FPT và VCB")

    result = await query_api._compare_live_tickers(request, "telegram:1", object())

    assert result is not None
    assert {claim["ticker"] for claim in result["claims"]} == {"FPT", "VCB"}
    assert "120000" in result["answer"]
    assert "60000" in result["answer"]
