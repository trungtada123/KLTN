"""Inventory, observations and bounded control for the independent RSS worker."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import distinct, func, literal, select, union_all
from sqlalchemy.orm import Session

from app.contexts.news.infrastructure.models import (
    NewsDocumentRecord,
    NewsSourceRecord,
    SourceDocumentRecord,
)
from app.contexts.news.infrastructure.operations_observations import (
    WEB_PROVIDERS,
    news_observation,
    read_news_observations,
)
from app.contexts.news.infrastructure.sources import NEWS_SOURCES, SOURCE_BY_ID
from app.contexts.news.infrastructure.worker_control import (
    WorkerUnavailable,
    queue_worker_refresh,
    read_worker_control,
)
from app.core.admin_security import Admin, Database, audit, utc
from app.core.config import get_settings
from app.db.models import DatasetSnapshotRecord

router = APIRouter(prefix="/admin", tags=["admin"])

_ROOT = Path(__file__).resolve().parents[4]
_MAX_RECEIPT_BYTES = 16 * 1024
_CYCLE_STATUSES = {"ok", "partial", "failed", "disabled"}
_RECEIPT_IDENTIFIERS = {"cycle_id": r"[a-f0-9]{32}", "dataset_snapshot_id": r"news-[a-f0-9]{64}"}
_WARNING_CODES = {
    "collection_limit",
    "cycle_failed",
    "no_relevant_discoveries",
    "no_retained_article_text",
    "provider_failed",
    "provider_timeout",
    "publication_date_unknown",
}
_COUNTS = ("new_urls", "new_versions", "ingested_count", "rejected_articles")


def _timestamp(value: object) -> datetime | None:
    if isinstance(value, str) and len(value) <= 40:
        try:
            timestamp = datetime.fromisoformat(value)
            if timestamp.tzinfo is not None:
                return timestamp.astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    return None


def _rss_status(directory: Path, db: Session) -> dict:
    """Report the receipt's past observation, independent of worker liveness."""
    unknown = {
        "status": "unknown",
        "observed_at": None,
        "cycle_id": None,
        "dataset_snapshot_id": None,
        "started_at": None,
        "completed_at": None,
        "next_due_at": None,
        "elapsed_seconds": None,
        "warning_codes": [],
        **dict.fromkeys(_COUNTS),
    }
    receipt_path = (_ROOT / directory.expanduser()) / "latest.json"
    try:
        if receipt_path.is_symlink() or not receipt_path.is_file():
            return unknown
        with receipt_path.open("rb") as stream:
            raw = stream.read(_MAX_RECEIPT_BYTES + 1)
        if len(raw) > _MAX_RECEIPT_BYTES:
            return unknown
        receipt = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return unknown

    if not isinstance(receipt, dict) or receipt.get("event") != "cycle_completed":
        return unknown
    status = receipt.get("status")
    completed_at = _timestamp(receipt.get("completed_at"))
    if not isinstance(status, str) or status not in _CYCLE_STATUSES or completed_at is None:
        return unknown
    started_at = _timestamp(receipt.get("started_at"))
    if started_at is None or started_at > completed_at:
        return unknown

    result = {
        **unknown,
        "status": status,
        "observed_at": completed_at,
        "started_at": started_at,
        "completed_at": completed_at,
        "next_due_at": _timestamp(receipt.get("next_due_at")),
    }
    for name, pattern in _RECEIPT_IDENTIFIERS.items():
        value = receipt.get(name)
        if isinstance(value, str) and re.fullmatch(pattern, value):
            result[name] = value
    if status in {"ok", "partial"} and result["dataset_snapshot_id"] is None:
        return unknown
    if snapshot_id := result["dataset_snapshot_id"]:
        snapshot = db.get(DatasetSnapshotRecord, snapshot_id)
        if snapshot is None or snapshot.slug != "news" or snapshot.status != "published":
            return unknown
    for name in _COUNTS:
        value = receipt.get(name)
        if type(value) is int and 0 <= value <= 2**31 - 1:
            result[name] = value
    elapsed = receipt.get("elapsed_seconds")
    if type(elapsed) in (int, float) and 0 <= elapsed <= 86400:
        result["elapsed_seconds"] = elapsed
    warnings = receipt.get("warning_codes")
    if isinstance(warnings, list):
        result["warning_codes"] = sorted({
            code for code in warnings if isinstance(code, str) and code in _WARNING_CODES
        })
    return result


