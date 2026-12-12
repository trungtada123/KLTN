"""Per-collection search telemetry. No snippets, provider messages, or raw URLs."""

from __future__ import annotations

import asyncio
import time
from contextlib import contextmanager
from contextvars import ContextVar

import httpx
from app.contexts.news.infrastructure.search_requests import safe_expression

_SEARCH_TRACE: ContextVar[dict | None] = ContextVar("news_search_trace", default=None)
_ENGINES = {
    "bing news",
    "bing",
    "duckduckgo",
    "duckduckgo news",
    "google",
    "google news",
    "brave",
    "brave.news",
    "mojeek news",
    "qwant news",
}


@contextmanager
def trace_search():
    trace = {"queries": [], "searxng_called": False, "requests": []}
    token = _SEARCH_TRACE.set(trace)
    try:
        yield trace
    finally:
        _SEARCH_TRACE.reset(token)


def record_queries(queries):
    if (trace := _SEARCH_TRACE.get()) is not None:
        trace["queries"] = [clean for q in queries if (clean := safe_expression(q))]


@contextmanager
def trace_request(provider: str, query: str, domains: list[str]):
    """Only operator-registered domains and sanitized terms are included."""
    started = time.monotonic()
    entry = {
        "provider": provider,
        "domains": domains,
        "query": safe_expression(query),
        "status": "failed",
    }
    if (trace := _SEARCH_TRACE.get()) is not None:
        if provider == "searxng":
            trace["searxng_called"] = True
        trace["requests"].append(entry)
    try:
        yield entry
    except (asyncio.CancelledError, httpx.TimeoutException, TimeoutError):
        entry["status"] = "timeout"
        raise
    finally:
        entry["elapsed_ms"] = round((time.monotonic() - started) * 1000)


def _failure_reason(error: str) -> str:
    for phrase, code in (
        ("captcha", "captcha"),
        ("access denied", "denied"),
        ("too many", "rate_limit"),
        ("rate limit", "rate_limit"),
        ("timeout", "timeout"),
        ("parsing", "parse_error"),
        ("suspended", "suspended"),
    ):
        if phrase in error.casefold():
            return code
    return "unavailable"


def record_searx_response(entry: dict, raw: list, allowed: int, errors) -> None:
    engines = set()
    for result in raw:
        if isinstance(result, dict):
            names = result.get("engines")
            for name in names if isinstance(names, list) else [result.get("engine")]:
                if isinstance(name, str) and name in _ENGINES:
                    engines.add(name)
    failures = {}
    if isinstance(errors, list):
        for error in errors[:16]:
            if isinstance(error, list) and len(error) >= 2 and isinstance(error[0], str):
                name = error[0] if error[0] in _ENGINES else "other"
                failures[name] = _failure_reason(str(error[1]))
            else:
                failures["other"] = "invalid_metadata"
    else:
        failures["other"] = "invalid_metadata"
    status = "ok" if allowed else ("filtered" if raw else "empty")
    if failures:
        status = "partial" if allowed else "failed"
    entry.update(
        status=status,
        raw_urls=len(raw),
        allowed_urls=allowed,
        engines_with_hits=sorted(engines),
        unresponsive_engines=failures,
    )
