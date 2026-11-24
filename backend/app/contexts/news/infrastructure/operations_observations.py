"""Latest outcomes of real News discovery operations without storing requests or content."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections import defaultdict
from contextlib import closing
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from stat import S_ISREG
from threading import Lock

from app.contexts.news.infrastructure.sources import SOURCE_BY_ID
from app.core.operations_status import observed_time

logger = logging.getLogger(__name__)
WEB_PROVIDERS = ("searxng", "public_web")
_RSS_CHANNELS = ("rss_worker", "live_rss")
_STATUSES = {"ok", "partial", "failed", "timeout"}
_ERRORS = {"provider_failed", "provider_timeout", "provider_incomplete", "invalid_configuration"}
_TABLE = """
CREATE TABLE IF NOT EXISTS latest_news_observations (
    channel TEXT NOT NULL,
    provider TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    last_success_at TEXT,
    status TEXT NOT NULL,
    error_code TEXT,
    checked_count INTEGER NOT NULL,
    success_count INTEGER NOT NULL,
    PRIMARY KEY (channel, provider)
)
"""
_UPSERT = """
INSERT INTO latest_news_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(channel, provider) DO UPDATE SET
  observed_at = max(latest_news_observations.observed_at, excluded.observed_at),
  last_success_at = nullif(
    max(coalesce(latest_news_observations.last_success_at, ''),
        coalesce(excluded.last_success_at, '')), ''),
  status = CASE WHEN excluded.observed_at >= latest_news_observations.observed_at
                THEN excluded.status ELSE latest_news_observations.status END,
  error_code = CASE WHEN excluded.observed_at >= latest_news_observations.observed_at
                    THEN excluded.error_code ELSE latest_news_observations.error_code END,
  checked_count = CASE WHEN excluded.observed_at >= latest_news_observations.observed_at
                       THEN excluded.checked_count ELSE latest_news_observations.checked_count END,
  success_count = CASE WHEN excluded.observed_at >= latest_news_observations.observed_at
                       THEN excluded.success_count ELSE latest_news_observations.success_count END
"""
_batch: ContextVar[NewsObservationBatch | None] = ContextVar("news_observations", default=None)


def _path(directory: Path) -> Path:
    return directory.expanduser().absolute() / "news-source-observations.sqlite3"


class NewsObservationBatch:
    def __init__(self, directory: Path | str | None, rss_channel: str | None) -> None:
        self.directory = Path(directory) if directory is not None else None
        self.rss_channel = rss_channel
        self.events = defaultdict(list)
        self.lock = Lock()

    async def __aenter__(self):
        self.token = _batch.set(self if self.directory is not None else None)
        return self

    async def __aexit__(self, exc_type, exc, tb):
        _batch.reset(self.token)
        if self.events:
            await asyncio.to_thread(self._write)

    def _observe(self, channel: str, provider: str, status: str, error_code: str | None) -> None:
        allowed = WEB_PROVIDERS if channel == "web" else SOURCE_BY_ID
        if provider not in allowed or status not in _STATUSES:
            return
        with self.lock:
            self.events[channel, provider].append((
                datetime.now(UTC).isoformat(timespec="microseconds"), status, error_code,
            ))

    def _write(self) -> None:
        if self.directory is None:
            return
        rows = []
        with self.lock:
            for (channel, provider), events in self.events.items():
                time, _, _ = max(events, key=lambda event: event[0])
                usable = [stamp for stamp, status, _ in events if status in {"ok", "partial"}]
                issues = [(status, code) for _, status, code in events if status != "ok"]
                status = "ok"
                if issues:
                    status = "partial" if usable else (
                        "timeout" if all(status == "timeout" for status, _ in issues) else "failed"
                    )
                error = next((code for _, code in reversed(issues) if code in _ERRORS), None)
                rows.append((
                    channel, provider, time, max(usable, default=None), status, error,
                    len(events), len(usable),
                ))
        if rows:
            try:
                path = _path(self.directory)
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if path.is_symlink():
                    return
                with closing(sqlite3.connect(path, timeout=0.2)) as db, db:
                    db.execute(_TABLE)
                    db.executemany(_UPSERT, rows)
            except (OSError, sqlite3.Error) as exc:
                logger.debug("News observation unavailable (%s)", type(exc).__name__)


def observe_rss(provider: str, status: str, error_code: str | None = None) -> None:
    current = _batch.get()
    if current is not None and current.rss_channel in _RSS_CHANNELS:
        current._observe(current.rss_channel, provider, status, error_code)


def observe_web(provider: str, status: str, error_code: str | None = None) -> None:
    current = _batch.get()
    if current is not None and current.rss_channel == "live_rss":
        current._observe("web", provider, status, error_code)


def news_observation(payload=None, *, now: datetime, ttl: timedelta = timedelta(hours=1)) -> dict:
    payload = payload or {}
    when = observed_time(payload.get("observed_at"))
    previous = payload.get("status")
    if when is None or when > now or previous not in _STATUSES:
        when = previous = None
    success = observed_time(payload.get("last_success_at")) if when else None
    error = payload.get("error_code") if when else None
    checked_count, success_count = payload.get("checked_count"), payload.get("success_count")
    counts_valid = (
        when is not None and type(checked_count) is int and type(success_count) is int
        and 0 <= success_count <= checked_count <= 64
    )
    return {
        "status": previous if when and now - when <= ttl else "unknown",
        "last_status": previous,
        "observed_at": when,
        "last_success_at": success if success and when and success <= when else None,
        "error_code": error if error in _ERRORS else None,
        "checked_count": checked_count if counts_valid else None,
        "success_count": success_count if counts_valid else None,
    }


def read_news_observations(directory: Path | None) -> dict[tuple[str, str], dict]:
    if directory is None:
        return {}
    path = _path(directory)
    try:
        if not S_ISREG(path.lstat().st_mode):
            return {}
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            db.row_factory = sqlite3.Row
            return {
                (row["channel"], row["provider"]): dict(row)
                for row in db.execute(
                    "SELECT channel, provider, observed_at, last_success_at, status, error_code, "
                    "checked_count, success_count FROM latest_news_observations LIMIT 128"
                )
            }
    except (OSError, sqlite3.Error):
        return {}