@router.get("/news/refresh")
def news_refresh_status(current: Admin, db: Database):
    return read_worker_control(db)


@router.post("/news/refresh", status_code=202)
def request_news_refresh(current: Admin, db: Database):
    try:
        result = queue_worker_refresh(db)
    except WorkerUnavailable:
        raise HTTPException(503, "Chưa xác nhận worker RSS đang chạy.") from None
    audit(
        db,
        "refresh_rss",
        "already_active" if result["duplicate"] else "queued",
        actor=get_settings().admin_username,
        targets=[result["request_id"]] if result["request_id"] else [],
    )
    db.commit()
    return result


@router.get("/news/sources")
def news_sources(
    current: Admin,
    db: Database,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
):
    settings = get_settings()
    now = datetime.now(UTC)
    operations = settings.operations_status_dir
    observed = read_news_observations(operations)
    publishers = select(NewsSourceRecord.id.label("source_id"), NewsSourceRecord.name)
    if operations is not None:
        publishers = union_all(publishers, *(
            select(literal(source.id), literal(source.name)).where(
                ~select(NewsSourceRecord.id).where(NewsSourceRecord.id == source.id).exists()
            )
            for source in NEWS_SOURCES
        ))
    publishers = publishers.subquery()
    saved = (
        select(
            SourceDocumentRecord.source_id,
            func.count(distinct(SourceDocumentRecord.canonical_url)).label("article_count"),
            func.max(SourceDocumentRecord.ingested_at).label("latest_ingested_at"),
            func.max(SourceDocumentRecord.published_at).label("latest_published_at"),
        )
        .join(NewsDocumentRecord, NewsDocumentRecord.source_document_id == SourceDocumentRecord.id)
        .group_by(SourceDocumentRecord.source_id)
        .subquery()
    )
    rows = db.execute(
        select(
            publishers.c.source_id,
            publishers.c.name,
            func.coalesce(saved.c.article_count, 0).label("article_count"),
            saved.c.latest_ingested_at,
            saved.c.latest_published_at,
        )
        .outerjoin(saved, saved.c.source_id == publishers.c.source_id)
        .order_by(publishers.c.name, publishers.c.source_id)
        .limit(limit)
        .offset(offset)
    ).mappings()
    sources = [
        {
            **row,
            **{
                key: utc(row[key]) if row[key] is not None else None
                for key in ("latest_ingested_at", "latest_published_at")
            },
        }
        for row in rows
    ]
    response = {
        "observed_at": now,
        "sources": sources,
        "total": db.scalar(select(func.count()).select_from(publishers)),
        "rss": _rss_status(settings.news_worker_state_dir, db),
        "web_search": {"status": "unknown", "observed_at": None},
    }
    if operations is not None:
        for row in sources:
            source_id = row["source_id"]
            source = SOURCE_BY_ID.get(source_id)
            row["rss_configured"] = bool(source and source.feed_urls)
            row["rss_scheduled"] = bool(source and source.scheduled_rss and source.feed_urls)
            for channel in ("rss_worker", "live_rss"):
                row[channel] = news_observation(observed.get((channel, source_id)), now=now)
        search_providers = [
            {"provider": provider, **news_observation(observed.get(("web", provider)), now=now)}
            for provider in WEB_PROVIDERS
        ]
        fresh = [item for item in search_providers if item["status"] != "unknown"]
        last_check = max(
            (item["observed_at"] for item in search_providers if item["observed_at"]), default=None
        )
        statuses = {item["status"] for item in fresh}
        if "partial" in statuses or ("ok" in statuses and len(statuses) > 1):
            status = "partial"
        elif "failed" in statuses:
            status = "failed"
        elif statuses == {"ok"} and len(fresh) < len(search_providers):
            status = "observed"
        else:
            status = next(iter(statuses), "unknown")
        response["web_search"] = {"status": status, "observed_at": last_check}
        response["web_search_providers"] = search_providers
    return response
