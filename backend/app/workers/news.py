"""Bounded news ingestion from publisher RSS and public business archives."""

import asyncio
import errno
import json
import os
import signal
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from app.contexts.news.infrastructure.operations_observations import NewsObservationBatch
from app.contexts.news.infrastructure.providers import LiveNewsCollector
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.contexts.news.infrastructure.worker_control import (
    POLL_SECONDS,
    NewsWorkerControl,
    WorkerLeaseHeld,
)
from app.core.config import get_settings
from app.workers.news_archive import CONTINUE_SECONDS, RETRY_SECONDS, refresh_archive


def state_directory(settings) -> Path:
    path = Path(settings.news_worker_state_dir).expanduser()
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[3] / path
    path = path.absolute()
    if path.is_symlink():
        raise ValueError("Worker state must be a local directory")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _warning_codes(warnings):
    codes = set()
    for warning in warnings:
        folded = str(warning).lower()
        if "publication date" in folded:
            codes.add("publication_date_unknown")
        elif "failed" in folded or "stopped" in folded:
            codes.add("provider_failed")
        elif "time" in folded and ("budget" in folded or "exceeded" in folded):
            codes.add("provider_timeout")
        elif "no relevant" in folded:
            codes.add("no_relevant_discoveries")
        elif "no permitted" in folded:
            codes.add("no_retained_article_text")
        else:
            codes.add("collection_limit")
    return sorted(codes)


def _worker_engine(settings):
    connect_args = (
        {"connect_timeout": 5, "options": "-c statement_timeout=10000 -c lock_timeout=5000"}
        if settings.database_url.startswith("postgresql")
        else {}
    )
    return create_engine(settings.database_url, pool_pre_ping=True, connect_args=connect_args)


def _artifact_root(settings) -> Path:
    path = Path(settings.news_artifact_dir)
    return path if path.is_absolute() else Path(__file__).resolve().parents[3] / path


async def refresh_news(*, settings=None, factory=None, collector=None) -> dict:
    settings = settings or get_settings()
    if not settings.news_enabled:
        return {"status": "disabled", "ingested_count": 0, "warnings": []}
    engine = None
    if factory is None:
        engine = _worker_engine(settings)
        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    path = _artifact_root(settings)
    # No search or LLM is called by a scheduled cycle.
    collector = collector or LiveNewsCollector(
        searxng_url="",
        max_articles=settings.news_worker_max_articles,
        timeout_seconds=min(
            settings.news_timeout_seconds, settings.news_worker_cycle_timeout_seconds
        ),
        cache_root=path,
        scheduled_rss=True,
    )
    try:
        with factory() as db:
            repo = SqlAlchemyNewsRepository(db, artifact_root=path)
            existing = repo.load_documents()
            async with NewsObservationBatch(
                getattr(settings, "operations_status_dir", None), "rss_worker"
            ):
                collected = await asyncio.wait_for(
                    collector.collect(
                        "Tin tức chứng khoán doanh nghiệp ngân hàng và kinh tế Việt Nam", existing
                    ),
                    timeout=settings.news_worker_cycle_timeout_seconds,
                )
            documents, warnings = collected
            stats = dict(getattr(collected, "stats", {}))
            repo.save_documents(documents)
            snapshot = repo.freeze_snapshot(datetime.now(UTC))
            db.commit()
            return {
                "status": "partial" if warnings else "ok",
                "ingested_count": repo.last_save_stats["saved_versions"],
                "dataset_snapshot_id": snapshot,
                "warnings": warnings,
                **repo.last_save_stats,
                "reused_cached": stats.get("reused_cached", 0),
                "rejected_articles": stats.get("rejected_articles", 0),
                "provider_events": {
                    key: value for key, value in stats.items()
                    if key.startswith(("feed_error_", "feed_retry_", "feed_deferred_", "article_error_",
                                       "missing_", "skip_missing_"))
                },
                "article_requests": stats.get("article_requests", 0),
                "article_failures": stats.get("article_failures", 0),
                "discovery_failures": stats.get("discovery_failures", 0),
                "discovered_candidates": stats.get("discovered_candidates", 0),
                "eligible_candidates": stats.get("eligible_candidates", 0),
                "gemini_calls": 0,
                "search_calls": 0,
            }
    finally:
        if engine is not None:
            engine.dispose()


async def refresh_process(settings, *, command=None, archive=False) -> dict:
    """Bound the entire cycle, including synchronous SQL and parser work."""
    payload = {
        name: getattr(settings, name)
        for name in (
            "news_enabled",
            "database_url",
            "news_artifact_dir",
            "news_timeout_seconds",
            "news_worker_max_articles",
            "news_worker_cycle_timeout_seconds",
        )
    }
    operations_dir = getattr(settings, "operations_status_dir", None)
    payload["operations_status_dir"] = str(operations_dir) if operations_dir is not None else None
    if archive:
        payload["news_worker_state_dir"] = str(state_directory(settings))
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    process = await asyncio.create_subprocess_exec(
        *(command or [
            sys.executable, "-B", "-m", "app.workers.news", "_archive" if archive else "_cycle",
        ]),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=environment,
    )
    try:
        output, _ = await asyncio.wait_for(
            process.communicate(json.dumps(payload).encode()),
            timeout=settings.news_worker_cycle_timeout_seconds,
        )
        if process.returncode != 0 or len(output) > 1024 * 1024:
            raise RuntimeError("RSS cycle subprocess failed")
        result = json.loads(output)
        if not isinstance(result, dict):
            raise ValueError("RSS cycle returned an invalid result")
        return result
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 3)
            except TimeoutError:
                process.kill()
                await asyncio.wait_for(process.wait(), 2)


