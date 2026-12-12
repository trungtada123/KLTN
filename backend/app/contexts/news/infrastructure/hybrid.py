"""Candidate selection only. The semantic ranker and NewsService own the verdict."""

import asyncio
import re
from collections import defaultdict
from datetime import timedelta
from time import monotonic

from app.contexts.news.application.discovery_policy import _LATEST
from app.contexts.news.application.focus_matching import phrase_in
from app.contexts.news.application.planner import _SECTOR_ALIASES
from app.contexts.news.application.research_intent import query_news_intent
from app.contexts.news.application.search_focus import fold_text
from app.contexts.news.infrastructure import hybrid_dense as dense
from app.contexts.news.infrastructure.retrieval import (
    _query_terms,
    _tokens,
    uses_semantic_candidate_scope,
)

_PLAN = re.compile(r"\b(?:ke hoach|du kien|du dinh|de xuat|du tinh|plans?|proposal)\b")
_PLAN_TITLE = re.compile(
    r"\b(?:muon|du kien|du dinh|de xuat|ke hoach|xin phep|chu truong|du tinh|plans?|proposal)\b"
)


def strategy(query):
    focus = query.search_focus
    if focus and (
        focus.event_groups
        or focus.event_anchors
        or focus.amount_literals
        or focus.required_topic_groups
        or focus.require_topic_passage
    ):
        return "event"
    terms = _query_terms(query)
    if not terms and query_news_intent(query).mode in {"latest", "impact"}:
        return "broad"
    if len(terms) >= 3 and len(query.tickers) <= 1:
        return "event"
    return "mixed"


def event_window(query, literal):
    """An undated event can predate a digest. Preserve user-specified cutoffs."""
    if (
        query.explicit_window
        or query.snapshot_id
        or query.prior_publication_cutoff
        or query.compare_previous
        or query.requested_day
        or query.request_operation in {"evolution", "compare_previous_read", "impact"}
        or _LATEST.search(fold_text(literal))
        or strategy(query) != "event"
    ):
        return query
    start = query.as_of - timedelta(days=90)
    if query.window_start <= start:
        return query
    return query.model_copy(update={"window_start": start})


def supports(query):
    # Preserve complete histories for status transitions and literal verification.
    return uses_semantic_candidate_scope(query) and not query.compare_previous


def fuse(query, scoped, indexed, hits, lexical, limit, retained=()):
    """Weighted reciprocal ranks. Reserve coverage before filling by score."""
    docs = {d.id: d for d in scoped}
    recent = sorted(docs, key=lambda k: (docs[k].published_at, k), reverse=True)
    kind = strategy(query)
    weights = {"event": (0.25, 1.6, 1.2), "mixed": (1, 1, 1), "broad": (2, 0.5, 0.5)}[kind]
    scores = defaultdict(float)
    routes = (recent, [hit.document_id for hit in hits], lexical)
    for weight, route in zip(weights, routes, strict=True):
        for rank, key in enumerate(dict.fromkeys(route), 1):
            if key in docs:
                scores[key] += weight / (60 + rank)
    order = sorted(scores, key=lambda k: (-scores[k], k))
    picks = []
    urls = set()
    events = set()

    def add(key, diversify=False):
        if len(picks) >= limit or key not in docs:
            return
        doc = docs[key]
        if doc.canonical_url in urls:
            return
        if diversify and doc.event_id and (doc.event_id, doc.event_status) in events:
            return
        picks.append(key)
        urls.add(doc.canonical_url)
        events.add((doc.event_id, doc.event_status))

    for key in retained:
        add(key)
    # A new article is immediately searchable while its embedding is pending.
    pending = [k for k in order if k not in indexed]
    if pending:
        add(next(k for k in recent if k not in indexed))
        for k in pending[: max(1, limit // 6)]:
            add(k)
    for ticker in query.tickers:
        match = next((k for k in order if ticker in docs[k].tickers), None)
        if match:
            add(match)
    # A prospective announcement can rank below recent general coverage.
    # Use at most one quarter of the shortlist for on-topic proposals.
    if _PLAN.search(fold_text(query.question)):
        terms = _query_terms(query) | {t.lower() for t in query.tickers}
        # The planner may put only generic terms such as "kế hoạch" in topics.
        # Prefer a sector literally present in both the question and the headline.
        wording = fold_text(query.question)
        sectors = [aliases for aliases in _SECTOR_ALIASES.values()
                   if any(phrase_in(wording, alias) for alias in aliases)]
        planned = []
        for key in order:
            title = fold_text(docs[key].title)
            if not _PLAN_TITLE.search(title):
                continue
            if sectors:
                if not any(phrase_in(title, alias) for group in sectors for alias in group):
                    continue
            elif not terms.intersection(_tokens(title)):
                continue
            planned.append(key)
        for key in planned[:limit // 4]:
            add(key, True)
    if kind != "broad":
        for route in routes[1:]:
            for key in route[: max(1, limit // 6)]:
                add(key, True)
    else:
        for key in recent[: limit // 2]:
            add(key, True)
    for diversify in (True, False):
        for key in order:
            add(key, diversify)
    return sorted(picks, key=lambda k: (-scores[k], k))


async def select_candidates(archive, query, snapshot, *, limit, retained=()):
    start = monotonic()
    docs = archive.candidates(query, snapshot)
    indexed = archive.indexed([d.id for d in docs])
    allowed = {d.id: (d.content_hash, d.source_content_hash) for d in docs if d.id in indexed}
    if not allowed:
        raise dense.DenseUnavailable("index_not_ready")
    # Keep the session on the request thread. Network I/O uses no DB connection.
    archive.session.commit()
    task = asyncio.create_task(asyncio.to_thread(dense.search_dense, query.question, allowed))
    try:
        await asyncio.sleep(0)
        lexical = archive.lexical(query, snapshot)
        archive.session.commit()
        hits = await task
    finally:
        if not task.done():
            task.cancel()
    if not hits or any(h.document_id not in allowed for h in hits):
        raise dense.DenseUnavailable("empty_or_invalid_dense_result")
    # Specific questions need fewer passages. Keep the wider budget for
    # digests, multi-issuer requests and previously validated sources.
    if strategy(query) == "event" and len(query.tickers) <= 1:
        limit = min(limit, max(12, query.top_k, len(retained)))
    ids = fuse(query, docs, indexed, hits, lexical, limit, retained)
    keys = dense.source_keys(archive.session, ids)
    archive.session.commit()
    sources = await asyncio.to_thread(dense.read_sources, keys)
    hydrated = archive.hydrate(snapshot, ids, sources=sources)
    archive.session.commit()
    offsets = {hit.document_id: (hit.start, hit.end) for hit in hits}
    spans = {d.id: offsets[d.id] for d in hydrated if d.id in offsets}
    if any(
        not 0 <= spans[d.id][0] < spans[d.id][1] <= len(d.text) for d in hydrated if d.id in spans
    ):
        raise dense.DenseUnavailable("invalid_offsets")
    return (
        hydrated,
        spans,
        {
            "strategy": strategy(query),
            "scoped": len(docs),
            "indexed": len(indexed),
            "dense": len(hits),
            "lexical": len(lexical),
            "seaweed": len(sources),
            "postgres": len(hydrated) - len(sources),
            "fused_ids": ids,
            "retrieval_ms": round((monotonic() - start) * 1000),
        },
    )
