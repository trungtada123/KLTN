"""Admin news reads saved metadata and completed RSS receipts without collecting news."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from app.api.v1 import admin_news
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.models import NewsSourceRecord
from app.contexts.news.infrastructure.operations_observations import (
    NewsObservationBatch,
    observe_rss,
    observe_web,
)
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.contexts.news.infrastructure.sources import NEWS_SOURCES
from app.core.admin_security import require_admin
from app.core.config import Settings
from app.db.models import Base
from app.db.session import get_db
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

WHEN = datetime(2026, 11, 23, 10, tzinfo=UTC)


@pytest.fixture
def news_admin(monkeypatch, tmp_path):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)

    def sessions():
        with Session(engine) as db:
            yield db

    app = FastAPI()
    app.include_router(admin_news.router, prefix="/api/v1")
    app.dependency_overrides[get_db] = sessions
    app.dependency_overrides[require_admin] = lambda: object()
    settings = Settings(news_worker_state_dir=tmp_path, _env_file=None)
    monkeypatch.setattr(admin_news, "get_settings", lambda: settings)

    def document(identifier, slug, published, ingested):
        return NewsDocument(
            id=identifier,
            source_id="cafef",
            source_name="CafeF",
            source_type="media",
            origin_group="cafef",
            canonical_url=f"https://cafef.vn/{slug}.html",
            title="Sample title",
            text=f"Article text must not leave this service ({identifier}).",
            published_at=published,
            first_seen_at=ingested,
            ingested_at=ingested,
            available_at=ingested,
            retention="excerpt",
        )

    with Session(engine) as db:
        repo = SqlAlchemyNewsRepository(db)
        repo.save_documents([
            document("first", "one", WHEN - timedelta(hours=2), WHEN),
            document("revised", "one", WHEN - timedelta(hours=2), WHEN + timedelta(hours=1)),
            document("second", "two", WHEN - timedelta(hours=1), WHEN),
        ])
        db.add(NewsSourceRecord(
            id="vietstock", name="Vietstock", source_type="media", origin_group="vietstock",
            domains=["vietstock.vn"], retention_policy="excerpt",
        ))
        snapshot = repo.freeze_snapshot(WHEN + timedelta(hours=2))
        db.commit()
    client = TestClient(app)
    yield client, snapshot, tmp_path
    engine.dispose()


def test_news_admin_counts_urls_and_distinguishes_ingestion_from_publication(news_admin):
    client, _, _ = news_admin
    response = client.get("/api/v1/admin/news/sources?limit=1")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert body["sources"] == [{
        "source_id": "cafef",
        "name": "CafeF",
        "article_count": 2,
        "latest_ingested_at": "2026-11-23T11:00:00+00:00",
        "latest_published_at": "2026-11-23T09:00:00+00:00",
    }]
    assert body["rss"]["status"] == "unknown"
    assert body["web_search"] == {"status": "unknown", "observed_at": None}
    assert "Article text" not in response.text and "https://cafef.vn" not in response.text
    later = client.get("/api/v1/admin/news/sources?limit=1&offset=1").json()
    assert later["sources"] == [{
        "source_id": "vietstock",
        "name": "Vietstock",
        "article_count": 0,
        "latest_ingested_at": None,
        "latest_published_at": None,
    }]


def test_news_admin_exposes_allowlisted_rss_evidence_without_inferred_web_status(news_admin):
    client, snapshot, directory = news_admin
    receipt = {
        "event": "cycle_completed",
        "status": "partial",
        "cycle_id": "a" * 32,
        "dataset_snapshot_id": snapshot,
        "started_at": "2026-11-23T16:59:55+07:00",
        "completed_at": "2026-11-23T17:00:00+07:00",
        "next_due_at": "2026-11-23T17:30:00+07:00",
        "elapsed_seconds": 5.0,
        "new_urls": 0,
        "new_versions": 1,
        "ingested_count": 1,
        "rejected_articles": 2,
        "warning_codes": ["provider_timeout", "PRIVATE-RAW-SECRET", "provider_timeout", {}],
        "warnings": ["PRIVATE-RAW-SECRET"],
        "pid": 12345,
    }
    (directory / "latest.json").write_text(json.dumps(receipt), encoding="utf-8")
    response = client.get("/api/v1/admin/news/sources")
    assert response.status_code == 200
    body = response.json()
    assert body["rss"] == {
        "status": "partial",
        "cycle_id": "a" * 32,
        "dataset_snapshot_id": snapshot,
        "observed_at": "2026-11-23T10:00:00+00:00",
        "started_at": "2026-11-23T09:59:55+00:00",
        "completed_at": "2026-11-23T10:00:00+00:00",
        "next_due_at": "2026-11-23T10:30:00+00:00",
        "elapsed_seconds": 5.0,
        "new_urls": 0,
        "new_versions": 1,
        "ingested_count": 1,
        "rejected_articles": 2,
        "warning_codes": ["provider_timeout"],
    }
    assert body["web_search"]["status"] == "unknown"
    assert "PRIVATE-RAW-SECRET" not in response.text and '"pid"' not in response.text


@pytest.mark.parametrize("content", ["{", "[]", "x" * (16 * 1024 + 1)])
def test_invalid_receipt_keeps_database_inventory_available(news_admin, content):
    client, _, directory = news_admin
    (directory / "latest.json").write_text(content, encoding="utf-8")
    response = client.get("/api/v1/admin/news/sources")
    assert response.status_code == 200
    assert response.json()["rss"]["status"] == "unknown"
    assert response.json()["rss"]["new_urls"] is None
    assert response.json()["total"] == 2


def test_receipt_from_unrelated_news_database_is_unknown(news_admin):
    client, _, directory = news_admin
    (directory / "latest.json").write_text(json.dumps({
        "event": "cycle_completed",
        "status": "partial",
        "started_at": WHEN.isoformat(),
        "completed_at": (WHEN + timedelta(seconds=5)).isoformat(),
        "dataset_snapshot_id": "news-" + "b" * 64,
        "warning_codes": ["provider_timeout"],
    }), encoding="utf-8")
    report = client.get("/api/v1/admin/news/sources").json()
    assert report["rss"]["status"] == "unknown"
    assert report["rss"]["warning_codes"] == []
    assert report["total"] == 2


@pytest.mark.asyncio
async def test_news_admin_reads_configured_sources_and_separate_observations(news_admin, monkeypatch):
    client, _, directory = news_admin
    operations = directory / "operations"
    settings = Settings(
        news_worker_state_dir=directory, operations_status_dir=operations, _env_file=None,
    )
    monkeypatch.setattr(admin_news, "get_settings", lambda: settings)

    async with NewsObservationBatch(operations, "rss_worker"):
        observe_rss("vnexpress", "ok")
        observe_web("searxng", "ok")  # Scheduled RSS observations cannot update web searches.
    async with NewsObservationBatch(operations, "live_rss"):
        observe_rss("vnexpress", "timeout", "provider_timeout")
        observe_web("public_web", "ok")
        observe_web("searxng", "failed", "provider_failed")

    response = client.get("/api/v1/admin/news/sources")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == len(NEWS_SOURCES)
    rows = {source["source_id"]: source for source in body["sources"]}
    assert rows["cafef"]["article_count"] == 2
    assert rows["cafef"]["rss_worker"]["status"] == "unknown"
    assert rows["fpt"]["rss_configured"] is False
    assert rows["vnexpress"]["article_count"] == 0
    assert rows["vnexpress"]["rss_configured"] is True
    assert rows["vnexpress"]["rss_worker"]["status"] == "ok"
    assert rows["vnexpress"]["live_rss"]["status"] == "timeout"
    assert body["web_search"]["status"] == "partial"
    providers = {provider["provider"]: provider for provider in body["web_search_providers"]}
    assert providers["searxng"]["last_success_at"] is None
    assert providers["public_web"]["checked_count"] == providers["public_web"]["success_count"] == 1
