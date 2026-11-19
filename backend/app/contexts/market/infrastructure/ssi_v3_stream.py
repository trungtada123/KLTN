"""SSI FastConnect v3 market-data WebSocket transport.

The transport deliberately accepts an access-token provider instead of SSI
credentials. The application owns token renewal. DATA market subscriptions use
an FCData token without the Trading OTP flow. Tokens are kept out
of logs and out of event objects.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import random
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import websockets

logger = logging.getLogger(__name__)

DEFAULT_SSI_V3_STREAM_URL = "wss://stream.ssi.com.vn/ws/v3"
_HEARTBEAT_SECONDS = 25.0

AccessTokenProvider = Callable[[], str | Awaitable[str]]
MarketEventCallback = Callable[["SsiV3MarketEvent"], Any | Awaitable[Any]]


class SsiV3StreamError(RuntimeError):
    """Base error for SSI v3 market streaming."""


class SsiV3StreamAuthenticationError(SsiV3StreamError):
    """Raised when the token provider cannot supply an authenticated token."""


class SsiV3StreamSubscriptionError(SsiV3StreamError):
    """Raised when SSI rejects a market-data subscription."""


@dataclass(frozen=True, slots=True)
class SsiV3MarketEvent:
    """A market-data frame with provider content kept in its original form.

    For trade topics, SSI v3 currently sends abbreviated fields in ``content``:
    ``t`` (provider trading time), ``s`` (symbol), ``p`` (price), ``q``
    (matched quantity), ``si`` (side), and ``v`` (cumulative volume). The
    receive timestamp is availability metadata only; it must not replace the
    provider's event time.
    """

    channel: str
    topic: str
    content: Mapping[str, Any]
    received_at: datetime


def build_trade_subscription(symbols: Sequence[str]) -> dict[str, Any]:
    """Build SSI's documented v3 DATA subscription for individual trade ticks."""
    normalized = tuple(dict.fromkeys(symbol.strip().upper() for symbol in symbols))
    if not normalized:
        raise ValueError("At least one SSI symbol is required")
    if any(not symbol or not symbol.replace("_", "").isalnum() for symbol in normalized):
        raise ValueError("SSI symbols must contain only letters, digits, or underscores")
    return {
        "method": "SUBSCRIBE",
        "channel": "DATA",
        "topics": [f"trade.{symbol}" for symbol in normalized],
    }


