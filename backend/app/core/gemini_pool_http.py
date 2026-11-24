"""Bounded async HTTP attempts using the shared credential admission ledger."""

from __future__ import annotations

import asyncio
import json
import time

import httpx

from app.core.gemini_pool import PoolUnavailable
from app.core.gemini_pool_budget import remaining_budget


class PoolRateLimited(RuntimeError):
    def __init__(self, reason: str, *, status_codes: list[int] | tuple[int, ...] = ()) -> None:
        super().__init__("Gemini credentials temporarily unavailable")
        self.reason = reason
        self.status_codes = tuple(status_codes)


class PoolProviderUnavailable(RuntimeError):
    def __init__(
        self, reason: str, status_code: int | None = None, *,
        status_codes: list[int] | tuple[int, ...] = (),
        transport_errors: list[str] | tuple[str, ...] = (),
    ) -> None:
        super().__init__("Gemini provider unavailable")
        self.reason = reason
        self.status_code = status_code
        self.status_codes = tuple(status_codes)
        self.transport_errors = tuple(transport_errors)


async def generate_with_pool(
    pool, *, model: str, body: dict, timeout_seconds: float, workload: str = "main",
) -> dict:
    deadline = time.monotonic() + remaining_budget(timeout_seconds)
    # Conservative admission estimate, not a claim about provider token usage.
    estimate = max(1, len(json.dumps(body, ensure_ascii=False).encode("utf-8")) // 3)
    attempts = pool.attempts(provider_retries=2) if workload == "financial" else pool.attempts()
    status_codes: list[int] = []
    transport_errors: list[str] = []
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    last_status = None
    waiting_for_credential = False
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            lease = attempts.acquire(
                pool,
                model=model,
                workload=workload,
                estimated_tokens=estimate,
                lease_seconds=remaining + 2,
            )
        except PoolUnavailable as exc:
            if exc.credential_busy:
                waiting_for_credential = True
                # Another workload can release its lease well before expiry.
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(0.2, remaining, exc.retry_after_seconds))
                continue
            waiting_for_credential = False
            if attempts.last_reason is None and exc.retry_after_seconds:
                raise PoolRateLimited("local_admission_limit") from None
            break
        waiting_for_credential = False
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(remaining):
                attempt_timeout = min(9, remaining) if workload == "financial" else remaining
                timeout = httpx.Timeout(attempt_timeout, connect=min(5, attempt_timeout))
                async with httpx.AsyncClient(timeout=timeout) as client:
                    response = await client.post(
                        url, headers={"x-goog-api-key": lease.key}, json=body
                    )
        except BaseException as exc:
            outcome = pool.finish(lease, status_code=None)
            last_status = None
            if not isinstance(exc, (httpx.HTTPError, TimeoutError)):
                raise
            transport_errors.append(type(exc).__name__)
        else:
            last_status = response.status_code
            status_codes.append(response.status_code)
            try:
                payload = response.json()
            except (ValueError, TypeError):
                payload = {}
            outcome = pool.finish(
                lease, status_code=response.status_code, headers=response.headers,
                error_payload=payload,
            )
            if response.status_code == 200:
                if not isinstance(payload, dict) or not payload:
                    raise PoolProviderUnavailable(
                        "invalid_response", last_status, status_codes=status_codes,
                        transport_errors=transport_errors,
                    )
                return payload
        delay = attempts.retry_delay(lease, outcome)
        if delay is None or deadline - time.monotonic() <= delay:
            break
        if delay:
            await asyncio.sleep(delay)
    if attempts.quota_rejected:
        raise PoolRateLimited(attempts.last_reason or "rate_limit", status_codes=status_codes)
    raise PoolProviderUnavailable(
        "credential_busy" if waiting_for_credential else attempts.last_reason or "no_eligible_credential",
        last_status,
        status_codes=status_codes, transport_errors=transport_errors,
    )