def append_cycle(directory: Path, record: dict) -> None:
    """Only explicit public operational fields reach durable logs."""
    allowed = {
        "event",
        "cycle_id",
        "started_at",
        "completed_at",
        "elapsed_seconds",
        "status",
        "error_type",
        "next_due_at",
        "interval_seconds",
        "dataset_snapshot_id",
        "ingested_count",
        "new_urls",
        "new_versions",
        "reused_incoming",
        "saved_versions",
        "reused_cached",
        "rejected_articles",
        "provider_events",
        "article_requests",
        "article_failures",
        "discovery_failures",
        "discovered_candidates",
        "eligible_candidates",
        "gemini_calls",
        "search_calls",
        "warning_codes",
        "warning_count",
        "scheduled",
        "request_id",
        "pid",
    }
    payload = {name: value for name, value in record.items() if name in allowed}
    line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    fd = os.open(directory / "cycles.jsonl", os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
    with os.fdopen(fd, "ab") as stream:
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())
    temporary = directory / "latest.tmp"
    with os.fdopen(
        os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "wb"
    ) as stream:
        stream.write(line)
    temporary.replace(directory / "latest.json")
    print(line.decode().strip(), flush=True)


async def _archive_pass(settings, directory: Path) -> dict:
    started = monotonic()
    try:
        receipt = await refresh_process(settings, archive=True)
    except Exception as error:  # A failed backfill does not stop periodic RSS.
        receipt = {
            "status": "failed",
            "error_type": type(error).__name__,
            "next_pass_seconds": RETRY_SECONDS,
        }
    receipt.update(
        event="archive_pass_completed",
        completed_at=datetime.now(UTC).isoformat(),
        elapsed_seconds=round(monotonic() - started, 3),
    )
    line = json.dumps(receipt, ensure_ascii=False, separators=(",", ":"))
    temporary = directory / "archive-latest.tmp"
    temporary.write_text(line + "\n", encoding="utf-8")
    temporary.replace(directory / "archive-latest.json")
    print(line, flush=True)
    return receipt


@contextmanager
def worker_lock(directory: Path):
    path = directory / "worker.lock"
    if path.is_symlink():
        raise ValueError("Worker lock must not be a symlink")
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno != errno.EACCES:
                    raise
                raise RuntimeError("An RSS worker is already running") from None
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            return

        import fcntl

        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("An RSS worker is already running") from None
        yield


async def run_news_worker(
    interval_seconds: int = 1800,
    *,
    once: bool = False,
    settings=None,
    refresh=None,
    sleeper=asyncio.sleep,
) -> None:
    settings = settings or get_settings()
    directory = state_directory(settings)
    with worker_lock(directory):
        engine = (
            _worker_engine(settings) if not once and refresh is None and settings.news_enabled
            else None
        )
        control = (
            NewsWorkerControl(
                sessionmaker(engine), interval_seconds, settings.news_worker_cycle_timeout_seconds
            )
            if engine is not None
            else None
        )
        started = directory / "started.json"

        def mark_ready():
            temporary = directory / "started.tmp"
            with os.fdopen(
                os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w"
            ) as stream:
                json.dump({"pid": os.getpid(), "started_at": datetime.now(UTC).isoformat()}, stream)
            temporary.replace(started)

        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        stopping = False
        handle_termination = control is not None and sys.platform == "linux" and task is not None

        def stop_owned_worker():
            nonlocal stopping
            stopping = True
            if task is not None:
                task.cancel()

        if handle_termination:
            loop.add_signal_handler(signal.SIGTERM, stop_owned_worker)
        try:
            await _run_news_worker(
                interval_seconds, once=once, settings=settings, refresh=refresh, sleeper=sleeper,
                control=control, on_ready=mark_ready,
            )
        except asyncio.CancelledError:
            if not stopping:
                raise
        finally:
            if handle_termination:
                loop.remove_signal_handler(signal.SIGTERM)
            if engine is not None and control is not None:
                try:
                    await asyncio.to_thread(control.stop)
                except SQLAlchemyError:
                    # An ungraceful stop is detected when the shared lease expires.
                    pass
                finally:
                    engine.dispose()


async def _control_transaction(method, *args):
    reported = False
    lease_deadline = None
    while True:
        try:
            return await asyncio.to_thread(method, *args)
        except WorkerLeaseHeld as error:
            if lease_deadline is None:
                lease_deadline = monotonic() + error.seconds_remaining + POLL_SECONDS
            remaining = lease_deadline - monotonic()
            if remaining <= 0:
                raise
            await asyncio.sleep(min(POLL_SECONDS, remaining))
        except SQLAlchemyError as error:
            if not reported:
                print(json.dumps({
                    "event": "rss_control_unavailable", "error_type": type(error).__name__,
                }), flush=True)
                reported = True
            await asyncio.sleep(POLL_SECONDS)


