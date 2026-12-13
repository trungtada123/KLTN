"""Admission for a multi-step analytical query must respect both rolling windows."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.contexts.query.infrastructure import gemini_text_to_sql as module


@pytest.fixture
def clock(monkeypatch):
    settings = SimpleNamespace(gemini_requests_per_minute=3, gemini_requests_per_day=10)
    now = [0.0]

    async def sleep(delay):
        now[0] += delay

    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(module, "asyncio", SimpleNamespace(sleep=AsyncMock(side_effect=sleep)))
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(module, "pool_requested", lambda _: False)
    monkeypatch.setattr(module, "remaining_budget", lambda cap: cap)
    return now, settings


@pytest.mark.asyncio
async def test_wait_for_generation_and_review_before_checkout(clock):
    now, _ = clock
    client = module.GeminiTextToSql()
    client._allow("other", calls=1)
    now[0] = 5
    client._allow("a", calls=2)
    now[0] = 15
    await client.reserve_market_calls("a", 2)
    assert now[0] == pytest.approx(65.01)
    assert len(client._states["__global__"].minute) == 2
    assert len(client._states["a"].day) == 4


@pytest.mark.asyncio
async def test_never_wait_or_bypass_daily_limit(clock):
    _, settings = clock
    settings.gemini_requests_per_day = 3
    client = module.GeminiTextToSql()
    client._allow("a", calls=3)
    with pytest.raises(module.GeminiRateLimitError):
        await client.reserve_market_calls("a", 2)
    module.asyncio.sleep.assert_not_called()


@pytest.mark.asyncio
async def test_do_not_wait_past_turn_budget(clock, monkeypatch):
    now, _ = clock
    client = module.GeminiTextToSql()
    client._allow("a", calls=3)
    now[0] = 10
    monkeypatch.setattr(module, "remaining_budget", lambda cap: 4)
    with pytest.raises(module.GeminiRateLimitError):
        await client.reserve_market_calls("a", 1)
    module.asyncio.sleep.assert_not_called()

@pytest.mark.parametrize("question", [
    "RSI 14 phiên của FPT ngày 11/12/2026 là bao nhiêu?",
    "Trong 10 phiên giao dịch gần nhất có mấy phiên đóng cửa cao hơn mở cửa?",
    "Xếp hạng theo biên độ giá trong tháng trước",
])
def test_analytic_requests_receive_market_admission(question):
    from app.contexts.query.application.query_recovery import explicit_market_data_request

    assert explicit_market_data_request(question)
    assert not explicit_market_data_request("Tìm bài báo về " + question)


@pytest.mark.asyncio
async def test_review_leaves_room_for_repair_without_charging_it(clock):
    now, _ = clock
    client = module.GeminiTextToSql()
    client._allow("a", calls=1)
    now[0] = 15
    await client.reserve_market_calls("a", 2)
    assert now[0] == pytest.approx(60.01)
    assert len(client._states["a"].day) == 3
    client._allow("a", calls=1)
    with pytest.raises(module.GeminiRateLimitError):
        client._allow("a", calls=1)
