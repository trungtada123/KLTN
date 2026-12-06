"""The public query boundary must return and persist the shared final answer."""

from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from app.api.v1 import query
from app.core.config import Settings
from test_news_api import news_client as news_client


@pytest.mark.parametrize(
    "time_control",
    [
        {"context": {"as_of": "2026-04-01T00:00:00Z"}},
        {"dataset_snapshot_id": "historical-market-snapshot"},
    ],
)
def test_live_market_with_historical_control_abstains_without_provider_call(
    news_client, monkeypatch, time_control
):
    client, _, _ = news_client
    settings = Settings(
        news_enabled=False,
        query_trace_mode="fixture",
        ssi_live_enabled=True,
        market_data_mode="live",
        llm_enabled=False,
    )
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    live = AsyncMock(side_effect=AssertionError("Cannot use current SSI as historical evidence"))
    monkeypatch.setattr(query, "_live_rows", live)
    response = client.post("/api/v1/query", json={"question": "Giá FPT", **time_control})
    assert response.status_code == 200
    data = response.json()
    assert data["claims"] == []
    assert data["status"] == "insufficient_evidence"
    assert "market_historical_snapshot_unavailable" in data["warnings"]
    live.assert_not_awaited()


def test_market_only_uses_grounded_finalizer_and_persists_same_result(news_client, monkeypatch):
    client, _, _ = news_client
    settings = Settings(news_enabled=False, query_trace_mode="database", llm_enabled=True)
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    raw = {
        "trace_id": "tr_market_final",
        "status": "success",
        "answer": "SSI FPT close = 120000",
        "claims": [
            {
                "id": "cl_price",
                "ticker": "FPT",
                "metric": "close",
                "value": 120000,
                "source": "SSI FCData",
                "available_at": "2026-10-08",
            }
        ],
        "warnings": ["ssi_live"],
        "dataset_snapshot_id": "ssi-live-test",
    }
    original_claims = deepcopy(raw["claims"])
    market = AsyncMock(return_value=query.QueryResponse.model_validate(raw))
    monkeypatch.setattr(query, "_query_market", market)
    calls = []

    async def compose(question, result, gateway, **kwargs):
        calls.append((question, kwargs))
        assert result["claims"] == original_claims
        return {
            **result,
            "answer": "Kết quả cuối từ SSI, đã đối chiếu bằng chứng.",
            "warnings": [*result["warnings"], "news_final_synthesis_llm"],
        }

    monkeypatch.setattr(query, "synthesize_news_result", compose)

    def unexpected_news_source(*_args, **_kwargs):
        raise AssertionError("A Market-only turn does not need to resolve a News source")

    monkeypatch.setattr(query, "resolve_news_mode", unexpected_news_source)
    response = client.post("/api/v1/query", json={"question": "Giá FPT hiện tại"})
    assert response.status_code == 200
    data = response.json()
    assert market.await_args.kwargs["finalize"] is False
    assert calls[0][1]["market_answer"] == raw["answer"]
    assert "news_mode" not in calls[0][1]["interpretation_context"]
    assert data["answer"] == "Kết quả cuối từ SSI, đã đối chiếu bằng chứng."
    assert data["claims"][0]["value"] == 120000
    assert data["claims"][0]["source"] == "SSI FCData"
    assert "news_final_synthesis_llm" in data["warnings"]
    query.service._traces.clear()
    assert client.get("/api/v1/traces/tr_market_final").json() == data


@pytest.mark.parametrize(("configured", "expected"), [
    ("fixture", "snapshot"),
    ("snapshot", "snapshot"),
    ("live", "live"),
])
def test_news_source_setting_accepts_legacy_fixture_without_enabling_web(
    monkeypatch, configured, expected,
):
    monkeypatch.setenv("NEWS_MODE", configured)
    settings = Settings(_env_file=None)
    assert settings.news_mode == expected


def test_news_snapshot_mixed_query_never_fetches_current_ssi(news_client, monkeypatch):
    client, snapshot, _ = news_client
    market = AsyncMock(side_effect=AssertionError("Historical news cannot use current SSI"))
    monkeypatch.setattr(query, "_query_market", market)
    response = client.post(
        "/api/v1/query",
        json={
            "question": "Tin tức FPT hôm nay và giá cổ phiếu FPT",
            "dataset_snapshot_id": snapshot,
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "partial"
    assert "market_snapshot_not_in_news_manifest" in data["warnings"]
    assert all(claim["claim_type"] != "market_metric" for claim in data["claims"])
    market.assert_not_awaited()


def test_pinned_snapshot_passes_its_actual_time_to_final_model(news_client, monkeypatch):
    client, snapshot, _ = news_client
    contexts = []

    async def compose(question, result, gateway, **kwargs):
        contexts.append(kwargs["interpretation_context"])
        return result

    monkeypatch.setattr(query, "synthesize_news_result", compose)
    response = client.post(
        "/api/v1/query",
        json={
            "question": "Tin tức FPT gần đây",
            "dataset_snapshot_id": snapshot,
        },
    )
    assert response.status_code == 200
    context = contexts[0]
    assert context["resolved_news_window"]["as_of"] == "2026-10-02T12:00:00+00:00"
    assert context["resolved_news_window"]["mode"] == "snapshot"
    assert context["dataset_snapshot_id"] == snapshot
    assert "_news_query_context" not in response.json()