async def _run_news_worker(
    interval_seconds: int = 1800,
    *,
    once: bool = False,
    settings=None,
    refresh=None,
    sleeper=asyncio.sleep,
    control=None,
    on_ready=None,
) -> None:
    settings = settings or get_settings()
    if not 60 <= interval_seconds <= 86400:
        raise ValueError("News interval must be between 60 seconds and one day")
    directory = state_directory(settings)
    worker_started_at = datetime.now(UTC)
    next_scheduled = monotonic()
    archive_enabled = refresh is None and getattr(settings, "news_worker_archive_enabled", False)
    next_archive = next_scheduled if archive_enabled else float("inf")
    refresh = refresh or refresh_process
    while True:
        cycle = None
        if control is not None:
            remaining = next_scheduled - monotonic()
            if monotonic() >= next_archive and remaining > 0:
                cycle = await _control_transaction(control.tick, remaining, True)
            else:
                cycle = await _control_transaction(control.tick, remaining)
        if on_ready is not None:
            on_ready()
            on_ready = None
        if cycle is not None and cycle.archive:
            receipt = await _archive_pass(settings, directory)
            delay = receipt["next_pass_seconds"]
            indexed_at = receipt.get("indexed_at")
            if (
                receipt["status"] in {"ok", "partial"}
                and indexed_at
                and datetime.fromisoformat(indexed_at) < worker_started_at
            ):
                # Once the old queue drains, scan up to the new startup horizon.
                delay = CONTINUE_SECONDS
            next_archive = monotonic() + delay
            await _control_transaction(control.finish, receipt["status"])
            continue
        if control is not None and cycle is None:
            await sleeper(min(POLL_SECONDS, max(0, next_scheduled - monotonic())))
            continue
        started = datetime.now(UTC)
        started_clock = monotonic()
        scheduled = cycle.scheduled if cycle is not None else not once
        if scheduled:
            next_scheduled = started_clock + interval_seconds
        record = {
            "event": "cycle_completed",
            "cycle_id": uuid4().hex,
            "started_at": started.isoformat(),
            "interval_seconds": interval_seconds,
            "scheduled": scheduled,
            "pid": os.getpid(),
            "gemini_calls": 0,
            "search_calls": 0,
        }
        if cycle is not None and cycle.request_id:
            record["request_id"] = cycle.request_id
        try:
            result = await refresh(settings=settings)
            record.update(result)
            warnings = result.get("warnings", [])
            record.update(warning_count=len(warnings), warning_codes=_warning_codes(warnings))
        except Exception as error:  # noqa: BLE001 -- one failure must not kill periodic refresh
            record.update(
                status="failed",
                error_type=type(error).__name__,
                warning_count=1,
                warning_codes=["cycle_failed"],
            )
        completed = datetime.now(UTC)
        record.update(
            completed_at=completed.isoformat(),
            elapsed_seconds=round(monotonic() - started_clock, 3),
        )
        if not once:
            record["next_due_at"] = datetime.fromtimestamp(
                started.timestamp() + max(0, next_scheduled - started_clock), UTC
            ).isoformat()
        append_cycle(directory, record)
        if control is not None:
            await _control_transaction(control.finish, record.get("status", "failed"))
            continue
        if once:
            return
        await sleeper(max(0, next_scheduled - monotonic()))


async def _archive_cycle(settings):
    engine = _worker_engine(settings)
    try:
        return await refresh_archive(
            directory=state_directory(settings),
            artifact_root=_artifact_root(settings),
            factory=sessionmaker(engine, autoflush=False, expire_on_commit=False),
            max_articles=settings.news_worker_max_articles,
        )
    finally:
        engine.dispose()


def cycle_main(*, archive=False):
    """Private cycle subprocess protocol; credentials arrive only over stdin."""
    from contextlib import redirect_stdout

    from app.core.config import Settings

    try:
        raw = sys.stdin.buffer.read(64 * 1024 + 1)
        if len(raw) > 64 * 1024:
            raise ValueError("Cycle configuration exceeds its bound")
        values = json.loads(raw)
        current = Settings(_env_file=None, **values)
        with redirect_stdout(sys.stderr):
            result = asyncio.run(
                _archive_cycle(current) if archive else refresh_news(settings=current)
            )
        print(json.dumps(result, ensure_ascii=False), flush=True)
    except Exception as error:  # noqa: BLE001 -- no database/provider details on stdout
        print(
            json.dumps(
                {
                    "status": "failed",
                    "error_type": type(error).__name__,
                    "warnings": ["RSS cycle subprocess failed."],
                }
            ),
            flush=True,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    if sys.argv[1:] not in (["_cycle"], ["_archive"]):
        raise SystemExit("Use python -m app.workers --news or the news-worker launcher")
    cycle_main(archive=sys.argv[1] == "_archive")
