import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from app.contexts.query.infrastructure import gemini_text_to_sql as gateway
from app.core.config import Settings
from app.core.gemini_pool import PoolUnavailable
from app.core.gemini_pool_budget import GeminiPoolBudgetMiddleware, remaining_budget
from app.core.gemini_pool_config import configured_pool, pool_config, worker_pool_environment
from app.core.gemini_pool_http import PoolProviderUnavailable, PoolRateLimited, generate_with_pool


def settings_for(tmp_path, **overrides):
    values = dict(
        llm_enabled=True,
        gemini_api_key="",
        gemini_pool_enabled=True,
        gemini_pool_key_1="fake-key-a",
        gemini_pool_project_1="project-a",
        gemini_pool_key_2="fake-key-b",
        gemini_pool_project_2="project-b",
        gemini_pool_include_legacy=False,
        gemini_pool_state_path=tmp_path / "shared.sqlite3",
    )
    return Settings(_env_file=None, **(values | overrides))


def response(status, payload):
    return httpx.Response(
        status,
        json=payload,
        request=httpx.Request("POST", "https://generativelanguage.googleapis.com/test"),
    )


GOOD = {
    "candidates": [{"content": {"parts": [{"text": "sourced answer"}]}}],
    "usageMetadata": {"promptTokenCount": 10},
}


