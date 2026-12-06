"""Typed news records and requests used by retrieval and evidence responses."""

from __future__ import annotations

from datetime import UTC, date, datetime
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

NewsSourceType = Literal["primary", "media"]
NewsEventStatus = Literal["announced", "active", "completed", "cancelled", "retracted", "unknown"]
NewsClaimStatus = Literal["reported", "confirmed", "disputed", "insufficient"]
NewsClaimType = Literal["fact", "hypothesis"]
NewsRetention = Literal["excerpt", "full"]
NewsWindowBasis = Literal["activity", "publication", "update"]


def content_sha256(text: str) -> str:
    """Return the stable lowercase SHA-256 hash for exact retained source text."""
    return sha256(text.encode("utf-8")).hexdigest()


def _as_aware_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.utcoffset() is None:
        raise ValueError("News timestamps must include a timezone.")
    return value.astimezone(UTC)


def _safe_http_url(value: str) -> str:
    candidate = value.strip()
    if "://" not in candidate:
        raise ValueError("canonical_url must be an explicit HTTP(S) URL.")
    parts = urlsplit(candidate)
    try:
        valid_port = parts.port is None or 1 <= parts.port <= 65535
    except ValueError:
        valid_port = False
    if (
        parts.scheme.lower() not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or not valid_port
    ):
        raise ValueError("canonical_url must be a valid HTTP(S) URL without credentials.")
    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path, parts.query, parts.fragment))


class NewsDocument(BaseModel):
    """A source document revision with publication and knowledge-time metadata."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=256)
    source_id: str = Field(min_length=1, max_length=256)
    source_name: str = Field(min_length=1, max_length=256)
    source_type: NewsSourceType
    origin_group: str = ""
    canonical_url: str = Field(min_length=1, max_length=2048)
    title: str = Field(min_length=1, max_length=1000)
    text: str = Field(min_length=1)
    content_hash: str = ""
    source_content_hash: str = ""
    published_at: datetime | None = None
    updated_at: datetime | None = None
    first_seen_at: datetime
    ingested_at: datetime
    available_at: datetime
    annotation_known_at: datetime | None = None
    tickers: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    country: str = "VN"
    event_id: str | None = None
    event_type: str | None = None
    event_at: datetime | None = None
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    event_status: NewsEventStatus = "unknown"
    event_status_quote: str | None = Field(default=None, max_length=1000)
    supersedes: list[str] = Field(default_factory=list)
    related_document_ids: list[str] = Field(default_factory=list)
    retention: NewsRetention = "full"

    @field_validator(
        "published_at",
        "updated_at",
        "first_seen_at",
        "ingested_at",
        "available_at",
        "annotation_known_at",
        "event_at",
        "effective_from",
        "effective_to",
        mode="after",
    )
    @classmethod
    def timestamps_are_aware_utc(cls, value: datetime | None) -> datetime | None:
        return _as_aware_utc(value)

    @field_validator("tickers", mode="before")
    @classmethod
    def normalize_tickers(cls, value: object) -> object:
        if not isinstance(value, list | tuple | set):
            return value
        return list(dict.fromkeys(str(item).strip().upper() for item in value if str(item).strip()))

    @field_validator("topics", mode="before")
    @classmethod
    def normalize_topics(cls, value: object) -> object:
        if not isinstance(value, list | tuple | set):
            return value
        return list(
            dict.fromkeys(str(item).strip().casefold() for item in value if str(item).strip())
        )

    @model_validator(mode="after")
    def complete_document_identity(self) -> NewsDocument:
        if not self.origin_group:
            object.__setattr__(self, "origin_group", self.source_id)
        if self.annotation_known_at is None and (
            self.event_id
            or self.event_type
            or self.event_at
            or self.effective_from
            or self.effective_to
            or self.event_status != "unknown"
            or self.event_status_quote
            or self.supersedes
            or self.related_document_ids
        ):
            object.__setattr__(self, "annotation_known_at", self.ingested_at)
        safe_url = _safe_http_url(self.canonical_url)
        if safe_url != self.canonical_url:
            object.__setattr__(self, "canonical_url", safe_url)
        calculated_hash = content_sha256(self.text)
        if not self.content_hash:
            object.__setattr__(self, "content_hash", calculated_hash)
        elif self.content_hash.casefold() != calculated_hash:
            raise ValueError("content_hash must be SHA-256 of the retained text.")
        if not self.source_content_hash:
            object.__setattr__(self, "source_content_hash", self.content_hash)
        elif len(self.source_content_hash) != 64 or any(
            char not in "0123456789abcdefABCDEF" for char in self.source_content_hash
        ):
            raise ValueError("source_content_hash must be a 64-character SHA-256 digest.")
        if self.event_status_quote and self.event_status_quote not in self.text:
            raise ValueError("event_status_quote must be an exact substring of retained text.")
        if self.effective_from and self.effective_to and self.effective_to < self.effective_from:
            raise ValueError("effective_to must be at or after effective_from.")
        return self


class NewsEvidence(BaseModel):
    """An exact, offset-addressed quotation from one source revision."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_document_id: str
    source_hash: str
    source_content_hash: str = ""
    url: str
    source_url: str
    source: str
    published_at: datetime | None = None
    updated_at: datetime | None = None
    available_at: datetime
    annotation_known_at: datetime | None = None
    quote: str = Field(min_length=1)
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)
    evidence_ids: list[str] = Field(default_factory=list)
    status: NewsClaimStatus = "reported"
    event_id: str | None = None
    event_status: NewsEventStatus = "unknown"
    event_status_quote: str | None = None
    effective_from: datetime | None = None
    effective_to: datetime | None = None

    @field_validator(
        "published_at",
        "updated_at",
        "available_at",
        "annotation_known_at",
        "effective_from",
        "effective_to",
        mode="after",
    )
    @classmethod
    def timestamps_are_aware_utc(cls, value: datetime | None) -> datetime | None:
        return _as_aware_utc(value)

    @model_validator(mode="after")
    def span_matches_quote_length(self) -> NewsEvidence:
        if self.char_end - self.char_start != len(self.quote):
            raise ValueError("Evidence character offsets must span the exact quote.")
        return self


