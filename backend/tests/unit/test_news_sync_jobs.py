from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.models import NewsSyncRecord
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.contexts.news.infrastructure.sync_jobs import LeaseLost, SyncJobs
from app.db.models import Base
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

WHEN = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    yield sessionmaker(engine)
    engine.dispose()


def _save(factory, revision="v1"):
    document = NewsDocument(
        id=revision,
        source_id="cafef",
        source_name="CafeF",
        source_type="media",
        canonical_url="https://cafef.vn/fpt-plan.chn",
        title="Kế hoạch của FPT",
        text=f"FPT công bố kế hoạch mới {revision}",
        retention="excerpt",
        first_seen_at=WHEN,
        available_at=WHEN,
        published_at=WHEN,
        ingested_at=WHEN,
        tickers=["FPT"],
    )
    with factory.begin() as db:
        SqlAlchemyNewsRepository(db).save_documents([document])


def test_each_revision_is_durable_and_independent_of_the_active_model(db):
    jobs = SyncJobs(db, "v1")
    assert jobs.backfill() == 0 and jobs.claim() is None
    assert not any(jobs.status().values())
    _save(db)
    _save(db)
    _save(db, "v2")
    assert jobs.status()["pending"] == 2
    assert jobs.backfill(limit=1) == jobs.backfill(limit=1) == 1
    assert jobs.backfill() == 0
    item = jobs.claim()
    assert item.document_id == "v1"
    assert item.source.ingested_at == WHEN
    assert item.annotations["tickers"] == ["FPT"]
    assert item.source.retention == "excerpt"
    with pytest.raises(ValueError, match="object"):
        jobs.complete(item, 2)
    jobs.mark_stored(item, "a/b")
    with pytest.raises(ValueError, match="chunk"):
        jobs.complete(item, 0)
    jobs.complete(item, 2)
    assert jobs.status() == {
        "articles": 1,
        "versions": 2,
        "object_ready": 1,
        "complete": 1,
        "pending": 1,
        "retry": 0,
        "chunks": 2,
        "leased": 0,
    }
    assert jobs.claim().document_id == "v2"
    assert jobs.claim() is None
    newer = SyncJobs(db, "v2")
    assert newer.backfill() == 2
    assert newer.claim().document_id == "v1"
    assert jobs.status()["complete"] == 1
    with db() as session:
        assert len(SqlAlchemyNewsRepository(session).load_documents()) == 2


def test_reclaim_after_crash_stale_ack_cannot_change_the_new_attempt(db):
    _save(db)
    now = WHEN
    jobs = SyncJobs(db, "v1", clock=lambda: now)
    jobs.backfill()
    first = jobs.claim(lease_seconds=10)
    jobs.mark_stored(first, "object-key")
    assert jobs.status()["leased"] == 1
    now += timedelta(seconds=10)
    resumed = SyncJobs(db, "v1", clock=lambda: now)
    second = resumed.claim()
    assert first.token != second.token and second.object_key == "object-key"
    with pytest.raises(LeaseLost):
        jobs.mark_stored(first, "wrong")
    with pytest.raises(LeaseLost):
        jobs.complete(first, 5)
    jobs.fail(first, RuntimeError("old worker"))
    resumed.complete(second, 2)
    assert resumed.status()["chunks"] == 2


def test_failed_update_retries_after_backoff_without_blocking_other_revisions(db):
    _save(db)
    _save(db, "v2")
    now = WHEN
    jobs = SyncJobs(db, "v1", clock=lambda: now)
    jobs.backfill()
    first = jobs.claim()
    jobs.mark_stored(first, "object-key")
    jobs.fail(first, RuntimeError("never store this private detail"))
    assert jobs.status()["retry"] == 1
    other = jobs.claim()
    assert other.document_id == "v2"
    jobs.mark_stored(other, "object-key2")
    jobs.complete(other, 1)
    assert jobs.claim() is None
    now += timedelta(seconds=5)
    retry = jobs.claim()
    assert retry.object_key == "object-key"
    with db() as session:
        assert session.get(NewsSyncRecord, ("v1", "v1")).last_error == "RuntimeError"
    jobs.complete(retry, 2)
    assert jobs.status()["chunks"] == 3
    assert jobs.backfill() == 0


