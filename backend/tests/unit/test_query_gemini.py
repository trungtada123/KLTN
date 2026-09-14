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
