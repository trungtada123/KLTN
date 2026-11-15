"""A shared wall-clock budget for sequential AI steps within one HTTP turn."""

from contextvars import ContextVar
from time import monotonic

from app.core.config import get_settings
from app.core.gemini_pool_config import pool_requested

_deadline: ContextVar[float | None] = ContextVar("gemini_pool_deadline", default=None)


def remaining_budget(cap: float) -> float:
    deadline = _deadline.get()
    return min(cap, max(0, deadline - monotonic())) if deadline is not None else cap


class GeminiPoolBudgetMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        settings = get_settings()
        if scope["type"] != "http" or not pool_requested(settings):
            return await self.app(scope, receive, send)
        token = _deadline.set(monotonic() + settings.gemini_pool_turn_timeout_seconds)
        try:
            # Pure ASGI middleware keeps the context through streamed responses.
            return await self.app(scope, receive, send)
        finally:
            _deadline.reset(token)
