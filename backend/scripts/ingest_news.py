"""Collect registered Vietnamese news sources and freeze an immutable snapshot."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.contexts.news.infrastructure.providers import LiveNewsCollector  # noqa: E402
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402


def _aware_datetime(value: str | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError("--as-of must include an explicit timezone")
    return parsed.astimezone(UTC)


def _artifact_path(value: str, repository_root: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else repository_root / path


async def _collect(
    *,
    query: str,
    urls: list[str],
    existing: list[object],
    searxng_url: str,
    max_articles: int,
    timeout_seconds: float,
    artifact_root: Path,
) -> tuple[list[object], list[str]]:
    collector = LiveNewsCollector(
        searxng_url=searxng_url,
        max_articles=max_articles,
        timeout_seconds=timeout_seconds,
        artifact_root=str(artifact_root),
    )
    documents: list[object] = []
    warnings: list[str] = []
    if query:
        found, provider_warnings = await collector.collect(query, existing_documents=existing)
        documents.extend(found)
        warnings.extend(provider_warnings)
    if urls:
        found, provider_warnings = await collector.collect_urls(
            urls,
            existing_documents=[*existing, *documents],
        )
        documents.extend(found)
        warnings.extend(provider_warnings)
    unique = {document.id: document for document in documents}
    return list(unique.values()), list(dict.fromkeys(warnings))


def main() -> None:
    settings = get_settings()
    repository_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL", settings.database_url),
        help="SQLAlchemy database URL; defaults to DATABASE_URL/settings.",
    )
    parser.add_argument("--query", default="", help="Relevant company, ticker, event, or topic.")
    parser.add_argument(
        "--url",
        action="append",
        default=[],
        help="Approved publisher URL to fetch directly; may be supplied more than once.",
    )
    parser.add_argument(
        "--searxng-url",
        default=os.environ.get("NEWS_SEARXNG_URL", settings.news_searxng_url),
        help="Optional self-hosted SearxNG base URL.",
    )
    parser.add_argument("--max-articles", type=int, default=settings.news_max_articles)
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=float(settings.news_timeout_seconds),
    )
    parser.add_argument(
        "--artifact-dir",
        default=settings.news_artifact_dir,
        help="Root directory for write-once, retention-approved article artifacts.",
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="Timezone-aware ISO timestamp for the snapshot boundary; defaults to current UTC.",
    )
    args = parser.parse_args()
    if not args.query.strip() and not args.url:
        parser.error("provide --query or at least one approved --url")
    if args.max_articles < 1 or args.timeout_seconds <= 0:
        parser.error("--max-articles and --timeout-seconds must be positive")
    try:
        as_of = _aware_datetime(args.as_of)
    except (ValueError, OverflowError) as error:
        parser.error(str(error))
    artifact_root = _artifact_path(args.artifact_dir, repository_root)

    engine = create_engine(args.database_url, pool_pre_ping=True)
    session = Session(engine, autoflush=False, expire_on_commit=False)
    try:
        repository = SqlAlchemyNewsRepository(session, artifact_root=artifact_root)
        existing = repository.load_documents()
        documents, warnings = asyncio.run(
            _collect(
                query=args.query.strip(),
                urls=args.url,
                existing=existing,
                searxng_url=args.searxng_url,
                max_articles=args.max_articles,
                timeout_seconds=args.timeout_seconds,
                artifact_root=artifact_root,
            )
        )
        repository.save_documents(documents)
        session.commit()
        snapshot_id = repository.freeze_snapshot(as_of=as_of if args.as_of else datetime.now(UTC))
        session.commit()
        print(
            json.dumps(
                {
                    "snapshot_id": snapshot_id,
                    "ingested_count": len(documents),
                    "document_ids": [document.id for document in documents],
                    "warnings": warnings,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
    finally:
        session.close()
        engine.dispose()


if __name__ == "__main__":
    main()
