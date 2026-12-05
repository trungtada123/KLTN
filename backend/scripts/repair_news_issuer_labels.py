"""Review recent News issuer labels and reingest changed articles as new revisions."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import select

from app.contexts.news.application.article_issuers import reconcile_article_tickers
from app.contexts.news.infrastructure.models import NewsDocumentRecord, SourceDocumentRecord
from app.contexts.news.infrastructure.providers import (
    DiscoveryResult,
    LiveNewsCollector,
    NewsProviderError,
    _BoundedSourceFetcher,
)
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID
from app.core.config import get_settings
from app.db.session import _session_factory


def inspect_labels(factory, since):
    with factory() as db:
        repo = SqlAlchemyNewsRepository(db)
        rows = db.execute(
            select(SourceDocumentRecord, NewsDocumentRecord)
            .join(NewsDocumentRecord, NewsDocumentRecord.source_document_id == SourceDocumentRecord.id)
            .where(SourceDocumentRecord.published_at >= since)
            .order_by(SourceDocumentRecord.ingested_at.desc(), SourceDocumentRecord.id)
        )
        checked = set()
        candidates = []
        for source, stored in rows:
            key = (source.source_id, source.canonical_url)
            if key in checked:
                continue
            checked.add(key)
            old = stored.annotation_payload["tickers"]
            corrected = reconcile_article_tickers(source.title, source.text, old)
            if set(corrected) != set(old):
                document = repo._document_from_rows(
                    source, stored, repo._event_for(stored.id, datetime.now(UTC)), current=False,
                )
                candidates.append((document, corrected))
        return len(checked), candidates


async def refresh_labels(factory, root, candidates):
    collector = LiveNewsCollector(cache_root=root, scheduled_rss=True)
    results = []
    async with _BoundedSourceFetcher(
        timeout_seconds=5, max_concurrent=2, fetch_cache=collector.fetch_cache,
    ) as fetcher:
        for previous, expected in candidates:
            summary = {
                "url": previous.canonical_url, "old_id": previous.id,
                "before": previous.tickers, "expected_from_excerpt": expected,
            }
            try:
                source = SOURCE_BY_ID[previous.source_id]
                discovery = DiscoveryResult(
                    source.id, previous.canonical_url, previous.title,
                    published_at=previous.published_at, updated_at=previous.updated_at,
                )
                updated = await collector._download_candidate(
                    fetcher, discovery, (previous,), store_artifact=False, prefer_article_dates=True,
                )
            except (httpx.HTTPError, NewsProviderError, ValueError) as exc:
                results.append({**summary, "status": type(exc).__name__})
                continue
            if updated is None:
                results.append({**summary, "status": "no_new_verified_revision"})
                continue
            with factory.begin() as db:
                repo = SqlAlchemyNewsRepository(db, artifact_root=root)
                repo.save_documents((updated,))
            results.append({
                **summary, "status": "saved", "new_id": updated.id, "after": updated.tickers,
            })
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Re-fetch the selected publisher URLs")
    parser.add_argument("--days", type=int, choices=range(1, 31), default=30)
    args = parser.parse_args()
    settings = get_settings()
    factory = _session_factory(settings.database_url)
    since = datetime.now(UTC) - timedelta(days=args.days)
    checked, candidates = inspect_labels(factory, since)
    result = {"checked_urls": checked, "candidate_count": len(candidates), "window_start": since.isoformat()}
    if args.apply:
        result["results"] = asyncio.run(
            refresh_labels(factory, Path(settings.news_artifact_dir), candidates)
        )
    else:
        result["results"] = [
            {
                "url": document.canonical_url, "old_id": document.id,
                "before": document.tickers, "expected_from_excerpt": corrected,
            }
            for document, corrected in candidates
        ]
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
