import asyncio
import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import websockets
from app.contexts.market.infrastructure.ssi_signalr import (
    SSI_MARKET_DATA_HUB,
    SsiSignalRClient,
    SsiSignalRUnavailable,
    parse_ssi_broadcast,
)


def test_parse_ssi_broadcast_preserves_provider_time_fields() -> None:
    content = {
        "RType": "X-QUOTE",
        "Symbol": "SSI",
        "TradingDate": "03/10/2026",
        "Time": "10:30:00",
        "BidPrice1": 30_000,
    }

    event = parse_ssi_broadcast(
        {"DataType": "X", "Content": json.dumps(content)},
        received_at=datetime(2026, 10, 3, 3, 30, tzinfo=UTC),
    )

    assert event.data_type == "X-QUOTE"
    assert event.content == content
    assert event.content["TradingDate"] == "03/10/2026"
    assert event.content["Time"] == "10:30:00"
    assert event.received_at == datetime(2026, 10, 3, 3, 30, tzinfo=UTC)


@pytest.mark.asyncio
async def test_signalr_negotiates_subscribes_and_refreshes_token_on_reconnect(monkeypatch) -> None:
    received: list[object] = []
    received_event = asyncio.Event()
    requests: list[dict[str, object]] = []
    websocket_calls: list[dict[str, object]] = []
    socket_sends: list[str] = []
    token_number = 0

    class Response:
        status_code = 200

        def __init__(self, number: int) -> None:
            self.number = number

        def json(self) -> dict[str, str]:
            return {
                "ConnectionToken": f"connection-token-{self.number}",
                "ProtocolVersion": "1.5",
            }

    class HttpClient:
        def __init__(self, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def post(self, url: str, *, headers: dict[str, str], params: dict[str, str]):
            requests.append({"url": url, "headers": headers, "params": params})
            return Response(len(requests))

    class Socket:
        def __init__(self, frames: list[str], *, hold_open: bool) -> None:
            self.frames = iter(frames)
            self.hold_open = hold_open

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def send(self, value: str) -> None:
            socket_sends.append(value)

        def __aiter__(self):
            return self

        async def __anext__(self) -> str:
            try:
                return next(self.frames)
            except StopIteration:
                if self.hold_open:
                    await asyncio.Event().wait()
                raise StopAsyncIteration from None

    async def token_provider() -> str:
        nonlocal token_number
        token_number += 1
        return f"token-{token_number}"

    broadcast = {
        "C": "cursor",
        "M": [
            {
                "H": SSI_MARKET_DATA_HUB.lower(),
                "M": "Broadcast",
                "A": [
                    json.dumps(
                        {
                            "DataType": "X-Quote",
                            "Content": json.dumps(
                                {
                                    "RType": "X-QUOTE",
                                    "Symbol": "SSI",
                                    "TradingDate": "03/10/2026",
                                    "Time": "10:30:00",
                                    "BidPrice1": 30_000,
                                }
                            ),
                        }
                    )
                ],
            }
        ],
    }

    def connector(url: str, **kwargs) -> Socket:
        websocket_calls.append({"url": url, **kwargs})
        if len(websocket_calls) == 1:
            return Socket([], hold_open=False)
        return Socket([json.dumps(broadcast)], hold_open=True)

    async def callback(event) -> None:
        received.append(event)
        received_event.set()

    monkeypatch.setattr(httpx, "AsyncClient", HttpClient)
    monkeypatch.setattr(websockets, "connect", connector)
    client = SsiSignalRClient(
        token_provider,
        max_retries=1,
        base_backoff_seconds=0,
        max_backoff_seconds=0,
    )
    task = asyncio.create_task(client.run("X-Quote:SSI-FPT", callback))

    await asyncio.wait_for(received_event.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert [request["headers"]["Authorization"] for request in requests] == [
        "Bearer token-1",
        "Bearer token-2",
    ]
    assert requests[0]["url"] == "https://fc-datahub.ssi.com.vn/v2.0/signalr/negotiate"
    assert requests[0]["params"] == {
        "connectionData": '[{"name":"FcMarketDataV2Hub"}]',
        "clientProtocol": "1.5",
    }
    assert len(websocket_calls) == 2
    assert websocket_calls[1]["additional_headers"]["Authorization"] == "Bearer token-2"
    socket_parts = urlsplit(websocket_calls[1]["url"])
    assert socket_parts.scheme == "wss"
    assert socket_parts.path == "/v2.0/signalr/connect"
    assert parse_qs(socket_parts.query)["transport"] == ["webSockets"]
    assert parse_qs(socket_parts.query)["connectionToken"] == ["connection-token-2"]
    assert json.loads(socket_sends[1]) == {
        "H": SSI_MARKET_DATA_HUB.lower(),
        "M": "SwitchChannels",
        "A": ["X-Quote:SSI-FPT"],
        "I": "0",
    }
    event = received[0]
    assert event.data_type == "X-QUOTE"
    assert event.content["TradingDate"] == "03/10/2026"
    assert event.content["Time"] == "10:30:00"
    assert event.received_at.tzinfo == UTC


@pytest.mark.asyncio
async def test_signalr_retry_limit_is_bounded_and_does_not_expose_tokens(monkeypatch) -> None:
    calls = 0

    class HttpClient:
        def __init__(self, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def post(self, *_args, **_kwargs):
            nonlocal calls
            calls += 1
            raise httpx.ConnectError("failed request contains token-secret")

    async def token_provider() -> str:
        return "token-secret"

    monkeypatch.setattr(httpx, "AsyncClient", HttpClient)
    monkeypatch.setattr("app.contexts.market.infrastructure.ssi_signalr.asyncio.sleep", _no_sleep)
    client = SsiSignalRClient(
        token_provider,
        max_retries=2,
        base_backoff_seconds=0,
        max_backoff_seconds=0,
    )

    with pytest.raises(SsiSignalRUnavailable) as caught:
        await client.run("X-Quote:SSI", lambda _event: None)

    assert calls == 3
    assert "token-secret" not in str(caught.value)


async def _no_sleep(_seconds: float) -> None:
    return None