class SsiV3MarketStream:
    """Connect and continuously subscribe to SSI v3 market trade topics.

    ``run`` retries transient disconnects with capped exponential backoff. It
    requests a fresh token from ``access_token_provider`` before every new
    connection, allowing the auth client to refresh a prior OTP session. The
    provider must raise an authentication-required error (or return an empty
    value) when no OTP-authorized session exists.
    """

    def __init__(
        self,
        access_token_provider: AccessTokenProvider,
        *,
        stream_url: str = DEFAULT_SSI_V3_STREAM_URL,
        max_reconnects: int = 8,
        reconnect_base_delay: float = 1.0,
        reconnect_max_delay: float = 30.0,
        ack_timeout: float = 12.0,
        websocket_connect: Callable[..., Any] | None = None,
    ) -> None:
        if max_reconnects < 0:
            raise ValueError("max_reconnects cannot be negative")
        if reconnect_base_delay < 0 or reconnect_max_delay < reconnect_base_delay:
            raise ValueError("Invalid reconnect delay bounds")
        self._access_token_provider = access_token_provider
        self._stream_url = stream_url
        self._max_reconnects = max_reconnects
        self._reconnect_base_delay = reconnect_base_delay
        self._reconnect_max_delay = reconnect_max_delay
        self._ack_timeout = ack_timeout
        self._websocket_connect = websocket_connect or websockets.connect
        self._stop_event = asyncio.Event()
        self._connection: Any | None = None
        self._on_state = None
        self._active_heartbeat = True

    async def run(
        self,
        symbols: Sequence[str],
        on_event: MarketEventCallback,
    ) -> None:
        """Run the stream until stopped; reconnects and re-subscribes as needed."""
        self._active_heartbeat = True
        self._on_state = None
        await self._run_subscription(build_trade_subscription(symbols), on_event)

    async def run_topics(self, topics, on_event, *, on_state=None):
        allowed = {
            f"{kind}.{board}" for kind in ("trade", "market") for board in ("hose", "hnx", "upcom")
        }
        if (
            not topics
            or len(topics) > 250
            or any(
                topic not in allowed
                and not re.fullmatch(
                    r"(?:trade|market)\.[A-Z0-9]{1,16}(?:-[A-Z0-9]{1,16}){0,99}", topic
                )
                for topic in topics
            )
        ):
            raise ValueError("Expected explicit market board or stock-symbol group topics")
        self._active_heartbeat = False
        self._on_state = on_state
        await self._run_subscription(
            {"method": "SUBSCRIBE", "channel": "DATA", "topics": list(topics)}, on_event
        )

    async def _run_subscription(self, subscription, on_event):
        self._stop_event.clear()
        reconnects = 0

        while not self._stop_event.is_set():
            token = await self._get_access_token()
            try:
                await self._run_connection(token, subscription, on_event)
                reconnects = 0
            except asyncio.CancelledError:
                raise
            except (SsiV3StreamAuthenticationError, SsiV3StreamSubscriptionError):
                raise
            except Exception as exc:
                if self._stop_event.is_set():
                    return
                reconnects += 1
                if reconnects > self._max_reconnects:
                    raise SsiV3StreamError(
                        f"SSI market stream disconnected after {self._max_reconnects} retries"
                    ) from exc
                ceiling = min(
                    self._reconnect_max_delay,
                    self._reconnect_base_delay * (2 ** (reconnects - 1)),
                )
                delay = random.uniform(ceiling * 0.75, ceiling) if ceiling else 0.0
                # Deliberately omit exception text; some WebSocket exceptions
                # include request headers or server payloads.
                logger.warning(
                    "SSI market stream disconnected (%s); retry %d/%d in %.1fs",
                    type(exc).__name__,
                    reconnects,
                    self._max_reconnects,
                    delay,
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                except TimeoutError:
                    pass

    async def stop(self) -> None:
        """Stop ``run`` and close its active connection, if any."""
        self._stop_event.set()
        connection = self._connection
        if connection is not None:
            await connection.close()

    async def _get_access_token(self) -> str:
        token_value = self._access_token_provider()
        token = await token_value if inspect.isawaitable(token_value) else token_value
        if not isinstance(token, str) or not token.strip():
            raise SsiV3StreamAuthenticationError(
                "An SSI FCData access token is required for market streaming"
            )
        return token.strip()

    async def _run_connection(
        self,
        token: str,
        subscription: Mapping[str, Any],
        on_event: MarketEventCallback,
    ) -> None:
        headers = {"Authorization": f"Bearer {token}"}
        async with self._websocket_connect(
            self._stream_url,
            additional_headers=headers,
            ping_interval=None,
        ) as connection:
            self._connection = connection
            heartbeat_task = asyncio.create_task(self._send_heartbeats(connection))
            try:
                await connection.send(json.dumps(subscription, separators=(",", ":")))
                await self._receive(connection, on_event)
            finally:
                if heartbeat_task is not None:
                    heartbeat_task.cancel()
                    try:
                        await heartbeat_task
                    except asyncio.CancelledError:
                        pass
                self._connection = None

    async def _send_heartbeats(self, connection: Any) -> None:
        # Match SSI's official SDK request model: PING_PONG on HEARTBEAT, with
        # an empty topics list. Disable RFC-level pings so only SSI's app-level
        # heartbeat protocol is used.
        message = {
            "method": "PING_PONG",
            "channel": "HEARTBEAT",
            "topics": [],
        }
        if not self._active_heartbeat:
            # A documented read-only request verifies idle connection liveness
            # without claiming a market event was received on a closed market.
            message = {"method": "LIST_SUBSCRIPTION"}
        while not self._stop_event.is_set():
            await asyncio.sleep(_HEARTBEAT_SECONDS)
            if self._stop_event.is_set():
                return
            await connection.send(json.dumps(message, separators=(",", ":")))

    async def _receive(
        self,
        connection: Any,
        on_event: MarketEventCallback,
    ) -> None:
        subscribed = False
        while not self._stop_event.is_set():
            try:
                raw = await asyncio.wait_for(
                    connection.recv(),
                    timeout=self._ack_timeout
                    if not subscribed
                    else (None if self._active_heartbeat else 90),
                )
            except TimeoutError as exc:
                raise SsiV3StreamSubscriptionError(
                    "SSI market stream became unresponsive"
                    if subscribed
                    else "SSI did not acknowledge the market-data subscription"
                ) from exc
            if raw is None:
                return
            try:
                frame = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                logger.warning("Ignoring a non-JSON SSI market-stream frame")
                continue
            if not isinstance(frame, dict):
                logger.warning("Ignoring an invalid SSI market-stream frame")
                continue

            method = str(frame.get("method", "")).upper()
            channel = str(frame.get("channel", ""))
            status = str(frame.get("status", "")).lower()
            if channel == "HEARTBEAT" and method == "PING":
                # SSI's market-data heartbeat contract requires an application
                # PONG that echoes the server-provided timestamp verbatim.
                # Do not synthesize a local time: the server uses its value to
                # match the response to this specific heartbeat.
                heartbeat_time = frame.get("time")
                if not isinstance(heartbeat_time, str) or not heartbeat_time:
                    logger.warning("Ignoring an incomplete SSI heartbeat frame")
                    continue
                await connection.send(
                    json.dumps(
                        {
                            "method": "PONG",
                            "channel": "HEARTBEAT",
                            "time": heartbeat_time,
                        },
                        separators=(",", ":"),
                    )
                )
                continue
            if status == "error":
                # SSI's response can describe scope/auth failures. Keep it out
                # of logs and exception text to avoid leaking server details.
                if method == "SUBSCRIBE":
                    raise SsiV3StreamSubscriptionError("SSI rejected the market-data subscription")
                raise SsiV3StreamError("SSI rejected a market-stream request")
            if method == "SUBSCRIBE" and channel == "DATA":
                if status != "ok":
                    raise SsiV3StreamSubscriptionError(
                        "SSI returned an unsuccessful market-data subscription acknowledgement"
                    )
                subscribed = True
                if self._on_state is not None:
                    result = self._on_state("connected_idle")
                    if inspect.isawaitable(result):
                        await result
                continue
            if channel != "DATA":
                continue

            topic = frame.get("topic")
            content = frame.get("data")
            if not isinstance(topic, str) or not isinstance(content, dict):
                logger.warning("Ignoring an incomplete SSI market-data frame")
                continue
            event = SsiV3MarketEvent(
                channel=channel,
                topic=topic,
                content=dict(content),
                received_at=datetime.now(UTC),
            )
            result = on_event(event)
            if inspect.isawaitable(result):
                await result
