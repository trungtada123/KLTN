"""Transport recovery must retain a shared throttle and never expose secrets."""

from datetime import UTC, date, datetime

import httpx
import pytest
from app.contexts.market.infrastructure.full_market_client import (
    FullMarketClient,
    FullMarketSourceError,
    retry_delay,
)
from app.core.config import Settings


async def test_401_refreshes_shared_token_and_retries_with_new_authorization():
    issued = []
    requests = []

    async def token():
        issued.append("token-" + str(len(issued)))
        return issued[-1]

    def serve(request):
        requests.append(request.headers["Authorization"])
        return httpx.Response(401 if len(requests) == 1 else 200, json={"data": []})

    client = FullMarketClient(
        Settings(market_request_rate=10), token_provider=token, transport=httpx.MockTransport(serve)
    )
    try:
        assert await client.securities_by_board("HOSE") == {"data": []}
        assert requests == ["Bearer token-0", "Bearer token-1"]
        assert len(issued) == 2
    finally:
        await client.close()


async def test_rate_limit_sets_shared_cooldown_before_retry():
    responses = iter(
        [httpx.Response(429, headers={"Retry-After": "5"}), httpx.Response(200, json={"data": []})]
    )

    async def token():
        return "private-token"

    client = FullMarketClient(
        Settings(), token_provider=token, transport=httpx.MockTransport(lambda r: next(responses))
    )
    observed = []

    async def wait():
        observed.append(client.gate.pause_until)

    client.gate.wait = wait
    try:
        await client.securities_by_board("HOSE")
        assert client.stats["rate_limits"] == 1
        assert observed[0] == 0 and observed[1] > 0
    finally:
        await client.close()


@pytest.mark.parametrize(
    "headers,expected",
    [
        ({"Retry-After": "4"}, 4),
        ({"Retry-After": "Sat, 14 Nov 2026 12:00:09 GMT"}, 9),
        ({"X-RATELIMIT-RESET": "1794657610000"}, 10),
        ({"Retry-After": "invalid"}, 10),
    ],
)
def test_cooldown_understands_seconds_http_date_and_millisecond_epoch(headers, expected):
    assert retry_delay(headers, datetime(2026, 11, 14, 12, tzinfo=UTC)) == expected


@pytest.mark.parametrize("code", [400, 401, 403, 429, 500, "500", "FAILED"])
async def test_http_success_with_provider_failure_is_never_empty_history(code):
    async def token():
        return "synthetic-test-token"

    client = FullMarketClient(
        Settings(), token_provider=token,
        transport=httpx.MockTransport(lambda r: httpx.Response(
            200, json={"code": code, "data": [], "message": "provider failure"})),
    )
    try:
        with pytest.raises(FullMarketSourceError, match="provider_error"):
            await client.securities_by_board("HOSE")
    finally:
        await client.close()


@pytest.mark.parametrize("code", [0, 200, 204, "0", "200", "204"])
async def test_provider_success_envelope_remains_usable(code):
    async def token():
        return "synthetic-test-token"

    payload = {"code": code, "data": []}
    client = FullMarketClient(
        Settings(), token_provider=token,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)),
    )
    try:
        assert await client.securities_by_board("HOSE") == payload
    finally:
        await client.close()


async def test_bare_provider_master_list_is_supported():
    async def token():
        return "synthetic-test-token"

    payload = [{"symbol": "HPG", "stockType": "Stock", "board": "HOSE"}]
    client = FullMarketClient(
        Settings(), token_provider=token,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)),
    )
    try:
        assert await client.securities_by_board("HOSE") == payload
    finally:
        await client.close()


@pytest.mark.parametrize(
    "failure, expected_error",
    [
        (None, None),
        ("no_content", "daily_master_unavailable"),
        ("count_changed", "incomplete_daily_master"),
        ("wrong_day", "invalid_daily_master_row"),
        ("repeated_symbol", "invalid_daily_master_row"),
        ("missing_rows", "incomplete_daily_master"),
    ],
)
async def test_daily_master_only_returns_complete_same_day_results(failure, expected_error):
    requests = []

    async def token():
        return "synthetic-test-token"

    def serve(request):
        params = request.url.params
        assert request.url.path.endswith("/api/v3/data/masterdata")
        assert params["from"] == params["to"] == "2026/11/20"
        assert params["pageSize"] == "1000"
        index = int(params["pageIndex"])
        requests.append(index)
        if failure == "no_content":
            return httpx.Response(200, json={"code": 204})
        return httpx.Response(
            200,
            json={
                "code": 200,
                "pageIndex": index,
                "pagesCount": 2,
                "itemsCount": 3 if failure == "missing_rows" or (
                    failure == "count_changed" and index == 2
                ) else 2,
                "data": [
                    {
                        "board": "HOSE",
                        "symbol": "AAA" if index == 1 or failure == "repeated_symbol" else "BBB",
                        "tradingDate": "2026/11/19" if index == 2 and failure == "wrong_day"
                        else "2026/11/20",
                    }
                ],
            },
        )

    client = FullMarketClient(
        Settings(market_request_rate=10), token_provider=token, transport=httpx.MockTransport(serve)
    )
    try:
        if expected_error:
            with pytest.raises(FullMarketSourceError, match=expected_error):
                await client.daily_master(date(2026, 11, 20))
        else:
            assert await client.daily_master(date(2026, 11, 20)) == {
                ("HOSE", "AAA"), ("HOSE", "BBB")
            }
            assert requests == [1, 2]
    finally:
        await client.close()