@pytest.mark.asyncio
async def test_main_429_failover_preserves_payload_and_counts_both_requests(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    client = gateway.GeminiTextToSql()
    assert client.enabled()
    post = AsyncMock(
        side_effect=[
            response(
                429,
                {"error": {"details": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel"}]}},
            ),
            response(200, GOOD),
        ]
    )
    with patch("httpx.AsyncClient.post", post):
        assert (
            await client._generate("Original question", max_output_tokens=100) == "sourced answer"
        )
    assert post.await_count == 2
    first, second = post.await_args_list
    assert first.kwargs["headers"]["x-goog-api-key"] == "fake-key-a"
    assert second.kwargs["headers"]["x-goog-api-key"] == "fake-key-b"
    assert first.kwargs["json"] == second.kwargs["json"]
    assert first.kwargs["json"]["contents"][0]["parts"][0]["text"] == "Original question"
    pool = configured_pool(settings)
    assert sum(r["group_attempts_last_24h"] for r in pool.snapshot()["credentials"]) == 2
    # A fresh worker-side object sees the exact same persistent project pause.
    from app.core.gemini_pool import CredentialPool, parse_credentials

    env = worker_pool_environment(settings)
    assert env["FINAGENT_GEMINI_POOL_SERVICE_MODE"] == "true"
    shared = CredentialPool(
        parse_credentials(env["FINAGENT_GEMINI_POOL_CONFIG"]), env["FINAGENT_GEMINI_POOL_STATE"]
    )
    lease = shared.acquire(model=settings.gemini_model, workload="financial")
    assert lease.alias == "slot-2"
    shared.finish(lease, status_code=200)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,payload",
    [(400, {"error": {"message": "bad schema"}}), (403, {"error": {"message": "model forbidden"}})],
)
async def test_bad_request_or_permission_is_not_swept_across_keys(
    tmp_path, monkeypatch, status, payload
):
    settings = settings_for(tmp_path)
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    with patch("httpx.AsyncClient.post", AsyncMock(return_value=response(status, payload))) as post:
        with pytest.raises(gateway.GeminiUnavailable):
            await gateway.GeminiTextToSql()._generate("hello")
    assert post.await_count == 1
    assert not any(r["disabled"] for r in configured_pool(settings).snapshot()["credentials"])


@pytest.mark.asyncio
async def test_invalid_key_fails_over_without_exposing_provider_message(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    post = AsyncMock(
        side_effect=[
            response(400, {"error": {"message": "API key not valid fake-key-a"}}),
            response(200, GOOD),
        ]
    )
    with patch("httpx.AsyncClient.post", post):
        assert await gateway.GeminiTextToSql()._generate("hello") == "sourced answer"
    state = configured_pool(settings).snapshot()
    assert state["credentials"][0]["disabled"]
    assert "fake-key" not in json.dumps(state)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,payload,disabled",
    [
        (401, {}, True),
        (403, {"error": {"details": [{
            "@type": "type.googleapis.com/google.rpc.ErrorInfo",
            "domain": "googleapis.com",
            "reason": "API_KEY_SERVICE_BLOCKED",
        }]}}, False),
    ],
)
async def test_credential_failures_reach_a_later_eligible_project(
    tmp_path, monkeypatch, status, payload, disabled,
):
    settings = settings_for(
        tmp_path,
        gemini_pool_key_3="fake-key-c",
        gemini_pool_project_3="project-b",
        gemini_pool_key_4="fake-key-d",
        gemini_pool_project_4="project-d",
    )
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    post = AsyncMock(
        side_effect=[response(status, payload), response(429, {}), response(200, GOOD)],
    )
    with patch("httpx.AsyncClient.post", post):
        assert await gateway.GeminiTextToSql()._generate("hello") == "sourced answer"
    assert [call.kwargs["headers"]["x-goog-api-key"] for call in post.await_args_list] == [
        "fake-key-a", "fake-key-b", "fake-key-d",
    ]
    assert all(call.kwargs["json"] == post.await_args_list[0].kwargs["json"]
               for call in post.await_args_list)
    pool = configured_pool(settings)
    assert pool.snapshot()["credentials"][0]["disabled"] is disabled
    alternate = pool.acquire(model=settings.gemini_model, workload="financial")
    assert alternate.alias == "slot-4"
    pool.finish(alternate, status_code=200)


@pytest.mark.asyncio
async def test_503_is_bounded_and_does_not_disable_credentials(tmp_path, monkeypatch):
    settings = settings_for(
        tmp_path, gemini_pool_key_3="fake-key-c", gemini_pool_project_3="project-c",
    )
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    with patch(
        "httpx.AsyncClient.post",
        AsyncMock(
            return_value=response(503, {"error": {"message": "secret provider detail fake-key-a"}})
        ),
    ) as post:
        with pytest.raises(gateway.GeminiUnavailable) as error:
            await gateway.GeminiTextToSql()._generate("hello")
    assert post.await_count == 2
    assert [call.kwargs["headers"]["x-goog-api-key"] for call in post.await_args_list] == [
        "fake-key-a", "fake-key-b",
    ]
    assert "fake-key" not in str(error.value)
    assert "secret provider detail" not in str(error.value)
    assert not any(r["disabled"] for r in configured_pool(settings).snapshot()["credentials"])


@pytest.mark.asyncio
async def test_quota_failover_still_runs_after_provider_backoff(tmp_path, monkeypatch):
    settings = settings_for(
        tmp_path, gemini_pool_key_3="fake-key-c", gemini_pool_project_3="project-c",
    )
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    post = AsyncMock(
        side_effect=[response(503, {}), response(429, {}), response(200, GOOD)],
    )
    with patch("httpx.AsyncClient.post", post):
        assert await gateway.GeminiTextToSql()._generate("hello") == "sourced answer"
    assert [call.kwargs["headers"]["x-goog-api-key"] for call in post.await_args_list] == [
        "fake-key-a", "fake-key-b", "fake-key-c",
    ]


@pytest.mark.asyncio
async def test_cancellation_releases_inflight_lease(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    with patch("httpx.AsyncClient.post", AsyncMock(side_effect=asyncio.CancelledError)):
        with pytest.raises(asyncio.CancelledError):
            await gateway.GeminiTextToSql()._generate("hello")
    pool = configured_pool(settings)
    lease = pool.acquire(model=settings.gemini_model, workload="financial")
    pool.finish(lease, status_code=200)


@pytest.mark.asyncio
async def test_single_busy_credential_waits_then_sends_one_request(tmp_path, monkeypatch):
    settings = settings_for(tmp_path, gemini_pool_key_2="")
    pool = configured_pool(settings)
    active = pool.acquire(model=settings.gemini_model, workload="main")
    waiting = asyncio.Event()
    acquire = pool.acquire

    def observe_acquire(**arguments):
        try:
            return acquire(**arguments)
        except PoolUnavailable:
            waiting.set()
            raise

    monkeypatch.setattr(pool, "acquire", observe_acquire)
    with patch("httpx.AsyncClient.post", AsyncMock(return_value=response(200, GOOD))) as post:
        pending = asyncio.create_task(generate_with_pool(
            pool, model=settings.gemini_model, body={}, timeout_seconds=3,
        ))
        try:
            await asyncio.wait_for(waiting.wait(), timeout=1)
            post.assert_not_awaited()
            assert not pending.done()
            pool.finish(active, status_code=200)
            assert await pending == GOOD
            post.assert_awaited_once()
        finally:
            pool.finish(active, status_code=200)
            if not pending.done():
                pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_busy_credential_expires_at_call_deadline_without_sending(tmp_path):
    settings = settings_for(tmp_path, gemini_pool_key_2="")
    pool = configured_pool(settings)
    active = pool.acquire(model=settings.gemini_model, workload="main")
    try:
        with patch("httpx.AsyncClient.post", AsyncMock()) as post:
            with pytest.raises(PoolProviderUnavailable) as busy:
                await generate_with_pool(pool, model=settings.gemini_model, body={}, timeout_seconds=0.25)
            post.assert_not_awaited()
        assert busy.value.reason == "credential_busy"
        assert busy.value.status_codes == ()
    finally:
        pool.finish(active, status_code=200)


@pytest.mark.asyncio
async def test_provider_429_preserves_status_and_reason(tmp_path):
    settings = settings_for(tmp_path, gemini_pool_key_2="")
    pool = configured_pool(settings)
    with patch("httpx.AsyncClient.post", AsyncMock(return_value=response(429, {}))) as post:
        with pytest.raises(PoolRateLimited) as limited:
            await generate_with_pool(pool, model=settings.gemini_model, body={}, timeout_seconds=2)
        post.assert_awaited_once()
    assert limited.value.reason == "rate_limit"
    assert limited.value.status_codes == (429,)


@pytest.mark.asyncio
async def test_local_rpm_limit_has_no_provider_status(tmp_path):
    settings = settings_for(tmp_path, gemini_pool_key_2="", gemini_pool_requests_per_minute=1)
    pool = configured_pool(settings)
    first = pool.acquire(model=settings.gemini_model, workload="main")
    pool.finish(first, status_code=200)
    with patch("httpx.AsyncClient.post", AsyncMock()) as post:
        with pytest.raises(PoolRateLimited) as limited:
            await generate_with_pool(pool, model=settings.gemini_model, body={}, timeout_seconds=2)
        post.assert_not_awaited()
    assert limited.value.reason == "local_admission_limit"
    assert limited.value.status_codes == ()


@pytest.mark.asyncio
async def test_http_turn_budget_covers_sequential_calls_and_resets(tmp_path, monkeypatch):
    from app.core import gemini_pool_budget as budget

    settings = settings_for(tmp_path, gemini_pool_turn_timeout_seconds=2)
    monkeypatch.setattr(budget, "get_settings", lambda: settings)
    seen = []

    async def app(scope, receive, send):
        seen.append(remaining_budget(10))
        await asyncio.sleep(0.02)
        seen.append(remaining_budget(10))

    await GeminiPoolBudgetMiddleware(app)({"type": "http"}, None, None)
    assert 0 < seen[1] < seen[0] <= 2
    assert remaining_budget(10) == 10


def test_empty_slots_preserve_current_behavior_and_do_not_create_state(tmp_path):
    settings = settings_for(tmp_path, gemini_pool_key_1="", gemini_pool_key_2="")
    assert configured_pool(settings) is None
    assert worker_pool_environment(settings) == {}
    assert not settings.gemini_pool_state_path.exists()


def test_duplicate_key_project_mismatch_is_sanitized(tmp_path):
    settings = settings_for(tmp_path, gemini_pool_key_2="fake-key-a")
    with pytest.raises(ValueError) as error:
        pool_config(settings)
    assert "fake-key" not in str(error.value)


def test_explicit_slot_metadata_wins_when_same_key_is_legacy(tmp_path):
    settings = settings_for(
        tmp_path,
        gemini_api_key="fake-key-a",
        financial_reports_gemini_api_key="fake-key-a",
        gemini_pool_include_legacy=True,
    )
    config = json.loads(pool_config(settings))
    assert len(config) == 2
    assert config[0]["project"] == "project-a"
    assert set(config[0]["workloads"]) == {"main", "financial"}


@pytest.mark.asyncio
async def test_corrupt_state_is_sanitized_without_provider_call(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    settings.gemini_pool_state_path.write_bytes(b"corrupt private state")
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    with patch("httpx.AsyncClient.post", AsyncMock()) as post:
        with pytest.raises(gateway.GeminiUnavailable, match="configuration unavailable"):
            await gateway.GeminiTextToSql()._generate("hello")
    assert post.await_count == 0


@pytest.mark.asyncio
async def test_expired_turn_does_not_start_another_provider_attempt(tmp_path, monkeypatch):
    from app.core import gemini_pool_budget as budget
    settings = settings_for(tmp_path)
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    token = budget._deadline.set(0)
    try:
        with patch("httpx.AsyncClient.post", AsyncMock()) as post:
            with pytest.raises(gateway.GeminiUnavailable):
                await gateway.GeminiTextToSql()._generate("hello")
        assert post.await_count == 0
    finally:
        budget._deadline.reset(token)


@pytest.mark.asyncio
async def test_provider_read_timeout_respects_configured_request_budget(tmp_path, monkeypatch):
    settings = settings_for(tmp_path, gemini_pool_request_timeout_seconds=24)
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    original_init = httpx.AsyncClient.__init__
    timeouts = []

    def observe_init(self, *args, **kwargs):
        timeouts.append(kwargs["timeout"])
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", observe_init)
    with patch("httpx.AsyncClient.post", AsyncMock(return_value=response(200, GOOD))):
        assert await gateway.GeminiTextToSql()._generate("Compute a multi-column SQL query") == "sourced answer"
    assert 12 < timeouts[0].read <= 24
    assert timeouts[0].connect <= 5


@pytest.mark.asyncio
async def test_provider_failure_exposes_status_only_not_raw_error_body(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    monkeypatch.setattr(gateway, "get_settings", lambda: settings)
    with patch("httpx.AsyncClient.post", AsyncMock(return_value=response(400,
               {"error": {"message": "private-provider-body PRIVATE_SENTINEL"}}))):
        with pytest.raises(gateway.GeminiUnavailable) as failure:
            await gateway.GeminiTextToSql()._generate("question")
    assert failure.value.provider_status_codes == (400,)
    assert failure.value.provider_transport_errors == ()
    assert "PRIVATE_SENTINEL" not in str(failure.value)
