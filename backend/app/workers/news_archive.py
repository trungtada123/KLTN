"""Persist progress of the 30-day publisher archive sweep across restarts."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import select

from app.contexts.news.infrastructure.models import SourceDocumentRecord
from app.contexts.news.infrastructure.providers import (
    DiscoveryResult,
    LiveNewsCollector,
    NewsProviderError,
    _BoundedSourceFetcher,
)
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.contexts.news.infrastructure.rolling_archive import (
    WINDOW,
    discover_cafef,
    discover_vnexpress,
    order_candidates,
)
from app.contexts.news.infrastructure.sources import source_for_url

CONTINUE_SECONDS = 5
RETRY_SECONDS = 15 * 60
SWEEP_INTERVAL_SECONDS = 6 * 60 * 60
CHECKPOINT_VERSION = 2


def _checkpoint(path: Path, state: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state), encoding="utf-8")
    temporary.replace(path)


def _load_checkpoint(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if state.get("version") == CHECKPOINT_VERSION:
            age = datetime.now(UTC) - datetime.fromisoformat(state["indexed_at"])
            if age < WINDOW:
                return state
    except (FileNotFoundError, ValueError, AttributeError, KeyError, TypeError):
        pass
    return {}


async def _download(collector, fetcher, url):
    try:
        source = source_for_url(url)
        return await collector._download_candidate(
            fetcher, DiscoveryResult(source.id, url, ""), (), store_artifact=False
        )
    except (httpx.HTTPError, NewsProviderError, ValueError) as error:
        return error


async def refresh_archive(*, directory, artifact_root, factory, max_articles) -> dict:
    path = directory / "archive-state.json"
    state = _load_checkpoint(path)
    now = datetime.now(UTC)
    start = now - WINDOW
    collector = LiveNewsCollector(cache_root=artifact_root, scheduled_rss=True)
    async with _BoundedSourceFetcher(
        timeout_seconds=5, max_concurrent=4, fetch_cache=collector.fetch_cache,
    ) as fetcher:
        if not state.get("pending"):
            results = await asyncio.gather(
                discover_cafef(fetcher, start, now),
                discover_vnexpress(fetcher, start, now),
            )
            by_source = {source: result[0] for source, result in zip(
                ("cafef", "vnexpress"), results, strict=True,
            )}
            state = {
                "version": CHECKPOINT_VERSION,
                "indexed_at": now.isoformat(),
                "window_start": start.isoformat(),
                "discovered": {source: len(items) for source, items in by_source.items()},
                "index_errors": {source: result[1] for source, result in zip(
                    by_source, results, strict=True,
                ) if result[1]},
                "pending": order_candidates(by_source),
                "retry": [],
                "saved": 0,
                "already_saved": 0,
                "failed": 0,
                "rejected": 0,
            }
            _checkpoint(path, state)

        pending = state["pending"]
        known = set()
        if pending:
            with factory() as db:
                known = set(db.scalars(select(SourceDocumentRecord.canonical_url).where(
                    SourceDocumentRecord.canonical_url.in_(pending),
                    SourceDocumentRecord.published_at.between(start, now),
                )).all())
        queue = [url for url in pending if url not in known]
        batch, remaining = queue[:max_articles], queue[max_articles:]
        results = await asyncio.gather(*(_download(collector, fetcher, url) for url in batch))

    stored, retry = [], []
    failed = rejected = 0
    retry_urls = set(state["retry"])
    for url, result in zip(batch, results, strict=True):
        if isinstance(result, Exception):
            if url in retry_urls:
                failed += 1
            else:
                retry.append(url)
        elif result and result.published_at and start <= result.published_at <= datetime.now(UTC):
            stored.append(result)
        else:
            rejected += 1

    saved = 0
    if stored:
        with factory.begin() as db:
            repo = SqlAlchemyNewsRepository(db, artifact_root=artifact_root)
            repo.save_documents(stored)
            saved = repo.last_save_stats["new_urls"]
    # Advance only after commit. If interrupted after commit, SQL dedup handles replay.
    state["pending"] = remaining + retry
    state["retry"] = sorted((retry_urls & set(remaining)) | set(retry))
    state["saved"] += saved
    state["already_saved"] += len(known)
    state["failed"] += failed
    state["rejected"] += rejected
    _checkpoint(path, state)
    incomplete = bool(state["index_errors"] or state["failed"])
    return {
        "status": "in_progress" if state["pending"] else ("partial" if incomplete else "ok"),
        "indexed_at": state["indexed_at"],
        "window_start": state["window_start"],
        "discovered": state["discovered"],
        "index_errors": state["index_errors"],
        "pending": len(state["pending"]),
        "failed": state["failed"],
        "rejected": state["rejected"],
        "saved_this_pass": saved,
        "saved": state["saved"],
        "already_saved": state["already_saved"],
        "next_pass_seconds": (
            CONTINUE_SECONDS if state["pending"] else
            RETRY_SECONDS if incomplete else SWEEP_INTERVAL_SECONDS
        ),
    }
