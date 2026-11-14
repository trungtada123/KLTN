"""Persisted news source preferences must not force News into price requests."""

import json
from unittest.mock import AsyncMock

import pytest
from app.api.v1 import query
from app.core.config import Settings
from test_news_api import news_client as news_client


def envelope(trace, claims=None):
    return {
        "trace_id": trace,
        "status": "success",
        "answer": "Nguồn đã chọn.",
        "claims": claims or [],
        "warnings": [],
        "dataset_snapshot_id": "test-source-mode",
    }


def response_body(response, endpoint):
    if endpoint.endswith("stream"):
        frames = []
        for frame in response.text.split("\n\n"):
            values = [line[6:] for line in frame.splitlines() if line.startswith("data: ")]
            if values:
                frames.append(json.loads("\n".join(values)))
        return next(
            value for value in reversed(frames) if isinstance(value, dict) and "answer" in value
        )
    return response.json()


@pytest.mark.parametrize("endpoint", ["/api/v1/query", "/api/v1/query/stream"])
@pytest.mark.parametrize("mode", ["live", "snapshot"])
@pytest.mark.parametrize("question", ["giá fpt mới nhất", "Cập nhật lại giá SHS", "Giá mới nhất?"])
def test_price_only_ignores_news_mode_for_agent_choice(
    news_client, monkeypatch, endpoint, mode, question
):
    client, _, _ = news_client
    settings = Settings(news_enabled=True, query_trace_mode="fixture", llm_enabled=False)
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    market = AsyncMock(return_value=query.QueryResponse.model_validate(envelope("tr_price_mode")))
    news = AsyncMock(side_effect=AssertionError("Price-only request must not call News"))
    compose = AsyncMock(side_effect=lambda request, result, *args, **kwargs: result)
    monkeypatch.setattr(query, "_query_market", market)
    monkeypatch.setattr(query, "answer_news_request", news)
    monkeypatch.setattr(query, "_compose_final_answer", compose)
    response = client.post(endpoint, json={"question": question, "options": {"news_mode": mode}})
    assert response.status_code == 200
    assert response_body(response, endpoint)["trace_id"] == "tr_price_mode"
    market.assert_awaited_once()
    news.assert_not_awaited()
    assert market.await_args.args[0].options.news_mode == mode


@pytest.mark.parametrize("question", ["FPT", "Tin tức FPT mới nhất"])
def test_news_mode_still_selects_news_for_a_bare_company_or_news_question(
    news_client, monkeypatch, question
):
    client, _, _ = news_client
    monkeypatch.setattr(
        query, "get_settings", lambda: Settings(news_enabled=True, query_trace_mode="fixture")
    )
    news = AsyncMock(return_value=envelope("tr_news_mode"))
    market = AsyncMock(side_effect=AssertionError("News-only query must not fetch market"))
    monkeypatch.setattr(query, "answer_news_request", news)
    monkeypatch.setattr(query, "_query_market", market)
    monkeypatch.setattr(
        query,
        "_compose_final_answer",
        AsyncMock(side_effect=lambda request, result, *args, **kwargs: result),
    )
    response = client.post(
        "/api/v1/query", json={"question": question, "options": {"news_mode": "snapshot"}}
    )
    assert response.status_code == 200
    assert response.json()["trace_id"] == "tr_news_mode"
    news.assert_awaited_once()
    market.assert_not_awaited()


def test_explicit_news_and_price_still_selects_both(news_client, monkeypatch):
    client, _, _ = news_client
    monkeypatch.setattr(
        query,
        "get_settings",
        lambda: Settings(news_enabled=True, query_trace_mode="fixture", news_mode="live"),
    )
    news = AsyncMock(return_value=envelope("tr_both_mode"))
    market = AsyncMock(return_value=query.QueryResponse.model_validate(envelope("tr_market_mode")))
    monkeypatch.setattr(query, "answer_news_request", news)
    monkeypatch.setattr(query, "_query_market", market)
    monkeypatch.setattr(
        query,
        "_compose_final_answer",
        AsyncMock(side_effect=lambda request, result, *args, **kwargs: result),
    )
    response = client.post(
        "/api/v1/query",
        json={"question": "Tin tức và giá FPT mới nhất", "options": {"news_mode": "live"}},
    )
    assert response.status_code == 200
    news.assert_awaited_once()
    market.assert_awaited_once()
