"""Channel security boundaries; secrets are never accepted as analysis inputs."""

from __future__ import annotations

import logging
import re
from hmac import digest

_BOT_TOKEN = re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{20,}\b")
_SECRET_FIELD = re.compile(
    r"(?:api[ _-]?(?:key|secret)|private[ _-]?key|consumer[ _-]?secret|"
    r"bot[ _-]?token|access[ _-]?token|refresh[ _-]?token|TELEGRAM_BOT_TOKEN|"
    r"password|passwd|passphrase|mật khẩu)"
    r"\s*(?:[:=]|is\b|là\b)\s*\S+",
    re.IGNORECASE,
)


def contains_credentials(text: str) -> bool:
    return bool(
        _BOT_TOKEN.search(text)
        or _SECRET_FIELD.search(text)
        or "-----BEGIN " in text
        or re.search(r"\bauthorization\s*:\s*(?:bearer|basic)\s+\S+", text, re.IGNORECASE)
        or re.search(r"\b(?:otp|totp)\b\s*[:=]?\s*\d{4,8}\b", text, re.IGNORECASE)
        or re.fullmatch(r"\s*(?:otp\s*[:=]?\s*)?\d{6}\s*", text, re.IGNORECASE)
    )


def valid_bot_token(token: str) -> bool:
    return bool(re.fullmatch(r"\d{6,}:[A-Za-z0-9_-]{20,}", token.strip()))


def portfolio_service_key(token: str) -> str:
    return digest(token.strip().encode(), b"astrofi:telegram-portfolio:v1", "sha256").hex()


class TelegramLogRedactor(logging.Filter):
    """Scrub token-bearing HTTP URLs even when HTTPX INFO logging is enabled."""

    def __init__(self, token: str) -> None:
        super().__init__()
        self._token = token

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if self._token:
            message = message.replace(self._token, "[REDACTED]")
        message = _BOT_TOKEN.sub("[REDACTED]", message)
        record.msg, record.args = message, ()
        # HTTP client exception tracebacks may contain an unsanitized request URL.
        if "api.telegram.org" in message:
            record.exc_info, record.exc_text, record.stack_info = None, None, None
        return True


def protect_telegram_logs(token: str) -> None:
    redactor = TelegramLogRedactor(token)
    for handler in logging.getLogger().handlers:
        for previous in tuple(handler.filters):
            if isinstance(previous, TelegramLogRedactor):
                handler.removeFilter(previous)
        handler.addFilter(redactor)
    for name in ("httpx", "httpcore", "app.integrations.telegram_bot"):
        logger = logging.getLogger(name)
        for previous in tuple(logger.filters):
            if isinstance(previous, TelegramLogRedactor):
                logger.removeFilter(previous)
        logger.addFilter(redactor)
