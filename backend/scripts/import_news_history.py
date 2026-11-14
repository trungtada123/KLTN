"""Fetch a bounded, reviewed source manifest; default stages data without DB writes."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "scripts/financial-r2")]
os.chdir(ROOT / "backend")


async def run(args):
    from launch import configure

    configure(ROOT, ROOT / "scripts/financial-r2", False)
    from app.contexts.news.application.history_import import (
        link_chain,
        publication_time,
        validate_manifest,
    )
    from app.contexts.news.infrastructure.providers import (
        DiscoveryResult,
        LiveNewsCollector,
        _BoundedSourceFetcher,
    )
    from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
    from app.contexts.news.infrastructure.sources import canonicalize_url, source_for_url
    from app.core.config import Settings
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    chains = validate_manifest(manifest)
    settings = Settings()
    engine = create_engine(settings.database_url, connect_args={"connect_timeout": 5})
    artifact_root = Path(settings.news_artifact_dir)
    args.output.mkdir(parents=True, exist_ok=True)
    with Session(engine) as session:
        existing = SqlAlchemyNewsRepository(session, artifact_root=artifact_root).load_documents()
    collector = LiveNewsCollector(
        searxng_url="", cache_root=artifact_root, request_timeout_seconds=12, max_concurrent=2
    )
    fetched, failures, valid_chains, linked = [], [], [], []
    async with _BoundedSourceFetcher(timeout_seconds=12, max_concurrent=2) as fetcher:
        for chain in chains:
            documents = []
            for stage in chain["stages"]:
                try:
                    url = canonicalize_url(stage["url"])
                    source = source_for_url(url)
                    result = DiscoveryResult(
                        source_id=source.id,
                        url=url,
                        title=stage["title"],
                        published_at=publication_time(stage["published_at"]),
                    )
                    document = await asyncio.wait_for(
                        collector._download_candidate(
                            fetcher,
                            result,
                            [*existing, *fetched],
                            store_artifact=False,
                            prefer_article_dates=True,
                        ),
                        timeout=35,
                    )
                    if document is None:
                        matches = [d for d in [*existing, *fetched] if d.canonical_url == url]
                        document = max(matches, key=lambda d: d.ingested_at, default=None)
                    if document is None:
                        raise ValueError("Source did not yield a retained article")
                    claimed_day = (
                        publication_time(stage["published_at"])
                        .astimezone(ZoneInfo("Asia/Ho_Chi_Minh"))
                        .date()
                    )
                    actual_day = (
                        document.published_at.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date()
                        if document.published_at
                        else None
                    )
                    if actual_day != claimed_day:
                        raise ValueError(
                            "Publisher date conflicts with reviewed historical manifest"
                        )
                    documents.append(document)
                    fetched.append(document)
                    (args.output / (chain["id"] + "-" + str(len(documents)) + ".json")).write_text(
                        document.model_dump_json(indent=2), encoding="utf-8"
                    )
                    print(
                        json.dumps(
                            {
                                "chain": chain["id"],
                                "stage": len(documents),
                                "fetched": True,
                                "retained_chars": len(document.text),
                            }
                        ),
                        flush=True,
                    )
                except Exception as error:
                    failures.append(
                        {
                            "chain": chain["id"],
                            "url": stage["url"],
                            "error_type": type(error).__name__,
                        }
                    )
                    print(json.dumps(failures[-1]), flush=True)
            try:
                annotated, ledger = link_chain(chain, documents, known_at=datetime.now(UTC))
                linked.extend(annotated)
                valid_chains.append(ledger)
            except (ValueError, KeyError, TypeError) as error:
                failures.append(
                    {
                        "chain": chain["id"],
                        "error_type": type(error).__name__,
                        "validation_reason": str(error),
                    }
                )
    receipt = {
        "committed": False,
        "ready_chains": len(valid_chains),
        "chains": valid_chains,
        "failures": failures,
    }
    if args.commit and linked and len(valid_chains) == len(chains):
        with Session(engine) as session:
            repository = SqlAlchemyNewsRepository(session, artifact_root=artifact_root)
            repository.save_documents(linked)
            receipt["snapshot_id"] = repository.freeze_snapshot(datetime.now(UTC))
            session.commit()
        receipt["committed"] = True
    (args.output / "receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "ready_chains": len(valid_chains),
                "failed_checks": len(failures),
                "committed": receipt["committed"],
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--commit", action="store_true")
    args = parser.parse_args()
    try:
        asyncio.run(run(args))
    except Exception as error:
        print(json.dumps({"error_type": type(error).__name__, "details_hidden": True}))
        raise SystemExit(1) from None
