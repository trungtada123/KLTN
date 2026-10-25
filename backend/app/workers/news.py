"""Bounded RSS refresh; shared ingestion rules remain identical to live chat."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from app.contexts.news.infrastructure.providers import LiveNewsCollector
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.core.config import get_settings
from app.db.session import _session_factory


async def refresh_news(*, settings=None, factory=None, collector=None) -> dict:
    settings = settings or get_settings()
    if not settings.news_enabled:
        return {"status": "disabled", "ingested_count": 0, "warnings": []}
    factory = factory or _session_factory(settings.database_url)
    path = Path(settings.news_artifact_dir)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[3] / path
    # Scheduled ingestion uses RSS only. Per-question live discovery can also
    # use search; a refresh never spends an LLM or search API budget.
    collector = collector or LiveNewsCollector(
        searxng_url="",
        max_articles=32,
        timeout_seconds=settings.news_timeout_seconds,
        cache_root=path,
    )
    with factory() as db:
        repo = SqlAlchemyNewsRepository(db, artifact_root=path)
        existing = repo.load_documents()
        documents, warnings = await collector.collect(
            "Tin tức chứng khoán doanh nghiệp ngân hàng và kinh tế Việt Nam", existing
        )
        repo.save_documents(documents)
        snapshot = repo.freeze_snapshot(datetime.now(UTC))
        db.commit()
        return {
            "status": "ok",
            "ingested_count": len(documents),
            "dataset_snapshot_id": snapshot,
            "warnings": warnings,
        }


async def run_news_worker(interval_seconds: int = 1800, *, once: bool = False) -> None:
    import json
    import logging

    logger = logging.getLogger(__name__)
    while True:
        try:
            print(json.dumps(await refresh_news(), ensure_ascii=False), flush=True)
        except Exception:
            logger.exception("RSS refresh failed; existing snapshots remain usable")
            if once:
                raise
        if once:
            return
        await asyncio.sleep(max(60, interval_seconds))
