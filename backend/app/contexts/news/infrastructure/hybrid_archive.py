"""Metadata-only archive reads and late materialization for opt-in hybrid retrieval."""

from __future__ import annotations

import unicodedata
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from app.contexts.news.application.planner import resolve_tickers
from app.contexts.news.domain.models import NewsQuery, content_sha256
from app.contexts.news.infrastructure.artifacts import sha256_json, utc
from app.contexts.news.infrastructure.models import NewsDocumentRecord as News
from app.contexts.news.infrastructure.models import NewsEventVersionRecord as Event
from app.contexts.news.infrastructure.models import NewsSourceRecord
from app.contexts.news.infrastructure.models import NewsSyncRecord as Job
from app.contexts.news.infrastructure.models import SnapshotNewsDocumentRecord as Member
from app.contexts.news.infrastructure.models import SourceDocumentRecord as Source
from app.contexts.news.infrastructure.repository import (
    NewsSnapshotNotFound,
    SqlAlchemyNewsRepository,
    _database_utc,
    _record_manifest_item,
    _snapshot_hash,
)
from app.contexts.news.infrastructure.retrieval import (
    _apply_supersession,
    _deduplicate_versions,
    _event_status_resolution,
    _exact_status_quote,
    _is_effective_background,
    _query_terms,
    _tokens,
    passage_matches_ticker,
)
from app.contexts.news.infrastructure.sources import is_article_url
from app.db.models import DatasetSnapshotRecord
from sqlalchemy import (
    Connection,
    Engine,
    Text,
    and_,
    any_,
    case,
    cast,
    func,
    literal,
    literal_column,
    or_,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session, defer


@dataclass(frozen=True, slots=True)
class ArchiveMetadata:
    """For selection only. Evidence must come from a validated NewsDocument."""

    id: str
    title: str
    source_id: str
    canonical_url: str
    content_hash: str
    source_content_hash: str
    published_at: datetime | None
    updated_at: datetime | None
    first_seen_at: datetime
    ingested_at: datetime
    available_at: datetime
    tickers: tuple[str, ...]
    topics: tuple[str, ...]
    event_id: str | None
    event_status: str
    event_status_quote: str | None
    effective_from: datetime | None
    effective_to: datetime | None
    supersedes: tuple[str, ...]
    related_document_ids: tuple[str, ...]
    event_version_id: str | None
    _bind: Connection | Engine | Session = field(repr=False, compare=False)

    def _reader(self):
        return nullcontext(self._bind) if isinstance(self._bind, Session) else Session(self._bind)

    def materialize(self):
        """Live collector reuses only a current document from a matching URL."""
        with self._reader() as db:
            source = db.get(Source, self.id)
            news = db.get(News, self.id)
            event = db.get(Event, self.event_version_id) if self.event_version_id else None
            if not source or not news or (self.event_version_id and not event):
                raise ValueError("missing cached news revision")
            if (
                source.content_hash != self.content_hash
                or source.source_content_hash != self.source_content_hash
            ):
                raise ValueError("cached news revision changed")
            return SqlAlchemyNewsRepository(db)._document_from_rows(
                source, news, event, current=True
            )

    def policy_candidates(self, reference):
        """Prune unrelated full-text reads before the collector's policy regex."""
        prefix = reference.rsplit("/", 1)[0]
        with self._reader() as db:
            return set(db.scalars(select(Source.id).where(Source.text.contains(prefix))))

    @property
    def text(self) -> str:
        # Live Discovery may inspect a cached URL or an exact event-status quote.
        # Never retain the body, or leave a DB transaction open across an HTTP await.
        statement = select(Source.text).where(Source.id == self.id)
        with self._reader() as db:
            body = db.scalar(statement)
        if body is None or content_sha256(body) != self.content_hash:
            raise ValueError("news source hash mismatch")
        return body


def _required_time(stamp) -> datetime:
    result = _database_utc(stamp)
    if result is None:
        raise ValueError("missing news timestamp")
    return result


def _metadata(bind, source, news, event):
    annotation = news.annotation_payload
    if sha256_json(annotation) != news.annotation_hash:
        raise ValueError("news annotation hash mismatch")
    return ArchiveMetadata(
        source.id,
        source.title,
        source.source_id,
        source.canonical_url,
        source.content_hash,
        source.source_content_hash,
        _database_utc(source.published_at),
        _database_utc(source.updated_at),
        _required_time(source.first_seen_at),
        _required_time(source.ingested_at),
        _required_time(source.available_at),
        tuple(annotation.get("tickers", ())),
        tuple(annotation.get("topics", ())),
        event.event_id if event else None,
        event.status if event else "unknown",
        event.status_quote if event else None,
        _database_utc(event.effective_from) if event else None,
        _database_utc(event.effective_to) if event else None,
        tuple(event.supersedes if event else annotation.get("supersedes", ())),
        tuple(event.related_document_ids if event else annotation.get("related_document_ids", ())),
        event.id if event else None,
        bind,
    )


def _current(boundary):
    ranked = (
        select(
            Event.document_id,
            Event.id,
            func.row_number()
            .over(partition_by=Event.document_id, order_by=(Event.known_at.desc(), Event.id))
            .label("rn"),
        )
        .where(Event.known_at <= boundary)
        .subquery()
    )
    return (
        select(Source, News, Event)
        .join_from(Source, News, News.source_document_id == Source.id)
        .outerjoin(ranked, and_(ranked.c.document_id == News.id, ranked.c.rn == 1))
        .outerjoin(Event, Event.id == ranked.c.id)
        .options(defer(Source.text, raiseload=True))
    )


def _member(source, news, event):
    return Member(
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


def _check_member(as_of, member, source, news, event):
    if source is None or news is None or source.id != news.id:
        raise ValueError("snapshot references a missing immutable document")
    if event and (event.document_id != news.id or _required_time(event.known_at) > as_of):
        raise ValueError("snapshot references an invalid event")
    actual = _member(source, news, event)
    if member.event_known_at is None:
        actual.event_known_at = None  # Older manifests did not pin this optional field.
    if _record_manifest_item(actual) != _record_manifest_item(member):
        raise ValueError("snapshot no longer matches the pinned version")


def _pinned(snapshot_id):
    return (
        select(Member, Source, News, Event)
        .outerjoin_from(Member, News, Member.document_id == News.id)
        .outerjoin(Source, News.source_document_id == Source.id)
        .outerjoin(Event, Member.event_version_id == Event.id)
        .where(Member.snapshot_id == snapshot_id)
        .options(defer(Source.text, raiseload=True))
        .order_by(Member.document_id)
    )


def _status_outside_issuer(document, query: NewsQuery) -> bool:
    # passage_matches_ticker only needs the headline to corroborate the quote.
    return bool(
        document.event_status_quote
        and not query.include_background
        and len(query.tickers) == 1
        and not passage_matches_ticker(
            document, document.event_status_quote, query.tickers[0], query.question
        )
    )


def _window(query):
    start = (
        query.window_start
        if query.explicit_window
        else min(query.window_start, query.as_of - timedelta(days=30))
    )
    updated = case((Source.updated_at > Source.published_at, Source.updated_at))
    anchor = {
        "publication": Source.published_at,
        "update": updated,
        "activity": func.coalesce(updated, Source.published_at),
    }[query.window_basis]
    end = anchor < query.window_end if query.explicit_window else anchor <= query.window_end
    return and_(anchor >= start, end)


class HybridArchive(SqlAlchemyNewsRepository):
    """Keep the full immutable snapshot even when only a few revisions reach Gemini."""

    _scope = None

    def _ids(self, column, ids):
        # One array parameter avoids the PostgreSQL bind-count limit on large snapshots.
        if self.session.get_bind().dialect.name == "postgresql":
            return column == any_(literal(list(ids), type_=ARRAY(Text)))
        return column.in_(ids)

    def freeze_snapshot(self, as_of, document_ids=None):
        boundary = utc(as_of)
        query = _current(boundary).where(Source.available_at <= boundary)
        if document_ids is not None:
            query = query.where(self._ids(Source.id, document_ids))
        members = [_member(*row) for row in self.session.execute(query.order_by(Source.id))]
        if document_ids is not None and len(set(document_ids)) != len(members):
            raise ValueError("unknown or unavailable news documents")
        return self._publish_snapshot(boundary, members)

    def _snapshot(self, snapshot_id):
        snapshot = self.session.get(DatasetSnapshotRecord, snapshot_id)
        if not snapshot or snapshot.slug != "news" or snapshot.status != "published":
            raise NewsSnapshotNotFound(snapshot_id)
        return snapshot

    def load_documents(self, snapshot_id=None):
        bind = self.session.get_bind()
        if snapshot_id is None:
            query = _current(datetime.now(UTC)).order_by(Source.available_at, Source.id)
            return [_metadata(bind, *row) for row in self.session.execute(query)]
        snapshot = self._snapshot(snapshot_id)
        documents, items = [], []
        for member, source, news, event in self.session.execute(_pinned(snapshot_id)):
            _check_member(_required_time(snapshot.as_of), member, source, news, event)
            items.append(_record_manifest_item(member))
            documents.append(_metadata(bind, source, news, event))
        if _snapshot_hash(snapshot.as_of, items) != snapshot.content_hash:
            raise ValueError("invalid snapshot manifest")
        return documents

    def candidates(self, query: NewsQuery, snapshot_id: str) -> list[ArchiveMetadata]:
        if self._scope and self._scope[:2] == (query, snapshot_id):
            return list(self._scope[2])
        snapshot = self._snapshot(snapshot_id)
        items = self.session.scalars(select(Member).where(Member.snapshot_id == snapshot_id))
        if (
            _snapshot_hash(snapshot.as_of, [_record_manifest_item(m) for m in items])
            != snapshot.content_hash
        ):
            raise ValueError("invalid snapshot manifest")

        bind = self.session.get_bind()
        window = _window(query)
        ticker_filter = bool(query.tickers)
        match = literal(True)
        if ticker_filter and bind.dialect.name == "postgresql":
            match = cast(News.annotation_payload["tickers"], JSONB).has_any(
                literal(query.tickers, type_=ARRAY(Text))
            )
        statement = (
            _pinned(snapshot_id)
            .add_columns(window, match)
            .where(
                Source.published_at <= query.as_of,
                or_(Source.updated_at.is_(None), Source.updated_at <= query.as_of),
                Source.available_at <= query.as_of,
                Source.first_seen_at <= query.as_of,
                Source.ingested_at <= query.as_of,
            )
        )
        if query.source_ids:
            statement = statement.where(Source.source_id.in_(query.source_ids))
        # Activity windows resolve revisions before date filtering, so an older
        # version must not be resurrected by a newer one just outside the window.
        if query.window_basis != "activity":
            statement = statement.where(window)
        all_docs, in_window, issuer = [], set(), set()
        for member, source, news, event, recent, matches in self.session.execute(statement):
            _check_member(_required_time(snapshot.as_of), member, source, news, event)
            if not is_article_url(source.canonical_url):
                continue
            if event and _required_time(event.known_at) > query.as_of:
                event = None
            doc = _metadata(self.session, source, news, event)
            # Derive missing issuer metadata from the frozen headline only. Never
            # rewrite the hashed annotations, or override an existing issuer.
            if ticker_filter and not doc.tickers:
                doc = replace(doc, tickers=tuple(resolve_tickers(doc.title)))
                matches = bool(doc.tickers)
            # A status asserted about another issuer cannot supersede this one.
            if _status_outside_issuer(doc, query):
                doc = replace(
                    doc,
                    event_status="unknown",
                    event_status_quote=None,
                    effective_from=None,
                    effective_to=None,
                )
            all_docs.append(doc)
            if recent:
                in_window.add(doc.id)
            if matches and (not ticker_filter or set(query.tickers).intersection(doc.tickers)):
                issuer.add(doc.id)

        latest = _deduplicate_versions(all_docs)
        obsolete, _, _ = _event_status_resolution(latest)
        eligible = []
        start = (
            query.window_start
            if query.explicit_window
            else min(query.window_start, query.as_of - timedelta(days=30))
        )
        for doc in _apply_supersession(latest):
            if doc.id in obsolete or doc.id not in issuer:
                continue
            if (
                doc.id in in_window
                and (
                    (doc.published_at is not None and doc.published_at >= start)
                    or (doc.event_status_quote and _exact_status_quote(doc))
                )
                or (query.window_basis == "activity" and _is_effective_background(doc, query))
            ):
                eligible.append(doc)
        self._scope = (query, snapshot_id, tuple(eligible))
        return eligible

    def indexed(self, ids):
        from app.contexts.news.infrastructure.hybrid_dense import model_version

        return set(
            self.session.scalars(
                select(Job.document_id).where(
                    self._ids(Job.document_id, ids),
                    Job.model_version == model_version(),
                    Job.status == "complete",
                    Job.indexed_at.is_not(None),
                )
            )
        )

    def lexical(self, query, snapshot_id, limit=96):
        ids = [item.id for item in self.candidates(query, snapshot_id)]
        terms = _terms(query)
        if not terms or not ids or limit <= 0:
            return []
        if self.session.get_bind().dialect.name == "postgresql":
            # This is a synchronous driver. A coroutine timeout cannot cancel an
            # expensive full-text scan. Never raise a stricter server limit.
            self.session.execute(
                text(
                    "SELECT set_config('statement_timeout', "
                    "CAST(least(NULLIF(CAST(setting AS integer), 0), 2000) AS text), true) "
                    "FROM pg_settings WHERE name = 'statement_timeout'"
                )
            )
            score = _postgres_score(terms)
        else:
            # SQLite is used for isolated tests, without PostgreSQL text search.
            driver = self.session.connection().connection.driver_connection
            if driver is None:
                raise RuntimeError("no SQLite connection")
            driver.create_function(
                "news_fold", 1, lambda s: " ".join(_tokens(s)), deterministic=True
            )
            body = func.news_fold(Source.title + " " + Source.text)
            score = literal(0)
            for term in terms:
                score = score + case((func.instr(body, term) > 0, 1), else_=0)
        scored = (
            select(Source.id, Source.published_at, score.label("score"))
            .where(self._ids(Source.id, ids))
            .cte("scored")
            .prefix_with("MATERIALIZED", dialect="postgresql")
        )
        return list(
            self.session.scalars(
                select(scored.c.id)
                .where(scored.c.score > 0)
                .order_by(scored.c.score.desc(), scored.c.published_at.desc(), scored.c.id)
                .limit(limit)
            )
        )

    def hydrate(self, snapshot_id, ids, *, sources=None):
        snapshot = self._snapshot(snapshot_id)
        ids = list(dict.fromkeys(ids))
        if not ids:
            return []
        # Keep registry objects alive during validation to avoid one SELECT per document.
        registry = list(self.session.scalars(select(NewsSourceRecord)))
        sources = sources or {}
        rows = self.session.execute(_pinned(snapshot_id).where(Member.document_id.in_(ids))).all()
        if len(rows) != len(ids):
            raise ValueError("requested source is absent from snapshot")
        bodies = {}
        for member, source, news, event in rows:
            _check_member(_required_time(snapshot.as_of), member, source, news, event)
            if source.id in sources and content_sha256(sources[source.id]) == source.content_hash:
                bodies[source.id] = sources[source.id]
        missing = set(ids) - bodies.keys()
        if missing:
            for key, body in self.session.execute(
                select(Source.id, Source.text).where(Source.id.in_(missing))
            ):
                bodies[key] = body
        documents = {}
        for _, source, news, event in rows:
            # Never assign object-store contents to a persistent ORM entity.
            record = Source(
                **{
                    column.name: bodies[source.id]
                    if column.name == "text"
                    else getattr(source, column.name)
                    for column in Source.__table__.columns
                }
            )
            document = self._document_from_rows(record, news, event)
            if not document.tickers and (inferred := resolve_tickers(document.title)):
                document = document.model_copy(update={"tickers": inferred})
            documents[source.id] = document
        del registry
        return [documents[key] for key in ids]


def _terms(query):
    focus = query.search_focus
    phrases = (
        [*focus.required_phrases, *focus.amount_literals, *focus.event_anchors] if focus else []
    )
    terms = _tokens(" ".join(phrases)) + sorted(_query_terms(query))
    # Ticker-only planner keywords can erase the event from full-text search.
    # Recover literal terms within the already filtered issuer snapshot.
    if not terms and query.tickers and not query.unverified_hints and not query.topics:
        terms.extend(sorted(_query_terms(query.model_copy(update={"keywords": []}))))
    terms.extend(t for t in _tokens(query.question) if t.isdigit())
    terms.extend(_tokens(" ".join([*query.topics, *query.tickers])))
    return list(dict.fromkeys(t for t in terms if len(t) <= 64))[:48]


def _postgres_score(terms):
    # Match the accent-folded News tokenizer without requiring an unaccent extension.
    accented = "àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ"
    plain = "".join(
        ch for ch in unicodedata.normalize("NFD", accented) if unicodedata.category(ch) != "Mn"
    ).replace("đ", "d")

    def vector(column):
        folded = func.translate(func.lower(column), accented, plain)
        return func.to_tsvector("simple", func.regexp_replace(folded, "[^a-z0-9]+", " ", "g"))

    document = func.setweight(vector(Source.title), literal_column("'A'")).op("||")(
        func.setweight(vector(Source.text), literal_column("'D'"))
    )
    return func.ts_rank(document, func.to_tsquery("simple", " | ".join(terms)))
