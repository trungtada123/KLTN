"""The Telegram channel consumes the same result and operation stream as the web UI."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any, Literal
from uuid import UUID

import httpx

ProgressSink = Callable[[dict[str, Any]], Awaitable[None]]
_MAX_FRAME_BYTES = 4 * 1024 * 1024


class BackendQueryError(RuntimeError):
    """A safe failure category; provider diagnostics never become chat messages."""

    def __init__(self, category: str, *, status_code: int | None = None) -> None:
        self.category = category
        self.status_code = status_code
        super().__init__(category)


def validate_result(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or not isinstance(value.get("answer"), str):
        raise BackendQueryError("invalid_result")
    if not isinstance(value.get("claims", []), list):
        raise BackendQueryError("invalid_claims")
    return value


_CAPABILITY = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


def _conversation_id(value: object) -> str:
    if not isinstance(value, str):
        raise BackendQueryError("invalid_conversation")
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise BackendQueryError("invalid_conversation") from exc


def _conversation_headers(capability: str) -> dict[str, str]:
    if not isinstance(capability, str) or _CAPABILITY.fullmatch(capability) is None:
        raise BackendQueryError("invalid_conversation")
    return {"X-Conversation-Key": capability}


async def list_backend_conversations(
    client: httpx.AsyncClient, api_root: str, *, capability: str
) -> list[dict[str, Any]]:
    """Recover a just-created conversation if the create response was lost."""
    response = await client.get(
        api_root + "/api/v1/conversations",
        params={"offset": 0, "limit": 100},
        headers=_conversation_headers(capability),
        timeout=10,
    )
    response.raise_for_status()
    try:
        payload = response.json()
        rows = payload.get("conversations") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ValueError("invalid conversation list")
        return [
            {**row, "id": _conversation_id(row.get("id"))}
            for row in rows
            if isinstance(row, dict)
        ]
    except (ValueError, TypeError, AttributeError) as exc:
        raise BackendQueryError("invalid_conversation_list") from exc


async def create_backend_conversation(
    client: httpx.AsyncClient,
    api_root: str,
    *,
    capability: str,
) -> str:
    """Create a private backend conversation with a chat-scoped capability."""
    response = await client.post(
        api_root + "/api/v1/conversations",
        json={"title": "Telegram"},
        headers=_conversation_headers(capability),
        timeout=10,
    )
    response.raise_for_status()
    try:
        payload = response.json()
        return _conversation_id(payload.get("id") if isinstance(payload, dict) else None)
    except (ValueError, TypeError, AttributeError) as exc:
        raise BackendQueryError("invalid_conversation") from exc


async def delete_backend_conversation(
    client: httpx.AsyncClient,
    api_root: str,
    *,
    conversation_id: str,
    capability: str,
) -> None:
    """Delete the old durable context before a user starts a new one."""
    identifier = _conversation_id(conversation_id)
    response = await client.delete(
        api_root + f"/api/v1/conversations/{identifier}",
        headers=_conversation_headers(capability),
        timeout=10,
    )
    if response.status_code != 404:
        response.raise_for_status()


async def financial_catalog_backend(
    client: httpx.AsyncClient, api_root: str, *, capability: str
) -> list:
    """Read the registered reports without starting an analysis turn."""
    response = await client.get(
        api_root + "/api/v1/financial-reports",
        headers=_conversation_headers(capability),
        timeout=10,
    )
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as exc:
        raise BackendQueryError("invalid_financial_catalog") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("documents"), list):
        raise BackendQueryError("invalid_financial_catalog")
    if payload.get("enabled") is not True:
        raise BackendQueryError("financial_catalog_unavailable")
    return payload["documents"]


async def query_backend(
    client: httpx.AsyncClient,
    api_root: str,
    *,
    question: str,
    user_id: str,
    force_refresh: bool = False,
    news_mode: Literal["live", "snapshot"] | None = None,
    progress: ProgressSink | None = None,
    timeout_seconds: int = 90,
    conversation_id: str | None = None,
    client_turn_id: str | None = None,
    conversation_capability: str | None = None,
    document_id: str | None = None,
) -> dict[str, Any]:
    """Read bounded SSE frames. Never retry a costly query after an ambiguous failure."""
    body = {
        "question": question,
        "channel": "telegram",
        "options": {"force_refresh": force_refresh, "include_trace": True},
    }
    if news_mode is not None:
        body["options"]["news_mode"] = news_mode
    if document_id:
        body["context"] = {"document_id": document_id}
        body["options"]["financial_new_question"] = True
    headers = {"X-User-ID": user_id, "Accept": "text/event-stream"}
    supplied = (conversation_id, client_turn_id, conversation_capability)
    if any(value is not None for value in supplied):
        if any(value is None for value in supplied):
            raise BackendQueryError("invalid_conversation")
        body["conversation_id"] = _conversation_id(conversation_id)
        try:
            body["client_turn_id"] = str(UUID(str(client_turn_id)))
        except (ValueError, TypeError, AttributeError) as exc:
            raise BackendQueryError("invalid_conversation") from exc
        headers.update(_conversation_headers(str(conversation_capability)))
    timeout = httpx.Timeout(timeout_seconds, connect=5)
    async with client.stream(
        "POST", api_root + "/api/v1/query/stream", json=body, headers=headers, timeout=timeout
    ) as response:
        response.raise_for_status()
        if "text/event-stream" not in response.headers.get("content-type", ""):
            raise BackendQueryError("invalid_stream")
        event_type = "message"
        data: list[str] = []
        frame_size = 0
        async for line in response.aiter_lines():
            if line.startswith(":"):
                continue
            if not line:
                if not data:
                    event_type = "message"
                    continue
                try:
                    payload = json.loads("\n".join(data))
                except (ValueError, TypeError) as exc:
                    raise BackendQueryError("invalid_frame") from exc
                data, frame_size = [], 0
                if event_type == "result":
                    return validate_result(payload)
                if event_type == "error":
                    raise BackendQueryError("query_failed")
                if event_type == "progress" and isinstance(payload, dict) and progress:
                    await progress(payload)
                event_type = "message"
            elif line.startswith("event:"):
                event_type = line[6:].strip()
            elif line.startswith("data:"):
                value = line[5:].lstrip(" ")
                frame_size += len(value.encode("utf-8"))
                if frame_size > _MAX_FRAME_BYTES:
                    raise BackendQueryError("frame_too_large")
                data.append(value)
        raise BackendQueryError("incomplete_stream")


async def cached_price_backend(
    client: httpx.AsyncClient,
    api_root: str,
    *,
    ticker: str,
    user_id: str,
) -> dict[str, Any]:
    response = await client.get(
        api_root + f"/api/v1/integrations/telegram/price/{ticker}",
        headers={"X-User-ID": user_id},
        timeout=10,
    )
    response.raise_for_status()
    return validate_result(response.json())


async def saved_news_backend(
    client: httpx.AsyncClient,
    api_root: str,
    *,
    ticker: str,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Read public saved-news metadata by canonical ticker."""
    ticker = ticker.upper()
    response = await client.get(
        api_root + "/api/v1/query/news/library",
        params={"ticker": ticker, "limit": limit},
        timeout=10,
    )
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as exc:
        raise BackendQueryError("invalid_saved_news") from exc
    rows = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) > limit:
        raise BackendQueryError("invalid_saved_news")
    for row in rows:
        if (
            not isinstance(row, dict)
            or not all(isinstance(row.get(field), str) for field in ("title", "source", "url"))
            or not isinstance(row.get("tickers"), list)
            or ticker not in row["tickers"]
            or any(
                row.get(field) is not None and not isinstance(row[field], str)
                for field in ("published_at", "updated_at", "available_at")
            )
        ):
            raise BackendQueryError("invalid_saved_news")
    return rows