def test_audit_rechecks_old_versions_after_new_documents_are_served(db):
    _save(db)
    now = WHEN
    jobs = SyncJobs(db, "v1", clock=lambda: now)
    jobs.backfill()
    item = jobs.claim()
    jobs.mark_stored(item, "object-key")
    jobs.complete(item, 7)
    assert jobs.claim() is None
    now += timedelta(days=1)
    assert jobs.claim(audit_after_seconds=None) is None
    _save(db, "v2")
    assert jobs.backfill() == 1
    assert jobs.claim().document_id == "v2"
    check = jobs.claim()
    assert check.document_id == "v1" and check.indexed_at == WHEN
    assert check.chunk_count == 7
    jobs.complete(check, 7)
    assert jobs.claim() is None
    with db() as session:
        row = session.get(NewsSyncRecord, ("v1", "v1"))
        assert row.indexed_at != row.verified_at


@pytest.mark.parametrize("failed_stage", ["objects", "vectors"])
def test_batch_isolates_failure_and_restarts_from_database(db, failed_stage):
    from threading import Event
    from unittest.mock import Mock

    from scripts.news_sync import run_batch

    now = WHEN
    jobs = SyncJobs(db, "m1", clock=lambda: now)
    store, vectors = Mock(), Mock()
    store.ensure.side_effect = lambda item: "raw/" + item.document_id
    vectors.sync.return_value = 2
    if failed_stage == "objects":
        store.ensure_bucket.side_effect = [OSError(), None, None]
    else:
        vectors.ensure_collection.side_effect = [OSError(), None, None]
    _save(db)
    _save(db, "v2")
    assert run_batch(jobs, store, vectors, Event(), batch=4, audit=60) == 2
    assert jobs.status()["complete"] == jobs.status()["retry"] == 1
    assert jobs.status()["object_ready"] == (1 if failed_stage == "objects" else 2)
    with db() as session:
        assert len(SqlAlchemyNewsRepository(session).load_documents()) == 2
    now += timedelta(seconds=10)
    jobs = SyncJobs(db, "m1", clock=lambda: now)
    assert run_batch(jobs, store, vectors, Event(), batch=4, audit=60) == 1
    assert jobs.status()["complete"] == 2
    assert jobs.status()["chunks"] == 4
    assert run_batch(jobs, store, vectors, Event(), batch=4, audit=60) == 0


def test_batch_renewal_protects_long_article(db):
    now = WHEN
    jobs = SyncJobs(db, "m1", clock=lambda: now)
    _save(db)
    jobs.backfill()
    item = jobs.claim(lease_seconds=10)
    now += timedelta(seconds=7)
    jobs.renew(item, 10)
    now += timedelta(seconds=5)
    assert jobs.claim() is None
    now += timedelta(seconds=6)
    assert jobs.claim().token != item.token
    with pytest.raises(LeaseLost):
        jobs.renew(item, 10)


def test_news_model_cache_is_offline_after_initial_download(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    from scripts.news_sync import REVISION, model_path

    calls = []
    monkeypatch.setenv("NEWS_MODEL_CACHE", str(tmp_path))
    monkeypatch.setenv("NEWS_MODEL_DOWNLOAD", "false")
    with pytest.raises(RuntimeError):
        model_path()

    def download(model, revision, cache_dir, allow_patterns):
        calls.append((model, revision))
        folder = cache_dir / "models--BAAI--bge-m3" / "snapshots" / revision
        for name in (
            "config.json",
            "modules.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "pytorch_model.bin",
            "1_Pooling/config.json",
        ):
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(b"checked")

    monkeypatch.setenv("NEWS_MODEL_DOWNLOAD", "true")
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(snapshot_download=download))
    assert model_path() == model_path()
    assert calls == [("BAAI/bge-m3", REVISION)]
