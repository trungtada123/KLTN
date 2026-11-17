"""Read public, timestamped news for an already authorized holding list."""

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.infrastructure.models import (
    NewsDocumentRecord,
    NewsInstrumentRecord,
    NewsSourceRecord,
    SourceDocumentRecord,
)
from app.db.models import InstrumentRecord
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def holding_tickers(snapshot: dict) -> list[str]:
    tickers = set()
    for row in snapshot.get("holdings", []):
        try:
            quantity = Decimal(str(row.get("quantity")))
        except (InvalidOperation, ValueError):
            continue
        if quantity.is_finite() and quantity > 0 and row.get("ticker"):
            tickers.add(str(row["ticker"]))
    return sorted(tickers)


def read_holding_news(
    db: Session,
    snapshot: dict,
    *,
    days: int = 30,
    now: datetime | None = None,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    start = window_start or now - timedelta(days=days)
    end = min(window_end, now) if window_end else now
    if start >= end:
        raise ValueError("Khoảng ngày cần xem tin chưa hợp lệ.")
    tickers = holding_tickers(snapshot)
    result: dict[str, Any] = {
        "status": "empty",
        "items": [],
        "checked_at": now,
        "window_start": start,
        "window_end": end,
        "scope": "saved_news",
        "missing_tickers": tickers,
    }
    if not tickers:
        return result
    # Choose the newest version of each canonical article before issuer matching.
    # A correction can remove an old ticker link from a newer article version.
    versions = (
        select(
            SourceDocumentRecord.id.label("source_document_id"),
            func.row_number()
            .over(
                partition_by=[SourceDocumentRecord.source_id, SourceDocumentRecord.canonical_url],
                order_by=[SourceDocumentRecord.available_at.desc(), SourceDocumentRecord.id.desc()],
            )
            .label("ordinal"),
        )
        .where(SourceDocumentRecord.available_at <= now)
        .subquery()
    )
    per_ticker = (
        select(
            SourceDocumentRecord.id.label("id"),
            SourceDocumentRecord.title.label("title"),
            SourceDocumentRecord.canonical_url.label("url"),
            SourceDocumentRecord.published_at.label("published_at"),
            NewsSourceRecord.name.label("source"),
            InstrumentRecord.ticker.label("ticker"),
            func.row_number()
            .over(
                partition_by=InstrumentRecord.ticker,
                order_by=[SourceDocumentRecord.published_at.desc(), SourceDocumentRecord.id.desc()],
            )
            .label("ticker_rank"),
        )
        .join(
            versions,
            (versions.c.source_document_id == SourceDocumentRecord.id) & (versions.c.ordinal == 1),
        )
        .join(
            NewsDocumentRecord,
            NewsDocumentRecord.source_document_id == SourceDocumentRecord.id,
        )
        .join(
            NewsInstrumentRecord,
            NewsInstrumentRecord.document_id == NewsDocumentRecord.id,
        )
        .join(
            InstrumentRecord,
            InstrumentRecord.id == NewsInstrumentRecord.instrument_id,
        )
        .join(
            NewsSourceRecord,
            NewsSourceRecord.id == SourceDocumentRecord.source_id,
        )
        .where(
            InstrumentRecord.ticker.in_(tickers),
            SourceDocumentRecord.published_at >= start,
            SourceDocumentRecord.published_at <= end,
        )
        .subquery()
    )
    rows = (
        db.execute(
            select(per_ticker)
            .where(per_ticker.c.ticker_rank <= 3)
            .order_by(per_ticker.c.published_at.desc(), per_ticker.c.ticker)
        )
        .mappings()
        .all()
    )
    items = []
    for row in rows:
        item = dict(row)
        item.pop("ticker_rank")
        published = item["published_at"]
        if published.tzinfo is None:
            item["published_at"] = published.replace(tzinfo=UTC)
        items.append(item)
    found = {item["ticker"] for item in items}
    result.update(
        status="ready" if items else "empty",
        items=items,
        missing_tickers=[ticker for ticker in tickers if ticker not in found],
    )
    return result


def holding_news_window(
    question: str | None,
    *,
    days: int,
    now: datetime,
) -> tuple[datetime, datetime]:
    if question:
        hours = re.search(r"\b(\d{1,4})\s*(?:giờ|gio|hours?|h)\b", question.casefold())
        if hours:
            count = int(hours.group(1))
            if not 1 <= count <= 8784:
                raise ValueError("Bạn chọn khoảng thời gian từ 1 giờ đến 366 ngày nhé.")
            return now - timedelta(hours=count), now
        query = plan_news_query(question, context_as_of=now, mode="snapshot")
        if query.explicit_window:
            return query.window_start, query.window_end
    return now - timedelta(days=days), now
