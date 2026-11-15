"""Canonical SQLAlchemy records for source documents and frozen news snapshots."""

from __future__ import annotations

from datetime import datetime

from app.db.models import Base
from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column


class NewsSourceRecord(Base):
    __tablename__ = "news_sources"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(256))
    source_type: Mapped[str] = mapped_column(String(16))
    origin_group: Mapped[str] = mapped_column(String(128), index=True)
    domains: Mapped[list[str]] = mapped_column(JSON)
    retention_policy: Mapped[str] = mapped_column(String(24), default="excerpt")


class SourceDocumentRecord(Base):
    """Immutable source text, URL and source-time boundaries for one revision."""

    __tablename__ = "source_documents"
    __table_args__ = (
        UniqueConstraint("source_id", "canonical_url", "source_content_hash"),
        Index("ix_source_documents_available", "available_at"),
        Index("ix_source_documents_publisher", "source_id", "published_at"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    source_id: Mapped[str] = mapped_column(
        ForeignKey("news_sources.id", ondelete="RESTRICT"), index=True
    )
    canonical_url: Mapped[str] = mapped_column(String(2048))
    title: Mapped[str] = mapped_column(String(1000))
    text: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    source_content_hash: Mapped[str] = mapped_column(String(64), index=True)
    artifact_uri: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True, nullable=True
    )
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    retention: Mapped[str] = mapped_column(String(16))


class NewsDocumentRecord(Base):
    """Query-facing annotation payload linked to one canonical source document."""

    __tablename__ = "news_documents"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    source_document_id: Mapped[str] = mapped_column(
        ForeignKey("source_documents.id", ondelete="RESTRICT"), unique=True
    )
    annotation_payload: Mapped[dict[str, object]] = mapped_column(JSON)
    annotation_hash: Mapped[str] = mapped_column(String(64))


class NewsEventVersionRecord(Base):
    """Explicit event/date/status annotations derived from the document text."""

    __tablename__ = "news_event_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "annotation_hash"),
        Index("ix_news_event_versions_event", "event_id"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("news_documents.id", ondelete="RESTRICT"), index=True
    )
    event_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    event_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(24))
    status_quote: Mapped[str | None] = mapped_column(Text, nullable=True)
    known_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    supersedes: Mapped[list[str]] = mapped_column(JSON)
    related_document_ids: Mapped[list[str]] = mapped_column(JSON)
    annotation_hash: Mapped[str] = mapped_column(String(64))


class SnapshotNewsDocumentRecord(Base):
    """Exact source and annotation versions pinned by a dataset snapshot."""

    __tablename__ = "snapshot_news_documents"
    __table_args__ = (Index("ix_snapshot_news_documents_document", "document_id"),)

    snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("dataset_snapshots.id", ondelete="RESTRICT"), primary_key=True
    )
    document_id: Mapped[str] = mapped_column(
        ForeignKey("news_documents.id", ondelete="RESTRICT"), primary_key=True
    )
    content_hash: Mapped[str] = mapped_column(String(64))
    source_content_hash: Mapped[str] = mapped_column(String(64))
    annotation_hash: Mapped[str] = mapped_column(String(64))
    event_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("news_event_versions.id", ondelete="RESTRICT"), nullable=True
    )
    # The event annotation's knowledge-time boundary is duplicated into the
    # manifest so the pinned version can be checked and replayed exactly.
    event_known_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NewsInstrumentRecord(Base):
    """Canonical issuer links; annotation payload still pins ticker text per snapshot."""

    __tablename__ = "news_instruments"
    document_id: Mapped[str] = mapped_column(
        ForeignKey("news_documents.id", ondelete="RESTRICT"), primary_key=True
    )
    instrument_id: Mapped[str] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT"), primary_key=True
    )
    mention_type: Mapped[str] = mapped_column(String(32))
