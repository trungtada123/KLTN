"""Small, token-safe HTTP transport for the Telegram Bot API.

The transport deliberately does not retry requests whose delivery may have
started before a network failure. Telegram 429 responses are definitive
rejections, so those may be retried when Telegram supplied a bounded
``retry_after`` value.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import traceback
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_METHOD_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,63}$")
_PROTECTED_TOKENS: set[str] = set()
_REDACTION_LOCK = threading.Lock()
_REDACTION_FACTORY_INSTALLED = False


def _redact(value: str) -> str:
    with _REDACTION_LOCK:
        tokens = tuple(_PROTECTED_TOKENS)
    for token in tokens:
        value = value.replace(token, "[REDACTED_TELEGRAM_TOKEN]")
    return value


def _sanitize_log_record(record: logging.LogRecord) -> None:
    try:
        rendered = record.getMessage()
    except Exception:
        rendered = str(record.msg)
    safe_message = _redact(rendered)
    if safe_message != rendered:
        record.msg = safe_message
        record.args = ()
    if record.exc_info:
        try:
            stack = "".join(traceback.format_exception(*record.exc_info))
            safe_stack = _redact(stack)
            if safe_stack != stack:
                record.exc_info = None
                record.exc_text = safe_stack
        except Exception:
            record.exc_info = None
            record.exc_text = "[exception details redacted]"
    if record.exc_text:
        record.exc_text = _redact(record.exc_text)
    if record.stack_info:
        record.stack_info = _redact(record.stack_info)


def protect_telegram_logs(token: str) -> None:
    """Redact this bot token from all subsequently-created Python log records."""
    clean_token = token.strip()
    if not clean_token:
        return
    global _REDACTION_FACTORY_INSTALLED
    with _REDACTION_LOCK:
        _PROTECTED_TOKENS.add(clean_token)
        if _REDACTION_FACTORY_INSTALLED:
            return
        previous_factory = logging.getLogRecordFactory()

        def redacting_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
            record = previous_factory(*args, **kwargs)
            _sanitize_log_record(record)
            return record

        logging.setLogRecordFactory(redacting_factory)
        _REDACTION_FACTORY_INSTALLED = True


@dataclass(frozen=True, slots=True)
class TelegramTimeouts:
    """HTTP phase timeouts; the read timeout allows Telegram long polling."""

    connect: float = 5.0
    read: float = 40.0
    write: float = 10.0
    pool: float = 5.0

    def as_httpx(self) -> httpx.Timeout:
        return httpx.Timeout(
            connect=self.connect,
            read=self.read,
            write=self.write,
            pool=self.pool,
        )


class TelegramError(Exception):
    """Base error with safe metadata only; Telegram descriptions are omitted."""

    category = "api_error"

    def __init__(
        self,
        method: str,
        *,
        status_code: int | None = None,
        error_code: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        self.method = method
        self.status_code = status_code
        self.error_code = error_code
        self.retry_after = retry_after
        safe_status = status_code if status_code is not None else "unknown"
        safe_code = error_code if error_code is not None else "unknown"
        super().__init__(
            f"Telegram {method} failed ({self.category}, HTTP {safe_status}, API {safe_code})"
        )


class TelegramUnauthorized(TelegramError):
    category = "unauthorized"


class TelegramForbidden(TelegramError):
    category = "forbidden"


class TelegramConflict(TelegramError):
    category = "conflict"


class TelegramRateLimited(TelegramError):
    category = "rate_limited"


class TelegramApiError(TelegramError):
    pass


class TelegramNetworkError(TelegramError):
    category = "network_error"


class TelegramDeliveryUnknown(TelegramNetworkError):
    """The connection failed after a send request may have reached Telegram."""

    category = "delivery_unknown"


class TelegramResponseError(TelegramError):
    category = "invalid_response"


class TelegramTransport:
    """Async Bot API client with bounded 429 handling and sanitized failures.

    Pass an ``httpx.AsyncClient`` with an ``httpx.MockTransport`` in tests.
    Injected clients remain owned by the caller; clients created here are
    closed by :meth:`close` or the async context manager.
    """

    def __init__(
        self,
        token: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeouts: TelegramTimeouts | None = None,
        max_429_retries: int = 2,
        max_retry_after_seconds: int = 5,
        api_base_url: str = "https://api.telegram.org",
    ) -> None:
        clean_token = token.strip()
        if not clean_token:
            raise ValueError("Telegram bot token is required")
        if max_429_retries < 0:
            raise ValueError("max_429_retries must be non-negative")
        if max_retry_after_seconds < 0:
            raise ValueError("max_retry_after_seconds must be non-negative")
        if not api_base_url.startswith("https://"):
            raise ValueError("Telegram API base URL must use HTTPS")

        protect_telegram_logs(clean_token)
        self._base_url = api_base_url.rstrip("/")
        self._token = clean_token
        self._max_429_retries = max_429_retries
        self._max_retry_after_seconds = max_retry_after_seconds
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=(timeouts or TelegramTimeouts()).as_httpx(),
            follow_redirects=False,
        )

    async def __aenter__(self) -> TelegramTransport:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client and not self._client.is_closed:
            await self._client.aclose()

    @staticmethod
    def _parse_error(method: str, status_code: int, body: Any) -> TelegramError:
        error_code: int | None = None
        retry_after: int | None = None
        if isinstance(body, dict):
            candidate_code = body.get("error_code")
            if isinstance(candidate_code, int) and not isinstance(candidate_code, bool):
                error_code = candidate_code
            parameters = body.get("parameters")
            if isinstance(parameters, dict):
                candidate_retry = parameters.get("retry_after")
                if isinstance(candidate_retry, int) and not isinstance(candidate_retry, bool):
                    retry_after = max(0, candidate_retry)

        classification_code = error_code or status_code
        error_type: type[TelegramError]
        if classification_code == 401:
            error_type = TelegramUnauthorized
        elif classification_code == 403:
            error_type = TelegramForbidden
        elif classification_code == 409:
            error_type = TelegramConflict
        elif classification_code == 429 or status_code == 429:
            error_type = TelegramRateLimited
        else:
            error_type = TelegramApiError
        return error_type(
            method,
            status_code=status_code,
            error_code=error_code,
            retry_after=retry_after,
        )

    async def call(
        self,
        method: str,
        payload: dict[str, Any],
        *,
        client: httpx.AsyncClient | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
    ) -> Any:
        """Call a Bot API method; only explicit, short 429 rejections retry."""
        if not _METHOD_RE.fullmatch(method):
            raise ValueError("Invalid Telegram method name")
        if not isinstance(payload, dict):
            raise TypeError("Telegram payload must be a dictionary")

        attempt = 0
        request_client = client if client is not None else self._client
        url = f"{self._base_url}/bot{self._token}/{method}"
        while True:
            network_error: type[TelegramError] | None = None
            response: httpx.Response | None = None
            try:
                if files:
                    data = {
                        key: json.dumps(value) if isinstance(value, (dict, list)) else str(value)
                        for key, value in payload.items()
                    }
                    response = await request_client.post(url, data=data, files=files)
                else:
                    response = await request_client.post(url, json=payload)
            except httpx.TimeoutException:
                network_error = (
                    TelegramDeliveryUnknown
                    if method.lower() in {"sendmessage", "senddocument", "sendphoto"}
                    else TelegramNetworkError
                )
            except httpx.RequestError:
                network_error = (
                    TelegramDeliveryUnknown
                    if method.lower() in {"sendmessage", "senddocument", "sendphoto"}
                    else TelegramNetworkError
                )
            if network_error is not None:
                logger.warning("Telegram transport failed method=%s", method)
                # Raise after the except block so the original HTTPX exception
                # (whose Request includes the token-bearing URL) isn't retained
                # as implicit exception context.
                raise network_error(method)
            if response is None:
                raise TelegramNetworkError(method)

            invalid_response = False
            try:
                body = response.json()
            except (ValueError, TypeError):
                body = None
                invalid_response = True
            if invalid_response:
                logger.warning(
                    "Telegram returned an invalid response method=%s status=%d",
                    method,
                    response.status_code,
                )
                raise TelegramResponseError(method, status_code=response.status_code)

            ok = isinstance(body, dict) and body.get("ok") is True
            if response.is_success and ok:
                return body.get("result")

            error = self._parse_error(method, response.status_code, body)
            if isinstance(error, TelegramRateLimited):
                retry_after = error.retry_after
                if (
                    attempt < self._max_429_retries
                    and retry_after is not None
                    and retry_after <= self._max_retry_after_seconds
                ):
                    attempt += 1
                    logger.warning(
                        "Telegram rate limited method=%s retry_after=%d attempt=%d",
                        method,
                        retry_after,
                        attempt,
                    )
                    await asyncio.sleep(retry_after)
                    continue
            logger.warning(
                "Telegram API rejected request method=%s status=%d category=%s",
                method,
                response.status_code,
                error.category,
            )
            raise error

    async def get_updates(
        self,
        *,
        offset: int | None,
        timeout_seconds: int = 25,
        limit: int = 100,
        allowed_updates: list[str] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> list[dict[str, Any]]:
        """Read long-poll updates with validated bounds."""
        if timeout_seconds < 0 or timeout_seconds > 50:
            raise ValueError("timeout_seconds must be between 0 and 50")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        payload: dict[str, Any] = {"timeout": timeout_seconds, "limit": limit}
        if offset is not None:
            payload["offset"] = offset
        if allowed_updates is not None:
            payload["allowed_updates"] = allowed_updates
        result = await self.call("getUpdates", payload, client=client)
        if not isinstance(result, list) or any(not isinstance(item, dict) for item in result):
            raise TelegramResponseError("getUpdates")
        return result

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        client: httpx.AsyncClient | None = None,
        **options: Any,
    ) -> Any:
        """Send one message without retrying ambiguous delivery failures."""
        if not isinstance(text, str) or not text:
            raise ValueError("Telegram message text must be non-empty")
        return await self.call(
            "sendMessage",
            {"chat_id": chat_id, "text": text, **options},
            client=client,
        )


__all__ = [
    "TelegramApiError",
    "TelegramConflict",
    "TelegramDeliveryUnknown",
    "TelegramError",
    "TelegramForbidden",
    "TelegramNetworkError",
    "TelegramRateLimited",
    "TelegramResponseError",
    "TelegramTimeouts",
    "TelegramTransport",
    "TelegramUnauthorized",
    "protect_telegram_logs",
]
