"""Persist progress of the 30-day publisher archive sweep across restarts."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime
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


async def _discover_archive(fetcher, path: Path, state: dict) -> None:
    sources = {"cafef": discover_cafef, "vnexpress": discover_vnexpress}
    discovery = state["discovery"]
    start = datetime.fromisoformat(state["window_start"])
    end = datetime.fromisoformat(state["indexed_at"])

    async def discover(source, scan):
        progress = discovery[source]
        if progress["complete"]:
            return

        def save_page(candidates, error=None):
            progress["candidates"].update({url: day.isoformat() for url, day in candidates.items()})
            if error:
                progress["errors"].append(error)
            progress["next_page"] += 1
            # The cursor and its URLs must survive termination as one write.
            _checkpoint(path, state)

        error = await scan(
            fetcher, start, end, next_page=progress["next_page"], save_page=save_page,
        )
        if error:
            progress["errors"].append(error)
        progress["complete"] = True
        _checkpoint(path, state)

    await asyncio.gather(*(discover(source, scan) for source, scan in sources.items()))
    by_source = {
        source: {url: date.fromisoformat(day) for url, day in progress["candidates"].items()}
        for source, progress in discovery.items()
    }
    state["discovered"] = {source: len(items) for source, items in by_source.items()}
    state["index_errors"] = {
        source: ",".join(sorted(set(progress["errors"])))
        for source, progress in discovery.items() if progress["errors"]
    }
    state["pending"] = order_candidates(by_source)
    del state["discovery"]
    _checkpoint(path, state)


async def refresh_archive(*, directory, artifact_root, factory, max_articles) -> dict:
    path = directory / "archive-state.json"
    state = _load_checkpoint(path)
    now = datetime.now(UTC)
    collector = LiveNewsCollector(cache_root=artifact_root, scheduled_rss=True)
    async with _BoundedSourceFetcher(
        timeout_seconds=5, max_concurrent=4, fetch_cache=collector.fetch_cache,
    ) as fetcher:
        if not state.get("pending") and "discovery" not in state:
            state = {
                "version": CHECKPOINT_VERSION,
                "indexed_at": now.isoformat(),
                "window_start": (now - WINDOW).isoformat(),
                "discovery": {
                    source: {"next_page": 1, "candidates": {}, "errors": [], "complete": False}
                    for source in ("cafef", "vnexpress")
                },
                "pending": [],
                "retry": [],
                "saved": 0,
                "already_saved": 0,
                "failed": 0,
                "rejected": 0,
            }
            _checkpoint(path, state)
        if "discovery" in state:
            await _discover_archive(fetcher, path, state)

        start = datetime.fromisoformat(state["window_start"])
        end = datetime.fromisoformat(state["indexed_at"])
        pending = state["pending"]
        known = set()
        if pending:
            with factory() as db:
                known = set(db.scalars(select(SourceDocumentRecord.canonical_url).where(
                    SourceDocumentRecord.canonical_url.in_(pending),
                    SourceDocumentRecord.published_at.between(start, end),
                )).all())
        queue = [url for url in pending if url not in known]
        batch = queue[:max_articles]
        pending_urls = set(queue)
        retry_urls = set(state["retry"])
        new_retries = set()
        saved = 0
        state["already_saved"] += len(known)
        if known:
            state["pending"] = queue
            state["retry"] = sorted(retry_urls & pending_urls)
            _checkpoint(path, state)

        downloads = {asyncio.create_task(_download(collector, fetcher, url)): url for url in batch}
        waiting = set(downloads)
        try:
            while waiting:
                completed, waiting = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                stored = []
                for task, url in downloads.items():
                    if task not in completed:
                        continue
                    result = task.result()
                    pending_urls.remove(url)
                    if isinstance(result, Exception):
                        if url in retry_urls:
                            state["failed"] += 1
                        else:
                            new_retries.add(url)
                    elif result and result.published_at and start <= result.published_at <= end:
                        stored.append(result)
                    else:
                        state["rejected"] += 1

                if stored:
                    with factory.begin() as db:
                        repo = SqlAlchemyNewsRepository(db, artifact_root=artifact_root)
                        repo.save_documents(stored)
                        newly_saved = repo.last_save_stats["new_urls"]
                    state["saved"] += newly_saved
                    saved += newly_saved
                # Commit before advancing so SQL dedup can handle an interrupted checkpoint.
                state["pending"] = [url for url in queue if url in pending_urls] + [
                    url for url in batch if url in new_retries
                ]
                state["retry"] = sorted((retry_urls & pending_urls) | new_retries)
                _checkpoint(path, state)
        finally:
            for task in waiting:
                task.cancel()
            await asyncio.gather(*downloads, return_exceptions=True)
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
