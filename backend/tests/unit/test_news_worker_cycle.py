import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace

import pytest
from app.contexts.news.domain.models import NewsDocument, content_sha256
from app.contexts.news.infrastructure.operations_observations import (
    observe_rss,
    read_news_observations,
)
from app.contexts.news.infrastructure.providers import (
    CollectionResult,
    LiveNewsCollector,
    _collection_stat,
)
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository, classify_ingestion
from app.core.config import Settings
from app.db.models import Base
from app.workers.news import (
    append_cycle,
    refresh_news,
    refresh_process,
    run_news_worker,
    worker_lock,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker


def doc(identifier="old", url="one", when=None):
    stamp = when or datetime(2026, 11, 1, tzinfo=UTC)
    text = "FPT announced a new operating plan in Vietnam. " * 5
    return NewsDocument(
        id=identifier,
        source_id="vnexpress",
        source_name="VnExpress",
        source_type="media",
        canonical_url=f"https://vnexpress.net/{url}.html",
        title="FPT update",
        text=text,
        content_hash=content_sha256(text),
        published_at=stamp,
        first_seen_at=stamp,
        ingested_at=stamp,
        available_at=stamp,
        retention="excerpt",
    )


def test_ingestion_counts_distinguish_urls_revisions_and_replays():
    old = doc()
    stats = classify_ingestion([old, old, doc("new-version"), doc("new-url", "two")], [old])
    assert stats == {"new_urls": 1, "new_versions": 1, "reused_incoming": 1, "saved_versions": 2}


def test_identical_concurrent_capture_keeps_first_committed_clock(tmp_path):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    original = doc()
    later = original.model_copy(
        update={
            "first_seen_at": original.first_seen_at + timedelta(seconds=2),
            "ingested_at": original.ingested_at + timedelta(seconds=2),
            "available_at": original.available_at + timedelta(seconds=2),
        }
    )
    with Session(engine) as db:
        repo = SqlAlchemyNewsRepository(db, artifact_root=tmp_path)
        repo.save_documents([original])
        db.commit()
        repo.save_documents([later])
        db.commit()
        saved = repo.load_documents()
        assert len(saved) == 1
        assert saved[0].ingested_at == original.ingested_at
        assert repo.last_save_stats["saved_versions"] == 0
        assert repo.last_save_stats["reused_incoming"] == 1
        with pytest.raises(ValueError, match="immutable"):
            repo.save_documents([later.model_copy(update={"title": "changed source title"})])


@pytest.mark.asyncio
async def test_collector_stats_survive_wait_for_and_do_not_mix_concurrent_calls():
    class Collector(LiveNewsCollector):
        async def _collect(self, query, existing_documents=()):
            _collection_stat("reused_cached", query)
            await asyncio.sleep(0.01)
            return [], []

    collector = Collector()
    a, b = await asyncio.gather(
        asyncio.wait_for(collector.collect(2), 1), asyncio.wait_for(collector.collect(5), 1)
    )
    assert len(a) == 2
    assert a.stats["reused_cached"] == 2
    assert b.stats["reused_cached"] == 5


@pytest.mark.asyncio
async def test_refresh_counts_reuse_and_rejected_from_collector_without_model(tmp_path):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    class Collector:
        async def collect(self, question, existing):
            observe_rss("vnexpress", "ok")
            return CollectionResult(
                [], [], {"reused_cached": 3, "rejected_articles": 2, "article_requests": 4}
            )

    result = await refresh_news(
        settings=Settings(_env_file=None, news_artifact_dir=str(tmp_path),
                          operations_status_dir=tmp_path / "operations"),
        collector=Collector(),
        factory=sessionmaker(engine),
    )
    assert result["reused_cached"] == 3
    assert result["rejected_articles"] == 2
    assert result["new_urls"] == 0
    assert result["new_versions"] == 0
    assert result["gemini_calls"] == result["search_calls"] == 0
    observed = read_news_observations(tmp_path / "operations")
    assert list(observed) == [("rss_worker", "vnexpress")]
    assert observed["rss_worker", "vnexpress"]["status"] == "ok"


@pytest.mark.asyncio
async def test_refresh_has_whole_collection_deadline(tmp_path):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    class Collector:
        async def collect(self, question, existing):
            await asyncio.sleep(2)

    settings = SimpleNamespace(
        news_enabled=True, news_artifact_dir=str(tmp_path), news_worker_cycle_timeout_seconds=0.02
    )
    with pytest.raises(TimeoutError):
        await refresh_news(settings=settings, collector=Collector(), factory=sessionmaker(engine))


@pytest.mark.asyncio
async def test_scheduled_worker_survives_failed_cycle_and_preserves_cadence(tmp_path):
    calls = []
    waits = []

    class StopTest(Exception):
        pass

    async def refresh(**kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("secret-provider-value")
        return {"status": "ok", "new_urls": 1, "warnings": []}

    async def sleeper(delay):
        waits.append(delay)
        if len(waits) == 2:
            raise StopTest

    with pytest.raises(StopTest):
        await run_news_worker(
            1800,
            settings=Settings(_env_file=None, news_worker_state_dir=tmp_path),
            refresh=refresh,
            sleeper=sleeper,
        )
    records = [json.loads(line) for line in (tmp_path / "cycles.jsonl").read_text().splitlines()]
    assert [r["status"] for r in records] == ["failed", "ok"]
    assert all(r["scheduled"] and r["interval_seconds"] == 1800 for r in records)
    assert all(1790 < wait <= 1800 for wait in waits)
    assert "secret-provider-value" not in (tmp_path / "cycles.jsonl").read_text()
    with worker_lock(tmp_path):
        pass


def test_second_worker_cannot_take_lifetime_lock(tmp_path):
    with worker_lock(tmp_path):
        with pytest.raises(RuntimeError, match="already"):
            with worker_lock(tmp_path):
                pytest.fail("second worker took lock")


def test_cycle_log_rejects_raw_warnings_keys_and_environment(tmp_path):
    append_cycle(
        tmp_path,
        {
            "status": "failed",
            "error_type": "TimeoutError",
            "warnings": ["secret"],
            "api_key": "secret",
            "env": {"KEY": "secret"},
        },
    )
    assert "secret" not in (tmp_path / "latest.json").read_text()


def test_manager_refuses_unowned_pid(tmp_path, monkeypatch):
    namespace = run_path(str(Path(__file__).resolve().parents[3] / "scripts/news-worker/manage.py"))
    owned = namespace["owned"]
    (tmp_path / "process.json").write_text(json.dumps({"pid": 23, "start_ticks": "original"}))
    monkeypatch.setitem(
        owned.__globals__,
        "identity",
        lambda pid: {"pid": pid, "start_ticks": "reused", "pgid": pid, "command": []},
    )
    with pytest.raises(RuntimeError, match="ownership"):
        owned(tmp_path)


@pytest.mark.asyncio
async def test_cycle_process_timeout_terminates_only_owned_child(tmp_path, monkeypatch):
    from app.workers import news

    created = []
    original = asyncio.create_subprocess_exec

    async def capture(*args, **kwargs):
        child = await original(*args, **kwargs)
        created.append(child)
        return child

    monkeypatch.setattr(news.asyncio, "create_subprocess_exec", capture)
    settings = Settings(
        _env_file=None,
        news_enabled=False,
        news_worker_cycle_timeout_seconds=1,
        news_artifact_dir=str(tmp_path),
    )
    with pytest.raises(TimeoutError):
        await refresh_process(
            settings, command=[sys.executable, "-c", "import time;time.sleep(20)"]
        )
    assert len(created) == 1
    assert created[0].returncode is not None


@pytest.mark.asyncio
async def test_default_cycle_child_protocol_disabled_has_no_provider_calls(tmp_path):
    result = await refresh_process(
        Settings(
            _env_file=None,
            news_enabled=False,
            news_artifact_dir=str(tmp_path),
            news_worker_cycle_timeout_seconds=15,
        )
    )
    assert result == {"status": "disabled", "ingested_count": 0, "warnings": []}
