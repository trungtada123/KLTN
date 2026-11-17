from __future__ import annotations

import asyncio
import json
from datetime import UTC
from typing import Any

import pytest
from app.contexts.market.infrastructure.ssi_v3_stream import (
    DEFAULT_SSI_V3_STREAM_URL,
    SsiV3MarketStream,
    SsiV3StreamAuthenticationError,
    SsiV3StreamSubscriptionError,
    build_trade_subscription,
)


class FakeWebSocket:
    def __init__(self, frames: list[dict[str, Any]]) -> None:
        self.frames: asyncio.Queue[str | None] = asyncio.Queue()
        for frame in frames:
            self.frames.put_nowait(json.dumps(frame))
        self.sent: list[dict[str, Any]] = []

    async def __aenter__(self) -> FakeWebSocket:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def send(self, message: str) -> None:
        parsed = json.loads(message)
        self.sent.append(parsed)
        if parsed.get("method") == "SUBSCRIBE":
            await self.frames.put(
                json.dumps(
                    {
                        "method": "SUBSCRIBE",
                        "channel": "DATA",
                        "status": "ok",
                        "message": "Subscribed to 1 topic(s)",
                    }
                )
            )

    async def recv(self) -> str | None:
        return await self.frames.get()

    async def close(self) -> None:
        await self.frames.put(None)


def test_build_trade_subscription_uses_ssi_v3_data_topics() -> None:
    assert build_trade_subscription(["ssi", "HPG", "SSI"]) == {
        "method": "SUBSCRIBE",
        "channel": "DATA",
        "topics": ["trade.SSI", "trade.HPG"],
    }


def test_build_trade_subscription_rejects_empty_or_injected_symbols() -> None:
    with pytest.raises(ValueError):
        build_trade_subscription([])
    with pytest.raises(ValueError):
        build_trade_subscription(["SSI,order.*"])


async def test_stock_group_topics_use_data_token_and_report_ack_without_trade():
    socket = FakeWebSocket([])
    states = []
    stream = SsiV3MarketStream(lambda: "data-token", websocket_connect=lambda *a, **k: socket)

    async def connected(state):
        states.append(state)
        await stream.stop()

    await stream.run_topics(
        ["trade.AAA-BBB", "market.AAA-BBB"],
        lambda event: None,
        on_state=connected,
    )
    assert states == ["connected_idle"]
    assert socket.sent[0]["topics"] == ["trade.AAA-BBB", "market.AAA-BBB"]
    assert socket.sent[0]["channel"] == "DATA"


@pytest.mark.asyncio
async def test_stream_sends_bearer_and_delivers_raw_provider_trade_event() -> None:
    trade_frame = {
        "channel": "DATA",
        "topic": "trade.SSI",
        "data": {
            "s": "SSI",
            "t": "2026/10/03 10:15:30",
            "p": 45.50,
            "q": 200,
            "a": 45.25,
            "si": "B",
            "o": 44.50,
            "h": 45.50,
            "l": 44.25,
            "v": 12000,
        },
    }
    heartbeat = {
        "method": "PING",
        "channel": "HEARTBEAT",
        "time": "03-10-2026 10-15-00",
    }
    websocket = FakeWebSocket([heartbeat, trade_frame])
    connect_calls: list[tuple[str, dict[str, Any]]] = []

    def connect(url: str, **kwargs: Any) -> FakeWebSocket:
        connect_calls.append((url, kwargs))
        return websocket

    received = asyncio.Event()
    events = []

    async def on_event(event: Any) -> None:
        events.append(event)
        received.set()

    stream = SsiV3MarketStream(
        lambda: "otp-authorized-jwt",
        websocket_connect=connect,
        reconnect_base_delay=0,
        reconnect_max_delay=0,
    )
    task = asyncio.create_task(stream.run(["SSI"], on_event))
    await asyncio.wait_for(received.wait(), timeout=1)
    await stream.stop()
    await asyncio.wait_for(task, timeout=1)

    assert connect_calls[0][0] == DEFAULT_SSI_V3_STREAM_URL
    assert connect_calls[0][1]["additional_headers"] == {
        "Authorization": "Bearer otp-authorized-jwt"
    }
    assert connect_calls[0][1]["ping_interval"] is None
    assert websocket.sent[0] == {
        "method": "SUBSCRIBE",
        "channel": "DATA",
        "topics": ["trade.SSI"],
    }
    assert websocket.sent[1] == {
        "method": "PONG",
        "channel": "HEARTBEAT",
        "time": heartbeat["time"],
    }
    assert events[0].channel == "DATA"
    assert events[0].topic == "trade.SSI"
    assert events[0].content == trade_frame["data"]
    assert events[0].received_at.tzinfo is UTC


@pytest.mark.asyncio
async def test_stream_requires_authenticated_token_before_connecting() -> None:
    def forbidden_connect(*_: Any, **__: Any) -> Any:
        pytest.fail("must not connect without an authenticated token")

    stream = SsiV3MarketStream(lambda: "", websocket_connect=forbidden_connect)
    with pytest.raises(SsiV3StreamAuthenticationError):
        await stream.run(["SSI"], lambda _: None)


@pytest.mark.asyncio
async def test_stream_fails_closed_when_ssi_rejects_subscription() -> None:
    websocket = FakeWebSocket(
        [
            {
                "method": "SUBSCRIBE",
                "channel": "DATA",
                "status": "error",
                "message": "scope missing",
            }
        ]
    )
    stream = SsiV3MarketStream(
        lambda: "otp-authorized-jwt",
        websocket_connect=lambda *_args, **_kwargs: websocket,
    )
    with pytest.raises(SsiV3StreamSubscriptionError):
        await stream.run(["SSI"], lambda _: None)
