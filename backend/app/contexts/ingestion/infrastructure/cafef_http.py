"""Bounded retry and request pacing for CafeF's public GET endpoints."""

from __future__ import annotations

import random
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

_TEMPORARY = {429, 500, 502, 503, 504}
_MAX_INLINE_WAIT = 8.0


def retry_after(error: Exception) -> float:
    if not isinstance(error, httpx.HTTPStatusError):
        return 0.0
    value = error.response.headers.get("retry-after", "").strip()
    if value.isascii() and value.isdigit():
        return float(int(value[:9]))
    if value:
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is not None:
                return max(0.0, (when - datetime.now(UTC)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            pass
    return 0.0


def retry_get(operation):
    for attempt in range(3):
        try:
            return operation()
        except (httpx.HTTPStatusError, httpx.TransportError) as error:
            status = (
                error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
            )
            if attempt == 2 or (status is not None and status not in _TEMPORARY):
                raise
            wait = max(2**attempt + random.uniform(0, 0.25), retry_after(error))
            if wait > _MAX_INLINE_WAIT:
                raise
            time.sleep(wait)


class RequestPacing:
    """Space consecutive requests sent by this synchronous collector."""

    def __init__(self, minimum_seconds: float):
        self.minimum_seconds = minimum_seconds
        self.last_request = None

    def __call__(self, request: httpx.Request) -> None:
        if self.minimum_seconds and self.last_request is not None:
            gap = random.uniform(self.minimum_seconds, self.minimum_seconds * 1.25)
            remaining = self.last_request + gap - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
        self.last_request = time.monotonic()