class NewsClaim(BaseModel):
    """One answer claim and the source spans that support its wording."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    statement: str
    claim_type: NewsClaimType = "fact"
    status: NewsClaimStatus = "reported"
    support_status: NewsClaimStatus = "reported"
    ticker: str | None = None
    event_id: str | None = None
    source_url: str | None = None
    source: str | None = None
    published_at: datetime | None = None
    updated_at: datetime | None = None
    annotation_known_at: datetime | None = None
    event_status: NewsEventStatus = "unknown"
    event_status_quote: str | None = None
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    evidence: list[NewsEvidence] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)

    @field_validator("ticker", mode="before")
    @classmethod
    def normalize_ticker(cls, value: object) -> object:
        return str(value).strip().upper() if value else value

    @field_validator(
        "published_at",
        "updated_at",
        "annotation_known_at",
        "effective_from",
        "effective_to",
        mode="after",
    )
    @classmethod
    def timestamps_are_aware_utc(cls, value: datetime | None) -> datetime | None:
        return _as_aware_utc(value)

    @model_validator(mode="after")
    def evidence_controls_claim_status(self) -> NewsClaim:
        if not self.evidence and self.status != "insufficient":
            object.__setattr__(self, "status", "insufficient")
            object.__setattr__(self, "support_status", "insufficient")
        ids = list(dict.fromkeys(item for item in self.evidence_ids if item))
        for item in self.evidence:
            ids.extend(item.evidence_ids)
        object.__setattr__(self, "evidence_ids", list(dict.fromkeys(ids)))
        return self


class NewsQueryFocus(BaseModel):
    """Internal search metadata, not an assertion that an event occurred."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    subject_groups: tuple[tuple[str, ...], ...] = ()
    verification: bool = False
    amount_literals: tuple[str, ...] = ()
    event_groups: tuple[tuple[str, ...], ...] = ()
    search_queries: tuple[str, ...] = ()
    required_phrases: tuple[str, ...] = ()
    required_topic_groups: tuple[tuple[str, ...], ...] = ()
    event_anchors: tuple[str, ...] = ()
    corrected_subject: str | None = None
    fallback_search_query: str | None = Field(default=None, max_length=500)
    require_topic_passage: bool = False


class NewsQuery(BaseModel):
    """Bounded news request with a strict point-in-time and publication window."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    question: str = Field(min_length=1, max_length=4000)
    tickers: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    source_ids: tuple[str, ...] = ()
    as_of: datetime
    window_start: datetime
    window_end: datetime
    explicit_window: bool = False
    window_basis: NewsWindowBasis = "activity"
    requested_day: date | None = None
    mode: Literal["live", "snapshot"] = "snapshot"
    snapshot_id: str | None = None
    top_k: int = Field(default=8, ge=1, le=50)
    include_background: bool = True
    prior_publication_cutoff: datetime | None = None
    # Internal typed-planner handoff. Legacy callers omit these fields.
    request_operation: (
        Literal["latest", "verify", "evolution", "impact", "compare_previous_read"] | None
    ) = None
    compare_previous: bool = False
    unverified_hints: list[str] = Field(default_factory=list)
    search_focus: NewsQueryFocus | None = None
    semantic_ranking: bool = False

    @field_validator("as_of", "window_start", "window_end", mode="after")
    @classmethod
    def timestamps_are_aware_utc(cls, value: datetime) -> datetime:
        return _as_aware_utc(value)  # type: ignore[return-value]

    @field_validator("prior_publication_cutoff", mode="after")
    @classmethod
    def prior_cutoff_is_aware_utc(cls, value: datetime | None) -> datetime | None:
        return _as_aware_utc(value) if value is not None else None

    @field_validator("tickers", mode="before")
    @classmethod
    def normalize_tickers(cls, value: object) -> object:
        if not isinstance(value, list | tuple | set):
            return value
        return list(dict.fromkeys(str(item).strip().upper() for item in value if str(item).strip()))

    @field_validator("topics", "keywords", mode="before")
    @classmethod
    def normalize_terms(cls, value: object) -> object:
        if not isinstance(value, list | tuple | set):
            return value
        return list(
            dict.fromkeys(str(item).strip().casefold() for item in value if str(item).strip())
        )

    @model_validator(mode="after")
    def validate_temporal_bounds(self) -> NewsQuery:
        if self.window_end < self.window_start:
            raise ValueError("window_end must be at or after window_start.")
        if self.window_end > self.as_of:
            raise ValueError("window_end cannot be after as_of.")
        if self.prior_publication_cutoff is not None and (
            self.prior_publication_cutoff > self.as_of or self.mode != "snapshot"
        ):
            raise ValueError("Prior event status requires an as-of saved corpus.")
        return self
