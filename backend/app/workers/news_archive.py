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
    ArticleUnavailable,
    DiscoveryResult,
    PublisherCooldown,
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
    counts = state.setdefault("discovered", {})
    for source, items in by_source.items():
        counts[source] = counts.get(source, 0) + len(items)
    state["index_errors"] = {
        source: ",".join(sorted(set(progress["errors"])))
        for source, progress in discovery.items() if progress["errors"]
    }
    state["pending"] = order_candidates(by_source)
    # VnExpress pagination stops at the first network error. Retry that page,
    # keeping already processed pages and other publishers out of the next scan.
    vn = discovery["vnexpress"]
    attempts = state.get("index_retries", 0)
    if attempts < 2 and state["index_errors"].get("vnexpress") in {
        "ReadTimeout", "ConnectTimeout", "ConnectError", "RemoteProtocolError", "PublisherCooldown",
    }:
        state["index_retries"] = attempts + 1
        for progress in discovery.values():
            progress["candidates"] = {}
        vn.update(complete=False, errors=[])
        state["resume_index"] = discovery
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
        # Bulk scans share the publisher's quota with RSS and interactive requests.
        fetcher.request_interval = 1.5
        if not state.get("pending") and "resume_index" in state:
            state["discovery"] = state.pop("resume_index")
            _checkpoint(path, state)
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
        # Keep paused publishers in the checkpoint without blocking the other feeds.
        paused = state.setdefault("paused_until", {})
        events = state.setdefault("provider_events", {})

        def ready(url):
            source = source_for_url(url).id
            return source not in paused or datetime.fromisoformat(paused[source]) <= now

        # Discovery and article downloads share a subprocess deadline. Persist
        # the queue first and start downloads in the next pass after a long scan.
        if (datetime.now(UTC) - now).total_seconds() > 20:
            batch = []
        else:
            batch = [url for url in queue if ready(url)][:max_articles]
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
                    if isinstance(result, Exception):
                        source = source_for_url(url).id
                        event = f"{source}_{type(result).__name__}"
                        events[event] = events.get(event, 0) + 1
                        if isinstance(result, PublisherCooldown):
                            # No usable HTTP attempt. Preserve the URL and retry budget.
                            retry_at = fetcher._publisher_retry_at(source)
                            if retry_at:
                                paused[source] = retry_at.isoformat()
                            continue
                    pending_urls.remove(url)
                    if isinstance(result, ArticleUnavailable):
                        state["rejected"] += 1
                    elif isinstance(result, Exception):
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
    next_delay = CONTINUE_SECONDS
    if state["pending"] and not any(ready(url) for url in state["pending"]):
        resume = min(datetime.fromisoformat(paused[source_for_url(url).id])
                     for url in state["pending"])
        next_delay = max(CONTINUE_SECONDS, int((resume - datetime.now(UTC)).total_seconds()) + 1)
    incomplete = bool(state["index_errors"] or state["failed"])
    if not state["pending"]:
        next_delay = RETRY_SECONDS if incomplete else SWEEP_INTERVAL_SECONDS
        if not state["failed"] and state["index_errors"]:
            # Avoid rescanning a blocked publisher before Retry-After expires.
            waits = []
            for source, error in state["index_errors"].items():
                if error != "PublisherCooldown":
                    waits.append(RETRY_SECONDS)
                    continue
                until = fetcher._publisher_retry_at(source)
                waits.append(int((until - datetime.now(UTC)).total_seconds()) + 1
                             if until else RETRY_SECONDS)
            next_delay = max(CONTINUE_SECONDS, min(waits))
    resume_index = state.get("resume_index")
    if resume_index and not state["pending"] and state["index_errors"]["vnexpress"] != "PublisherCooldown":
        next_delay = 30 * state["index_retries"]
    return {
        "status": "in_progress" if state["pending"] or resume_index else ("partial" if incomplete else "ok"),
        "resume_page": resume_index["vnexpress"]["next_page"] if resume_index else None,
        "indexed_at": state["indexed_at"],
        "window_start": state["window_start"],
        "discovered": state["discovered"],
        "index_errors": state["index_errors"],
        "pending": len(state["pending"]),
        "provider_events": events,
        "deferred": sum(not ready(url) for url in state["pending"]),
        "failed": state["failed"],
        "rejected": state["rejected"],
        "saved_this_pass": saved,
        "saved": state["saved"],
        "already_saved": state["already_saved"],
        "next_pass_seconds": next_delay,
    }
