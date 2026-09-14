"""Provider-neutral realtime stream boundary.

The SSI websocket implementation can be plugged into ``publish`` after the
official channel and message contract is verified. The store owns deduplication
and never mutates historical bars.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.contexts.market.domain.models import QuoteEvent


@dataclass(frozen=True, slots=True)
class RealtimeSubscription:
    tickers: tuple[str, ...]
    channel: str = "quotes"


class SsiRealtimeClient:
    """Reconnectable SSI stream transport with provider payloads left opaque.

    The portal documents the stream host and topic families, but the exact
    subscribe envelope is SDK/version-specific. Callers therefore provide the
    already verified JSON envelope; this class owns token headers, reconnect,
    and re-subscription without guessing the wire schema.
    """

    def __init__(
        self,
        token: str,
        *,
        # Keep the Developer Portal stream host as the default; deployments can
        # override it with the versioned SDK path through SSI_STREAM_URL.
        stream_url: str | None = None,
        max_retries: int = 5,
        backoff_seconds: float = 1.0,
    ) -> None:
        if not token:
            raise ValueError("SSI stream token is required")
        self.token = token
        self.stream_url = stream_url or os.getenv("SSI_STREAM_URL", "wss://stream.ssi.com.vn")
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds

    async def run(
        self,
        subscription_message: dict[str, Any],
        on_message: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        connector: Callable[..., Any] | None = None,
    ) -> None:
        """Consume until cancelled, reconnecting and resubscribing on drops."""
        if not isinstance(subscription_message, dict):
            raise ValueError("subscription message must be an object")
        if connector is None:
            import websockets

            connector = websockets.connect
        headers = {"Authorization": f"Bearer {self.token}"}
        attempt = 0
        while True:
            try:
                async with connector(self.stream_url, additional_headers=headers) as socket:
                    await socket.send(json.dumps(subscription_message, separators=(",", ":")))
                    attempt = 0
                    async for raw in socket:
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8")
                        payload = json.loads(raw)
                        if isinstance(payload, dict):
                            # SSI may expose heartbeat as an application-level
                            # message in addition to WebSocket control frames.
                            # Reply immediately and do not persist it as a quote.
                            message_type = str(
                                payload.get("type") or payload.get("event") or ""
                            ).lower()
                            if message_type in {"ping", "heartbeat"}:
                                await socket.send(
                                    json.dumps({"type": "pong"}, separators=(",", ":"))
                                )
                                continue
                            await on_message(payload)
                attempt += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                if attempt >= self.max_retries:
                    raise
                await asyncio.sleep(self.backoff_seconds * (2**attempt))


class RealtimeEventStore:
    """In-memory projection used by the fixture and as a stream test oracle."""

    def __init__(self) -> None:
        self._events: dict[tuple[str, str], QuoteEvent] = {}

    def publish(self, event: QuoteEvent, *, event_id: str) -> bool:
        key = (event.provider if hasattr(event, "provider") else event.channel, event_id)
        if key in self._events:
            return False
        self._events[key] = event
        return True

    def latest(self, ticker: str) -> QuoteEvent | None:
        matches = [event for event in self._events.values() if event.ticker == ticker.upper()]
        return max(matches, key=lambda event: event.event_time) if matches else None


def parse_ssi_quote(payload: dict[str, Any], *, available_at: datetime) -> tuple[str, QuoteEvent]:
    """Normalize a payload only after field names are confirmed in SSI docs."""
    event_id = str(payload.get("event_id") or payload.get("EventID") or payload.get("id") or "")
    ticker = str(payload.get("ticker") or payload.get("Symbol") or "").upper()
    event_time = payload.get("event_time") or payload.get("EventTime")
    if isinstance(event_time, str):
        try:
            event_time = datetime.fromisoformat(event_time.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("SSI quote payload has invalid event time") from exc
    if not event_id or not ticker or not isinstance(event_time, datetime):
        raise ValueError("unverified or incomplete SSI quote payload")
    price = payload.get("price", payload.get("LastPrice"))
    volume = payload.get("volume", payload.get("LastVol", 0))
    if price is None:
        raise ValueError("SSI quote payload has no price")
    from decimal import Decimal

    return event_id, QuoteEvent(
        ticker=ticker,
        event_time=event_time,
        price=Decimal(str(price)),
        volume=int(volume),
        available_at=available_at,
    )
