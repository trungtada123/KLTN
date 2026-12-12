"""Candidate selection only. The semantic ranker and NewsService own the verdict."""

import asyncio
from collections import defaultdict
from time import monotonic

from app.contexts.news.application.research_intent import query_news_intent
from app.contexts.news.infrastructure import hybrid_dense as dense
from app.contexts.news.infrastructure.retrieval import _query_terms, uses_semantic_candidate_scope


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
