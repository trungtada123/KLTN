import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from app.contexts.query.infrastructure import gemini_text_to_sql as gateway
from app.core.config import Settings
from app.core.gemini_pool_config import configured_pool

PRIMARY = "gemini-market-primary"
ALTERNATE = "gemini-market-alternate"
GOOD = {"candidates": [{"content": {"parts": [{"text": "model output"}]}}]}
SCHEMA = {"type": "OBJECT"}


def configure(monkeypatch, tmp_path, *, pool=True, alternate=ALTERNATE):
    settings = Settings(
        _env_file=None,
        gemini_model=PRIMARY,
        gemini_market_fallback_model=alternate,
        gemini_api_key="fake-legacy-key",
        gemini_pool_enabled=pool,
        gemini_pool_key_1="fake-key-a",
        gemini_pool_project_1="project-a",
        gemini_pool_key_2="fake-key-b",
        gemini_pool_project_2="project-b",
        gemini_pool_key_3="",
        gemini_pool_key_4="",
        gemini_pool_key_5="",
        gemini_pool_include_legacy=False,
        gemini_pool_state_path=tmp_path / "shared.sqlite3",
    )
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    return settings


def response(status, payload=None):
    request = httpx.Request("POST", "https://generativelanguage.googleapis.com/test")
    return httpx.Response(status, json=payload or {"error": "private body"}, request=request)


def models(post):
    return [call.args[0].split("/")[-1].removesuffix(":generateContent")
            for call in post.await_args_list]


@pytest.mark.parametrize("pool", [True, False])
async def test_market_failover_preserves_prompt_schema_and_pool(monkeypatch, tmp_path, pool):
    settings = configure(monkeypatch, tmp_path, pool=pool)
    post = AsyncMock(side_effect=[response(503), response(503), response(200, GOOD)])
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    audit = []

    answer = await gateway.GeminiTextToSql().generate_for_market(
        "Question with original SQL draft", response_schema=SCHEMA,
        max_output_tokens=60, audit=audit,
    )

    assert answer == "model output"
    assert models(post) == [PRIMARY, PRIMARY, ALTERNATE]
    bodies = [call.kwargs["json"] for call in post.await_args_list]
    assert bodies[0] == bodies[1] == bodies[2]
    assert bodies[0]["generationConfig"]["responseSchema"] == SCHEMA
    assert bodies[0]["contents"][0]["parts"][0]["text"] == "Question with original SQL draft"
    assert audit == [
        {"model": PRIMARY, "status": "unavailable", "reason": "provider_unavailable",
         "provider_status_codes": [503, 503], "provider_transport_errors": []},
        {"model": ALTERNATE, "status": "ok"},
    ]
    if pool:
        assert sum(row["group_attempts_last_24h"]
                   for row in configured_pool(settings).snapshot()["credentials"]) == 3


@pytest.mark.parametrize("status, payload, expected", [
    (400, None, gateway.GeminiUnavailable),
    (403, None, gateway.GeminiUnavailable),
    (429, None, gateway.GeminiRateLimitError),
    (200, {"promptFeedback": {"blockReason": "SAFETY"}}, gateway.GeminiUnavailable),
    (200, {"candidates": []}, gateway.GeminiUnavailable),
])
async def test_market_failover_skips_permanent_failures(
    monkeypatch, tmp_path, status, payload, expected,
):
    configure(monkeypatch, tmp_path)
    post = AsyncMock(return_value=response(status, payload))
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    audit = []

    with pytest.raises(expected):
        await gateway.GeminiTextToSql().generate_for_market("question", audit=audit)

    assert set(models(post)) == {PRIMARY}
    assert [attempt["model"] for attempt in audit] == [PRIMARY]
    assert audit[0]["status"] in {"unavailable", "rate_limited"}
    assert "private body" not in str(audit)


async def test_exhausted_models_keep_both_attempts_and_propagate(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path)
    post = AsyncMock(return_value=response(503))
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    audit = []

    with pytest.raises(gateway.GeminiUnavailable) as failed:
        await gateway.GeminiTextToSql().generate_for_market("question", audit=audit)

    assert failed.value.provider_status_codes == (503, 503)
    assert models(post) == [PRIMARY, PRIMARY, ALTERNATE, ALTERNATE]
    assert [attempt["provider_status_codes"] for attempt in audit] == [[503, 503], [503, 503]]


async def test_primary_timeout_leaves_time_for_alternate(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path, pool=False)

    async def provider(url, **_kwargs):
        if PRIMARY in url:
            await asyncio.Future()
        return response(200, GOOD)

    post = AsyncMock(side_effect=provider)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    audit = []

    assert await gateway.GeminiTextToSql().generate_for_market(
        "question", timeout_seconds=0.4, audit=audit,
    ) == "model output"
    assert models(post) == [PRIMARY, ALTERNATE]
    assert audit == [{"model": PRIMARY, "status": "timeout"}, {"model": ALTERNATE, "status": "ok"}]


async def test_market_transient_transport_error_switches_models(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path)
    post = AsyncMock(side_effect=[
        httpx.ConnectError("private details"), httpx.ConnectError("private details"),
        response(200, GOOD),
    ])
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    audit = []

    assert await gateway.GeminiTextToSql().generate_for_market(
        "question", audit=audit,
    ) == "model output"
    assert models(post) == [PRIMARY, PRIMARY, ALTERNATE]
    assert audit[0]["provider_transport_errors"] == ["ConnectError", "ConnectError"]
    assert "private details" not in str(audit)


async def test_market_expired_budget_never_starts_a_provider_request(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path)
    post = AsyncMock()
    monkeypatch.setattr(httpx.AsyncClient, "post", post)

    with pytest.raises(TimeoutError):
        await gateway.GeminiTextToSql().generate_for_market("question", timeout_seconds=0)

    post.assert_not_awaited()


@pytest.mark.parametrize("alternate", ["", PRIMARY])
async def test_market_failover_opt_in_preserves_ordinary_gateway(monkeypatch, tmp_path, alternate):
    configure(monkeypatch, tmp_path, alternate=alternate)
    client = gateway.GeminiTextToSql()
    generate = AsyncMock(return_value="model output")
    monkeypatch.setattr(client, "_generate", generate)
    audit = []

    assert await client.generate_for_market(
        "question", response_schema=SCHEMA, audit=audit,
    ) == "model output"
    generate.assert_awaited_once_with("question", response_schema=SCHEMA, max_output_tokens=None)
    assert audit == [{"model": PRIMARY, "status": "ok"}]


async def test_market_cancel_propagates_without_switching_models(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path)
    post = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    audit = []

    with pytest.raises(asyncio.CancelledError):
        await gateway.GeminiTextToSql().generate_for_market("question", audit=audit)

    assert models(post) == [PRIMARY]
    assert audit == [{"model": PRIMARY, "status": "cancelled"}]
