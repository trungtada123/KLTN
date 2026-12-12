"""Immutable SQLAlchemy persistence and point-in-time news snapshot manifests."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from app.contexts.market.infrastructure.fixture_provider import INSTRUMENT_CATALOG
from app.contexts.news.application.article_issuers import reconcile_article_tickers
from app.contexts.news.application.planner import resolve_tickers
from app.contexts.news.domain.models import NewsDocument, content_sha256
from app.contexts.news.infrastructure.artifacts import NewsArtifactStore, sha256_json, utc
from app.contexts.news.infrastructure.models import (
    NewsDocumentRecord,
    NewsEventVersionRecord,
    NewsInstrumentRecord,
    NewsSourceRecord,
    SnapshotNewsDocumentRecord,
    SourceDocumentRecord,
)
from app.contexts.news.infrastructure.sources import (
    SOURCE_BY_ID,
    canonicalize_url,
    source_for_url,
)
from app.db.models import DatasetSnapshotRecord, InstrumentRecord
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session


class NewsSnapshotNotFound(LookupError):
    """Raised when a requested news snapshot does not exist or is not published."""


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_INSTRUMENTS_BY_TICKER = {
    ticker: (exchange, name, sector) for ticker, exchange, name, sector in INSTRUMENT_CATALOG
}


def classify_ingestion(incoming, existing_documents) -> dict[str, int]:
    """Count URL additions separately from immutable revisions and replays."""
    before = {document.id: document.canonical_url for document in existing_documents}
    prior_urls = set(before.values())
    unique = {document.id: document.canonical_url for document in incoming}
    additions = {key: url for key, url in unique.items() if key not in before}
    new_urls = len(set(additions.values()) - prior_urls)
    return {
        "new_urls": new_urls,
        "new_versions": len(additions) - new_urls,
        "reused_incoming": len(unique) - len(additions),
        "saved_versions": len(additions),
    }


def _database_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _timestamp(value: datetime | None) -> str | None:
    normalized = _database_utc(value)
    return normalized.isoformat() if normalized is not None else None


def _annotation_payload(document: NewsDocument) -> dict[str, object]:
    return {
        "origin_group": document.origin_group,
        "tickers": list(document.tickers),
        "topics": list(document.topics),
        "country": document.country,
    }


def _event_payload(document: NewsDocument) -> dict[str, object]:
    return {
        "event_id": document.event_id,
        "event_type": document.event_type,
        "event_at": _timestamp(document.event_at),
        "effective_from": _timestamp(document.effective_from),
        "effective_to": _timestamp(document.effective_to),
        "status": document.event_status,
        "status_quote": getattr(document, "event_status_quote", None),
        "supersedes": list(document.supersedes),
        "related_document_ids": list(document.related_document_ids),
    }


def _event_is_present(payload: dict[str, object]) -> bool:
    return (
        any(
            payload[key] is not None
            for key in (
                "event_id",
                "event_type",
                "event_at",
                "effective_from",
                "effective_to",
                "status_quote",
            )
        )
        or payload["status"] != "unknown"
        or bool(payload["supersedes"])
        or bool(payload["related_document_ids"])
    )


def _id(prefix: str, *parts: str) -> str:
    joined = "\0".join(parts).encode("utf-8")
    return f"{prefix}_{hashlib.sha256(joined).hexdigest()}"


def _record_manifest_item(membership: SnapshotNewsDocumentRecord) -> dict[str, object]:
    item: dict[str, object] = {
        "document_id": membership.document_id,
        "content_hash": membership.content_hash,
        "source_content_hash": membership.source_content_hash,
        "annotation_hash": membership.annotation_hash,
        "event_version_id": membership.event_version_id,
        "published_at": _timestamp(membership.published_at),
        "updated_at": _timestamp(membership.updated_at),
        "first_seen_at": _timestamp(membership.first_seen_at),
        "ingested_at": _timestamp(membership.ingested_at),
        "available_at": _timestamp(membership.available_at),
    }
    # Keep old manifests readable after the additive nullable-column migration.
    # New snapshots with an event version always pin its knowledge-time.
    if membership.event_known_at is not None:
        item["event_known_at"] = _timestamp(membership.event_known_at)
    return item


def _snapshot_hash(as_of: datetime, items: list[dict[str, object]]) -> str:
    normalized_as_of = _database_utc(as_of)
    if normalized_as_of is None:
        raise ValueError("snapshot as_of is required")
    payload = {
        "slug": "news",
        "as_of": normalized_as_of.isoformat(),
        "documents": sorted(items, key=lambda item: str(item["document_id"])),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class SqlAlchemyNewsRepository:
    """Repository that persists source truth once and pins exact versions in snapshots."""

    def __init__(self, session: Session, artifact_root: Path | None = None) -> None:
        self.session = session
        self.artifact_root = Path(artifact_root) if artifact_root is not None else None
        self.artifacts = NewsArtifactStore(self.artifact_root) if self.artifact_root else None
        self.last_save_stats: dict[str, int] = {}

    def _register_sources(self, source_ids: set[str]) -> None:
        for source_id in source_ids:
            source = SOURCE_BY_ID.get(source_id)
            if source is None:
                raise ValueError(f"unregistered news source: {source_id}")
            existing = self.session.get(NewsSourceRecord, source.id)
            desired = NewsSourceRecord(
                id=source.id,
                name=source.name,
                source_type=source.source_type,
                origin_group=source.origin_group,
                domains=list(source.domains),
                retention_policy="full" if source.full_text_retention else "excerpt",
            )
            if existing is None:
                self.session.add(desired)
                continue
            actual = (
                existing.name,
                existing.source_type,
                existing.origin_group,
                list(existing.domains),
                existing.retention_policy,
            )
            expected = (
                desired.name,
                desired.source_type,
                desired.origin_group,
                list(desired.domains),
                desired.retention_policy,
            )
            if actual != expected:
                raise ValueError(f"registered source metadata changed for {source.id}")
        self.session.flush()

    def _lock_writes(self) -> None:
        """Serialize News writers through commit, including snapshot-only readers."""
        if self.session.get_bind().dialect.name == "postgresql":
            self.session.execute(text("SELECT pg_advisory_xact_lock(1278497611, 2)"))

    def save_documents(self, documents: Iterable[NewsDocument]) -> list[NewsDocument]:
        """Save immutable source revisions; replaying an identical row is idempotent."""

        incoming = list(documents)
        self._lock_writes()
        existing = self.session.execute(
            select(SourceDocumentRecord.id, SourceDocumentRecord.canonical_url).where(or_(
                SourceDocumentRecord.id.in_({document.id for document in incoming}),
                SourceDocumentRecord.canonical_url.in_({document.canonical_url for document in incoming}),
            ))
        ).all()
        self.last_save_stats = classify_ingestion(incoming, existing)
        self._register_sources({document.source_id for document in incoming})
        for document in incoming:
            source = SOURCE_BY_ID.get(document.source_id)
            if source is None:
                raise ValueError(f"unregistered news source: {document.source_id}")
            canonical_url = canonicalize_url(document.canonical_url, source=source)
            if canonical_url != document.canonical_url:
                raise ValueError("NewsDocument.canonical_url must already be canonical")
            if source_for_url(canonical_url).id != document.source_id:
                raise ValueError("news document source does not match its URL host")
            if document.content_hash != content_sha256(document.text):
                raise ValueError("news document content_hash does not match retained text")
            if source.source_type == "media" or not source.full_text_retention:
                if document.retention != "excerpt" or len(document.text) > 2000:
                    raise ValueError(
                        "publisher content must use an excerpt of at most 2000 characters"
                    )
            elif document.retention != "full":
                raise ValueError("full retention is restricted to registered primary sources")
            source_content_hash = (
                getattr(document, "source_content_hash", "") or document.content_hash
            )
            if not _SHA256_RE.fullmatch(source_content_hash):
                raise ValueError("source_content_hash must be a lowercase SHA-256 digest")
            published_at = utc(document.published_at) if document.published_at is not None else None
            updated_at = utc(document.updated_at) if document.updated_at is not None else None
            ingested_at = utc(document.ingested_at)
            expected_available = max(
                [ingested_at, *(stamp for stamp in (published_at, updated_at) if stamp is not None)]
            )
            if utc(document.available_at) != expected_available:
                raise ValueError(
                    "available_at must be the latest of source dates and ingestion time"
                )
            if document.first_seen_at > document.ingested_at:
                raise ValueError("first_seen_at cannot be after ingested_at")

            annotation = _annotation_payload(document)
            annotation_hash = sha256_json(annotation)
            event_payload = _event_payload(document)
            event_hash = sha256_json(event_payload)
            event_id = (
                _id("evtver", document.id, event_hash) if _event_is_present(event_payload) else None
            )
            artifact_uri = None
            if self.artifacts is not None:
                artifact_uri = self.artifacts.store(
                    document,
                    source_content_hash=source_content_hash,
                )
                if self.artifact_root is not None:
                    artifact_uri = Path(artifact_uri).relative_to(self.artifact_root).as_posix()

            source_row = SourceDocumentRecord(
                id=document.id,
                source_id=document.source_id,
                canonical_url=canonical_url,
                author=getattr(document, "author", None),
                original_url=getattr(document, "original_url", None),
                title=document.title,
                text=document.text,
                content_hash=document.content_hash,
                source_content_hash=source_content_hash,
                artifact_uri=artifact_uri,
                published_at=published_at,
                updated_at=updated_at,
                first_seen_at=utc(document.first_seen_at),
                ingested_at=ingested_at,
                available_at=utc(document.available_at),
                retention=document.retention,
            )
            news_row = NewsDocumentRecord(
                id=document.id,
                source_document_id=document.id,
                annotation_payload=annotation,
                annotation_hash=annotation_hash,
            )
            event_row = None
            if event_id is not None:
                annotation_known_at = getattr(document, "annotation_known_at", None)
                event_row = NewsEventVersionRecord(
                    id=event_id,
                    document_id=document.id,
                    event_id=document.event_id,
                    event_type=document.event_type,
                    event_at=utc(document.event_at) if document.event_at else None,
                    effective_from=utc(document.effective_from)
                    if document.effective_from
                    else None,
                    effective_to=utc(document.effective_to) if document.effective_to else None,
                    status=document.event_status,
                    status_quote=getattr(document, "event_status_quote", None),
                    known_at=utc(annotation_known_at) if annotation_known_at else ingested_at,
                    supersedes=list(document.supersedes),
                    related_document_ids=list(document.related_document_ids),
                    annotation_hash=event_hash,
                )
            old_source = self.session.get(SourceDocumentRecord, document.id)
            if old_source is not None:
                old_news = self.session.get(NewsDocumentRecord, document.id)
                old_event = (
                    self.session.get(NewsEventVersionRecord, event_id)
                    if event_id is not None
                    else None
                )
                # Two collectors may fetch the same source revision while both
                # started from an older corpus. Keep the first committed capture
                # clock; identical publisher content is not a new revision.
                # Source dates/content and all immutable checks remain strict.
                source_row.first_seen_at = old_source.first_seen_at
                source_row.ingested_at = old_source.ingested_at
                source_row.available_at = old_source.available_at
                if old_event is not None and event_row is not None:
                    event_row.known_at = old_event.known_at
                if not self._same_source(old_source, source_row) or not self._same_news(
                    old_news, news_row
                ):
                    raise ValueError(
                        "immutable news document ID already exists with different content"
                    )
                if event_row is not None and old_event is None:
                    # A source revision may receive a later deterministic
                    # event annotation. Preserve prior versions for snapshots.
                    self.session.add(event_row)
                    self.session.flush()
                elif event_row is not None and old_event is not None and not self._same_event(
                    old_event, event_row
                ):
                    raise ValueError(
                        "immutable event annotation already exists with different content"
                    )
                continue
            self.session.add(source_row)
            self.session.flush()
            self.session.add(news_row)
            self.session.flush()
            if event_row is not None:
                self.session.add(event_row)
            self.session.flush()
            self._link_instruments(document)
        return incoming

    def _link_instruments(self, document: NewsDocument) -> None:
        headline_tickers = set(resolve_tickers(document.title))
        for ticker in document.tickers:
            if ticker not in _INSTRUMENTS_BY_TICKER:
                continue
            exchange, name, sector = _INSTRUMENTS_BY_TICKER[ticker]
            instrument = self.session.scalar(
                select(InstrumentRecord).where(
                    InstrumentRecord.ticker == ticker, InstrumentRecord.exchange == exchange
                )
            )
            if instrument is None:
                instrument = InstrumentRecord(
                    ticker=ticker,
                    exchange=exchange,
                    company_name=name,
                    sector=sector,
                    currency="VND",
                    active=True,
                )
                self.session.add(instrument)
                self.session.flush()
            if self.session.get(NewsInstrumentRecord, (document.id, instrument.id)) is None:
                self.session.add(
                    NewsInstrumentRecord(
                        document_id=document.id,
                        instrument_id=instrument.id,
                        mention_type="headline" if ticker in headline_tickers else "body",
                    )
                )
        self.session.flush()

    @staticmethod
    def _same_source(actual: SourceDocumentRecord, expected: SourceDocumentRecord) -> bool:
        fields = (
            "source_id",
            "canonical_url",
            "title",
            "text",
            "content_hash",
            "source_content_hash",
            "retention",
        )
        timestamp_fields = (
            "published_at",
            "updated_at",
            "first_seen_at",
            "ingested_at",
            "available_at",
        )
        return all(getattr(actual, key) == getattr(expected, key) for key in fields) and all(
            _database_utc(getattr(actual, key)) == _database_utc(getattr(expected, key))
            for key in timestamp_fields
        )

    @staticmethod
    def _same_news(actual: NewsDocumentRecord | None, expected: NewsDocumentRecord) -> bool:
        if actual is None or actual.source_document_id != expected.source_document_id:
            return False
        # Event relations live in immutable event versions. Ignore legacy
        # relation keys in the base JSON so those rows can be upgraded safely.
        keys = ("origin_group", "tickers", "topics", "country")
        return all(
            actual.annotation_payload.get(key) == expected.annotation_payload.get(key)
            for key in keys
        )

    @staticmethod
    def _same_event(actual: NewsEventVersionRecord, expected: NewsEventVersionRecord) -> bool:
        fields = (
            "document_id",
            "event_id",
            "event_type",
            "event_at",
            "effective_from",
            "effective_to",
            "status",
            "status_quote",
            "supersedes",
            "related_document_ids",
            "annotation_hash",
        )
        return all(getattr(actual, key) == getattr(expected, key) for key in fields)

    def _document_from_rows(
        self,
        source: SourceDocumentRecord,
        news: NewsDocumentRecord,
        event: NewsEventVersionRecord | None,
        *,
        current: bool = False,
    ) -> NewsDocument:
        registered = self.session.get(NewsSourceRecord, source.source_id)
        if registered is None:
            raise ValueError(f"source registry row is missing for {source.source_id}")
        config = SOURCE_BY_ID.get(registered.id)
        if config is None or (
            registered.name != config.name
            or registered.source_type != config.source_type
            or registered.origin_group != config.origin_group
        ):
            raise ValueError(f"source registry metadata is invalid for {source.source_id}")
        if content_sha256(source.text) != source.content_hash:
            raise ValueError(f"stored retained text hash is invalid for {source.id}")
        if not _SHA256_RE.fullmatch(source.source_content_hash):
            raise ValueError(f"stored original source hash is invalid for {source.id}")
        if not news.annotation_hash:
            raise ValueError(f"annotation metadata is missing for {source.id}")
        annotation = news.annotation_payload
        if sha256_json(annotation) != news.annotation_hash:
            raise ValueError(f"stored annotation hash is invalid for {source.id}")
        tickers = annotation.get("tickers", [])
        if current:
            tickers = reconcile_article_tickers(source.title, source.text, tickers)
        if event is not None:
            event_payload = {
                "event_id": event.event_id,
                "event_type": event.event_type,
                "event_at": _timestamp(event.event_at),
                "effective_from": _timestamp(event.effective_from),
                "effective_to": _timestamp(event.effective_to),
                "status": event.status,
                "status_quote": event.status_quote,
                "supersedes": list(event.supersedes),
                "related_document_ids": list(event.related_document_ids),
            }
            if sha256_json(event_payload) != event.annotation_hash:
                raise ValueError(f"stored event annotation hash is invalid for {source.id}")
        payload: dict[str, object] = {
            "id": source.id,
            "source_id": source.source_id,
            "source_name": registered.name,
            "source_type": registered.source_type,
            "origin_group": annotation.get("origin_group") or registered.origin_group,
            "canonical_url": source.canonical_url,
            "author": source.author,
            "original_url": source.original_url,
            "title": source.title,
            "text": source.text,
            "content_hash": source.content_hash,
            "source_content_hash": source.source_content_hash,
            "published_at": _database_utc(source.published_at),
            "updated_at": _database_utc(source.updated_at),
            "first_seen_at": _database_utc(source.first_seen_at),
            "ingested_at": _database_utc(source.ingested_at),
            "available_at": _database_utc(source.available_at),
            "tickers": tickers,
            "topics": annotation.get("topics", []),
            "country": annotation.get("country", "VN"),
            # Legacy base annotations may carry these values; newly written
            # versions prefer the immutable event-version payload.
            "supersedes": (
                list(event.supersedes)
                if event is not None
                else annotation.get("supersedes", [])
            ),
            "related_document_ids": (
                list(event.related_document_ids)
                if event is not None
                else annotation.get("related_document_ids", [])
            ),
            "retention": source.retention,
            "event_id": event.event_id if event else None,
            "event_type": event.event_type if event else None,
            "event_at": _database_utc(event.event_at) if event else None,
            "effective_from": _database_utc(event.effective_from) if event else None,
            "effective_to": _database_utc(event.effective_to) if event else None,
            "event_status": event.status if event else "unknown",
            "event_status_quote": event.status_quote if event else None,
            "annotation_known_at": _database_utc(event.known_at) if event else None,
        }
        return NewsDocument.model_validate(payload)

    def load_documents(self, snapshot_id: str | None = None) -> list[NewsDocument]:
        """Load current immutable documents or validate and load an exact snapshot."""

        if snapshot_id is None:
            now = datetime.now(UTC)
            rows = self.session.execute(
                select(NewsDocumentRecord, SourceDocumentRecord)
                .join(
                    SourceDocumentRecord,
                    NewsDocumentRecord.source_document_id == SourceDocumentRecord.id,
                )
                .order_by(SourceDocumentRecord.available_at, SourceDocumentRecord.id)
            ).all()
            return [
                self._document_from_rows(source, news, self._event_for(news.id, now), current=True)
                for news, source in rows
            ]

        snapshot = self.session.get(DatasetSnapshotRecord, snapshot_id)
        if snapshot is None or snapshot.status != "published":
            raise NewsSnapshotNotFound(f"published news snapshot was not found: {snapshot_id}")
        memberships = list(
            self.session.scalars(
                select(SnapshotNewsDocumentRecord)
                .where(SnapshotNewsDocumentRecord.snapshot_id == snapshot_id)
                .order_by(SnapshotNewsDocumentRecord.document_id)
            ).all()
        )
        if not memberships and snapshot.content_hash != _snapshot_hash(snapshot.as_of, []):
            raise ValueError("news snapshot manifest is missing or corrupt")
        items = [_record_manifest_item(item) for item in memberships]
        if _snapshot_hash(snapshot.as_of, items) != snapshot.content_hash:
            raise ValueError("news snapshot manifest hash is invalid")
        result: list[NewsDocument] = []
        for membership in memberships:
            news = self.session.get(NewsDocumentRecord, membership.document_id)
            source = self.session.get(SourceDocumentRecord, membership.document_id)
            if news is None or source is None:
                raise ValueError("news snapshot references a missing immutable document")
            event = (
                self.session.get(NewsEventVersionRecord, membership.event_version_id)
                if membership.event_version_id
                else None
            )
            if membership.event_version_id and event is None:
                raise ValueError("news snapshot references a missing event annotation")
            snapshot_as_of = _database_utc(snapshot.as_of)
            event_known_at = _database_utc(event.known_at) if event else None
            pinned_known_at = _database_utc(membership.event_known_at)
            if event is not None and (
                event_known_at is None
                or snapshot_as_of is None
                or event_known_at > snapshot_as_of
                or (pinned_known_at is not None and pinned_known_at != event_known_at)
            ):
                raise ValueError("news snapshot contains an event annotation known after as_of")
            if event is None and pinned_known_at is not None:
                raise ValueError("news snapshot pins event knowledge-time without an event version")
            if (
                source.content_hash != membership.content_hash
                or source.source_content_hash != membership.source_content_hash
                or news.annotation_hash != membership.annotation_hash
                or (event.id if event else None) != membership.event_version_id
                or (pinned_known_at is not None and pinned_known_at != event_known_at)
                or _database_utc(source.published_at) != _database_utc(membership.published_at)
                or _database_utc(source.updated_at) != _database_utc(membership.updated_at)
                or _database_utc(source.first_seen_at) != _database_utc(membership.first_seen_at)
                or _database_utc(source.ingested_at) != _database_utc(membership.ingested_at)
                or _database_utc(source.available_at) != _database_utc(membership.available_at)
            ):
                raise ValueError("news snapshot no longer matches its pinned source version")
            result.append(self._document_from_rows(source, news, event))
        return result

    def _event_for(
        self, document_id: str, boundary: datetime
    ) -> NewsEventVersionRecord | None:
        if boundary.tzinfo is None or boundary.utcoffset() is None:
            raise ValueError("event annotation boundary must be timezone-aware")
        return self.session.scalars(
            select(NewsEventVersionRecord)
            .where(
                NewsEventVersionRecord.document_id == document_id,
                NewsEventVersionRecord.known_at <= utc(boundary),
            )
            .order_by(NewsEventVersionRecord.known_at.desc(), NewsEventVersionRecord.id)
        ).first()

    def freeze_snapshot(
        self,
        as_of: datetime,
        document_ids: list[str] | None = None,
    ) -> str:
        """Create or reuse a manifest of documents available by an aware as-of time."""

        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("snapshot as_of must be timezone-aware")
        boundary = utc(as_of)
        query = (
            select(NewsDocumentRecord, SourceDocumentRecord)
            .join(
                SourceDocumentRecord,
                NewsDocumentRecord.source_document_id == SourceDocumentRecord.id,
            )
            .order_by(SourceDocumentRecord.id)
        )
        if document_ids is not None:
            normalized_ids = list(dict.fromkeys(document_ids))
            query = query.where(SourceDocumentRecord.id.in_(normalized_ids))
        else:
            query = query.where(SourceDocumentRecord.available_at <= boundary)
        rows = self.session.execute(query).all()
        if document_ids is not None:
            found_ids = {source.id for _, source in rows}
            missing = set(document_ids) - found_ids
            if missing:
                raise ValueError(f"unknown news document IDs: {', '.join(sorted(missing))}")
            after = [
                source.id for _, source in rows if _database_utc(source.available_at) > boundary
            ]
            if after:
                raise ValueError("news documents were not available by snapshot as_of")

        memberships: list[SnapshotNewsDocumentRecord] = []
        for news, source in rows:
            event = self._event_for(news.id, boundary)
            membership = SnapshotNewsDocumentRecord(
                snapshot_id="pending",
                document_id=news.id,
                content_hash=source.content_hash,
                source_content_hash=source.source_content_hash,
                annotation_hash=news.annotation_hash,
                event_version_id=event.id if event else None,
                event_known_at=event.known_at if event else None,
                published_at=source.published_at,
                updated_at=source.updated_at,
                first_seen_at=source.first_seen_at,
                ingested_at=source.ingested_at,
                available_at=source.available_at,
            )
            memberships.append(membership)
        return self._publish_snapshot(boundary, memberships)

    def _publish_snapshot(
        self, boundary: datetime, memberships: list[SnapshotNewsDocumentRecord]
    ) -> str:
        manifest_hash = _snapshot_hash(
            boundary, [_record_manifest_item(row) for row in memberships]
        )
        snapshot_id = f"news-{manifest_hash}"
        # A chat may freeze without saving articles. Ensure two readers or an
        # RSS writer cannot allocate the same (slug, max(version) + 1).
        self._lock_writes()
        existing = self.session.get(DatasetSnapshotRecord, snapshot_id)
        if existing is not None:
            if existing.status != "published" or existing.content_hash != manifest_hash:
                raise ValueError("news snapshot ID already exists with different content")
            return snapshot_id
        by_hash = self.session.scalar(
            select(DatasetSnapshotRecord).where(DatasetSnapshotRecord.content_hash == manifest_hash)
        )
        if by_hash is not None:
            return by_hash.id
        version = (
            self.session.scalar(
                select(func.max(DatasetSnapshotRecord.version)).where(
                    DatasetSnapshotRecord.slug == "news"
                )
            )
            or 0
        ) + 1
        snapshot = DatasetSnapshotRecord(
            id=snapshot_id,
            slug="news",
            version=version,
            as_of=boundary,
            content_hash=manifest_hash,
            status="published",
            created_at=datetime.now(UTC),
        )
        self.session.add(snapshot)
        self.session.flush()
        for membership in memberships:
            membership.snapshot_id = snapshot_id
            self.session.add(membership)
        self.session.flush()
        return snapshot_id
