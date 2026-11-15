"""SSI FastConnect Data v2 SignalR market-data stream.

SSI's official Python client uses the ASP.NET SignalR 1.5 protocol. This
adapter implements the same narrow connection contract with the backend's
existing ``httpx`` and ``websockets`` dependencies, while keeping bearer tokens
and negotiated connection tokens out of logs and exceptions.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx

SSI_MARKET_DATA_HUB = "FcMarketDataV2Hub"
SSI_BROADCAST_METHOD = "Broadcast"
SSI_ERROR_METHOD = "Error"
SSI_SWITCH_CHANNELS_METHOD = "SwitchChannels"
SSI_SIGNALR_PROTOCOL = "1.5"
DEFAULT_SSI_STREAM_URL = "https://fc-datahub.ssi.com.vn/v2.0"

TokenProvider = Callable[[], str | Awaitable[str]]


class SsiSignalRError(RuntimeError):
    """Raised for malformed SSI SignalR exchanges without echoing wire data."""


class SsiSignalRUnavailable(SsiSignalRError):
    """Raised after the configured number of consecutive connection failures."""


class SsiStreamCallbackError(SsiSignalRError):
    """Raised when the consumer callback fails while handling a market update."""


@dataclass(frozen=True, slots=True)
class SsiStreamEvent:
    """One decoded SSI broadcast and its local receive time.

    ``content`` preserves the original SSI field names, including
    ``TradingDate`` and ``Time``. ``data_type`` is normalized to uppercase,
    so quote broadcasts identify as ``X-QUOTE`` and trade broadcasts as
    ``X-TRADE``.
    """

    data_type: str
    content: dict[str, Any]
    received_at: datetime


EventCallback = Callable[[SsiStreamEvent], None | Awaitable[None]]


def parse_ssi_broadcast(message: object, *, received_at: datetime | None = None) -> SsiStreamEvent:
    """Parse the provider's ``DataType`` / ``Content`` broadcast payload."""
    if isinstance(message, str):
        try:
            message = json.loads(message)
        except json.JSONDecodeError as exc:
            raise SsiSignalRError("SSI broadcast was not valid JSON") from exc
    if not isinstance(message, Mapping):
        raise SsiSignalRError("SSI broadcast had an invalid shape")

    content = message.get("Content", message.get("content"))
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except json.JSONDecodeError as exc:
            raise SsiSignalRError("SSI broadcast content was not valid JSON") from exc
    if not isinstance(content, dict):
        raise SsiSignalRError("SSI broadcast content had an invalid shape")

    # SSI's stream docs use both DataType and Datatype in examples. RType
    # identifies quote/trade subtypes where the outer frame only says "X".
    raw_type = (
        content.get("RType")
        or content.get("rtype")
        or message.get("DataType")
        or message.get("Datatype")
        or message.get("dataType")
        or ""
    )
    data_type = str(raw_type).strip().upper()
    if not data_type:
        raise SsiSignalRError("SSI broadcast did not identify its data type")

    timestamp = received_at or datetime.now(UTC)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    else:
        timestamp = timestamp.astimezone(UTC)
    return SsiStreamEvent(data_type=data_type, content=content, received_at=timestamp)


def _hub_url(stream_url: str) -> str:
    """Return the HTTPS SignalR hub URL from SSI's documented stream base."""
    parsed = urlsplit(stream_url.strip())
    scheme = {"wss": "https", "ws": "http"}.get(parsed.scheme, parsed.scheme)
    if scheme not in {"https", "http"} or not parsed.netloc:
        raise ValueError("SSI stream URL must be an HTTP(S) endpoint")
    if parsed.query or parsed.fragment:
        raise ValueError("SSI stream URL cannot contain a query or fragment")
    path = parsed.path.rstrip("/")
    if not path.lower().endswith("/signalr"):
        path += "/signalr"
    return urlunsplit((scheme, parsed.netloc, path, "", ""))


def _websocket_url(hub_url: str, response: Mapping[str, Any], connection_data: str) -> str:
    connection_token = response.get("ConnectionToken")
    protocol_version = response.get("ProtocolVersion")
    if not isinstance(connection_token, str) or not connection_token:
        raise SsiSignalRError("SSI SignalR negotiation omitted its connection token")
    if not isinstance(protocol_version, str) or not protocol_version:
        raise SsiSignalRError("SSI SignalR negotiation omitted its protocol version")

    parsed = urlsplit(hub_url)
    scheme = "wss" if parsed.scheme == "https" else "ws"
    query = urlencode(
        {
            "transport": "webSockets",
            "connectionToken": connection_token,
            "connectionData": connection_data,
            "clientProtocol": protocol_version,
        }
    )
    return urlunsplit((scheme, parsed.netloc, f"{parsed.path}/connect", query, ""))


def _subscription_invocation(channel: str) -> dict[str, Any]:
    """Build the official SDK's SignalR hub invocation for SwitchChannels."""
    return {
        "H": SSI_MARKET_DATA_HUB.lower(),
        "M": SSI_SWITCH_CHANNELS_METHOD,
        "A": [channel],
        "I": "0",
    }


