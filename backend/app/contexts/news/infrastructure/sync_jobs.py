"""Durable jobs for mirroring immutable News revisions. No network I/O under locks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.contexts.news.infrastructure.models import (
    NewsDocumentRecord as Document,
)
from app.contexts.news.infrastructure.models import (
    NewsSyncRecord as Job,
)
from app.contexts.news.infrastructure.models import (
    SourceDocumentRecord as Source,
)
from sqlalchemy import and_, distinct, func, literal, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session


def _now() -> datetime:
    return datetime.now(UTC)


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class LeaseLost(RuntimeError):
    """A new attempt owns the job or the current lease expired."""


@dataclass(frozen=True)
class SyncItem:
    document_id: str
    model_version: str
    token: str
    source: Source
    annotations: dict
    object_key: str | None
    chunk_count: int | None
    indexed_at: datetime | None
    related_revision: str | None = None


class SyncJobs:
    """Short transactions. The queue is derived from committed News IDs, never Chat snapshots."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        model_version: str,
        *,
        clock: Callable[[], datetime] = _now,
    ):
        if not model_version.strip() or len(model_version) > 256:
            raise ValueError("Invalid News embedding profile")
        self.factory = session_factory
        self.model_version = model_version
        self.clock = clock

    def _match(self):
        return and_(Job.document_id == Document.id, Job.model_version == self.model_version)

    def backfill(self, limit: int = 100) -> int:
        """Insert missing IDs only, including articles arriving while older batches are indexed."""
        if limit <= 0:
            raise ValueError("Backfill limit must be positive")
        rows = (
            select(
                Document.id,
                literal(self.model_version),
                literal("pending"),
                literal(0),
                literal(self.clock()),
            )
            .where(~select(Job.document_id).where(self._match()).exists())
            .order_by(Document.id)
            .limit(limit)
        )
        with self.factory() as db, db.begin():
            insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
            stmt = (
                insert(Job)
                .from_select(
                    ["document_id", "model_version", "status", "attempts", "next_attempt_at"],
                    rows,
                )
                .on_conflict_do_nothing(index_elements=[Job.document_id, Job.model_version])
                .returning(Job.document_id)
            )
            return len(db.scalars(stmt).all())

    def claim(
        self, lease_seconds: int = 600, *, audit_after_seconds: int | None = 86400
    ) -> SyncItem | None:
        if lease_seconds <= 0:
            raise ValueError("Lease duration must be positive")
        now = self.clock()
        available = (
            select(Job)
            .where(
                Job.model_version == self.model_version,
                or_(Job.lease_until.is_(None), Job.lease_until <= now),
            )
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        with self.factory() as db, db.begin():
            job = db.scalar(
                available.where(
                    Job.status.in_(["pending", "retry"]), Job.next_attempt_at <= now
                ).order_by(Job.next_attempt_at, Job.document_id)
            )
            if job is None and audit_after_seconds is not None:
                cutoff = now - timedelta(seconds=audit_after_seconds)
                job = db.scalar(
                    available.where(Job.status == "complete", Job.verified_at <= cutoff).order_by(
                        Job.verified_at, Job.document_id
                    )
                )
            if job is None:
                return None
            job.lease_token = uuid4().hex
            job.lease_until = now + timedelta(seconds=lease_seconds)
            source, annotations = db.execute(
                select(Source, Document.annotation_payload)
                .join(Document, Document.source_document_id == Source.id)
                .where(Document.id == job.document_id)
            ).one()
            # Same retained text may have a different publication date or source hash.
            related = db.scalar(
                select(Job.document_id)
                .join(Document, Document.id == Job.document_id)
                .join(Source, Source.id == Document.source_document_id)
                .where(
                    Job.model_version == self.model_version,
                    Job.status == "complete",
                    Job.document_id != job.document_id,
                    Source.canonical_url == source.canonical_url,
                    Source.content_hash == source.content_hash,
                )
                .order_by(Job.verified_at.desc())
                .limit(1)
            )
            # Detach before commit so workers with expire_on_commit=True can read fields.
            db.expunge(source)
            for name in (
                "published_at",
                "updated_at",
                "first_seen_at",
                "available_at",
                "ingested_at",
            ):
                setattr(source, name, _utc(getattr(source, name)))
            return SyncItem(
                job.document_id,
                job.model_version,
                job.lease_token,
                source,
                annotations,
                job.object_key,
                job.chunk_count,
                _utc(job.indexed_at),
                related,
            )

    def _owned(self, db: Session, item: SyncItem) -> Job:
        job = db.scalar(
            select(Job)
            .where(
                Job.document_id == item.document_id,
                Job.model_version == self.model_version,
                Job.lease_token == item.token,
                Job.lease_until > self.clock(),
            )
            .with_for_update()
        )
        if job is None or self.model_version != item.model_version:
            raise LeaseLost(item.document_id)
        return job

    def renew(self, item: SyncItem, seconds: int) -> None:
        """Long primary documents can take more than one lease across batches."""
        with self.factory() as db, db.begin():
            job = self._owned(db, item)
            job.lease_until = self.clock() + timedelta(seconds=seconds)

    def mark_stored(self, item: SyncItem, object_key: str) -> None:
        """Record a verified object before chunking, without releasing the embedding lease."""
        if not object_key or len(object_key) > 1024:
            raise ValueError("Invalid object key")
        with self.factory() as db, db.begin():
            job = self._owned(db, item)
            if job.object_key != object_key:
                job.stored_at = self.clock()
                job.object_key = object_key

    def complete(self, item: SyncItem, chunk_count: int) -> None:
        if chunk_count < 1:
            raise ValueError("At least one indexed chunk is required")
        with self.factory() as db, db.begin():
            job = self._owned(db, item)
            if job.stored_at is None or not job.object_key:
                raise ValueError("Cannot publish vectors before the object is verified")
            job.status = "complete"
            job.verified_at = self.clock()
            job.indexed_at = job.indexed_at or job.verified_at
            job.chunk_count = chunk_count
            job.attempts = 0
            job.last_error = job.lease_until = job.lease_token = None

    def fail(self, item: SyncItem, error: Exception) -> None:
        """Retry forever with a capped delay. Exception messages may contain credentials."""
        with self.factory() as db, db.begin():
            try:
                job = self._owned(db, item)
            except LeaseLost:
                return
            job.status = "retry"
            job.last_error = type(error).__name__[:128]
            delay = min(3600, 5 * 2 ** min(job.attempts, 10))
            job.attempts += 1
            job.next_attempt_at = self.clock() + timedelta(seconds=delay)
            job.lease_until = job.lease_token = None

    def status(self) -> dict[str, int]:
        """One consistent view, including revisions not yet picked up by backfill."""
        count = func.count()
        completed = Job.status == "complete"
        with self.factory() as db:
            row = (
                db.execute(
                    select(
                        func.count(distinct(Source.canonical_url)).label("articles"),
                        count.label("versions"),
                        count.filter(Job.stored_at.is_not(None)).label("object_ready"),
                        count.filter(completed).label("complete"),
                        count.filter(or_(Job.status.is_(None), Job.status == "pending")).label(
                            "pending"
                        ),
                        count.filter(Job.status == "retry").label("retry"),
                        count.filter(Job.lease_until > self.clock()).label("leased"),
                        func.coalesce(func.sum(Job.chunk_count).filter(completed), 0).label(
                            "chunks"
                        ),
                    )
                    .select_from(Document)
                    .join(Source, Source.id == Document.source_document_id)
                    .outerjoin(Job, self._match())
                )
                .mappings()
                .one()
            )
            return dict(row)