class SsiSignalRClient:
    """Connect to the SSI FastConnect Data v2 SignalR hub and stream one channel.

    The token provider is called before every connection attempt, allowing the
    v2 auth client to renew an expired token after a drop. A stable connection
    uses WebSocket control ping/pong; after a disconnect this client
    re-negotiates and re-subscribes with bounded exponential backoff.
    """

    def __init__(
        self,
        token_provider: TokenProvider,
        *,
        stream_url: str = DEFAULT_SSI_STREAM_URL,
        max_retries: int = 5,
        base_backoff_seconds: float = 1.0,
        max_backoff_seconds: float = 30.0,
        timeout_seconds: float = 12.0,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if base_backoff_seconds < 0 or max_backoff_seconds < base_backoff_seconds:
            raise ValueError("SSI SignalR backoff values are invalid")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.token_provider = token_provider
        self.hub_url = _hub_url(stream_url)
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.timeout_seconds = timeout_seconds

    async def run(self, channel: str, on_event: EventCallback) -> None:
        """Stream a channel until cancelled or the bounded retry budget is spent."""
        if not isinstance(channel, str) or not channel.strip():
            raise ValueError("SSI channel must be a non-empty string")
        if len(channel) > 8192:
            raise ValueError("SSI channel is too long")

        connection_data = json.dumps(
            [{"name": SSI_MARKET_DATA_HUB}], separators=(",", ":")
        )
        failures = 0
        while True:
            try:
                token = self.token_provider()
                if inspect.isawaitable(token):
                    token = await token
                if not isinstance(token, str) or not token:
                    raise SsiSignalRError("SSI token provider returned no access token")
                await self._run_connection(token, connection_data, channel, on_event)
                # A cleanly closed market stream is a failed session and must
                # be negotiated again just like an interrupted one.
                raise SsiSignalRError("SSI SignalR stream closed")
            except asyncio.CancelledError:
                raise
            except SsiStreamCallbackError:
                raise
            except Exception:
                if failures >= self.max_retries:
                    raise SsiSignalRUnavailable(
                        "SSI SignalR connection stopped after bounded retries"
                    ) from None
                delay = min(
                    self.max_backoff_seconds,
                    self.base_backoff_seconds * (2**failures),
                )
                failures += 1
                await asyncio.sleep(delay)

    async def _run_connection(
        self,
        token: str,
        connection_data: str,
        channel: str,
        on_event: EventCallback,
    ) -> None:
        headers = {"Authorization": f"Bearer {token}"}
        negotiate_url = f"{self.hub_url}/negotiate"
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout_seconds),
                follow_redirects=False,
            ) as client:
                response = await client.post(
                    negotiate_url,
                    headers=headers,
                    params={
                        "connectionData": connection_data,
                        "clientProtocol": SSI_SIGNALR_PROTOCOL,
                    },
                )
                if response.status_code != 200:
                    raise SsiSignalRError(
                        f"SSI SignalR negotiation returned HTTP {response.status_code}"
                    )
                negotiated = response.json()
        except SsiSignalRError:
            raise
        except Exception:
            # Do not include httpx exceptions: they may contain request URLs.
            raise SsiSignalRError("SSI SignalR negotiation failed") from None

        if not isinstance(negotiated, Mapping):
            raise SsiSignalRError("SSI SignalR negotiation had an invalid shape")
        socket_url = _websocket_url(self.hub_url, negotiated, connection_data)

        try:
            import websockets

            async with websockets.connect(
                socket_url,
                additional_headers=headers,
                open_timeout=self.timeout_seconds,
                close_timeout=5,
                ping_interval=20,
                ping_timeout=20,
            ) as socket:
                await socket.send(
                    json.dumps(_subscription_invocation(channel), separators=(",", ":"))
                )
                async for raw in socket:
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8")
                    try:
                        frame = json.loads(raw)
                    except (TypeError, json.JSONDecodeError) as exc:
                        raise SsiSignalRError("SSI SignalR frame was not valid JSON") from exc
                    events = _broadcast_events(frame)
                    for event in events:
                        try:
                            result = on_event(event)
                            if inspect.isawaitable(result):
                                await result
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            raise SsiStreamCallbackError(
                                "SSI market event callback failed"
                            ) from exc
        except SsiSignalRError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception:
            # WebSocket exceptions can include the negotiated URL/token.
            raise SsiSignalRError("SSI SignalR WebSocket session failed") from None


def _broadcast_events(frame: object) -> list[SsiStreamEvent]:
    """Extract Broadcast callbacks from an ASP.NET SignalR 1.5 server frame."""
    if not isinstance(frame, Mapping):
        raise SsiSignalRError("SSI SignalR frame had an invalid shape")
    if frame.get("E"):
        raise SsiSignalRError("SSI SignalR server reported an error")

    invocations = frame.get("M")
    if invocations is None:
        # SignalR keep-alive / initialization frames carry no market update.
        return []
    if not isinstance(invocations, list):
        raise SsiSignalRError("SSI SignalR invocation list had an invalid shape")

    events: list[SsiStreamEvent] = []
    received_at = datetime.now(UTC)
    for invocation in invocations:
        if not isinstance(invocation, Mapping):
            raise SsiSignalRError("SSI SignalR invocation had an invalid shape")
        method = str(invocation.get("M", "")).casefold()
        if method == SSI_ERROR_METHOD.casefold():
            raise SsiSignalRError("SSI SignalR hub reported an error")
        if method != SSI_BROADCAST_METHOD.casefold():
            continue
        arguments = invocation.get("A")
        if not isinstance(arguments, list) or not arguments:
            raise SsiSignalRError("SSI SignalR broadcast had no payload")
        events.append(parse_ssi_broadcast(arguments[0], received_at=received_at))
    return events
