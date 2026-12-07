"""Optional gateway ranking: models can select IDs, never invent factual news."""

import asyncio
from datetime import timedelta
from itertools import zip_longest

from app.contexts.news.application.evidence_coverage import requested_excerpt_details
from app.contexts.news.application.service import source_quote_spans
from app.contexts.news.infrastructure.retrieval import (
    BM25Retriever,
    eligible_documents,
    uses_semantic_candidate_scope,
)
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    GeminiRateLimitError,
    GeminiUnavailable,
)

_NEWS_RANK_LIMIT = 32
_NEWS_PREFILTER_BATCHES = 4


class PreparedNewsRanker:
    def __init__(self, base, ids):
        self.base, self.positions = base, {key: index for index, key in enumerate(ids)}

    def rank(self, query, documents):
        ordered = self.base.rank(query, documents)
        fallback = {doc.id: index for index, doc in enumerate(ordered)}
        return sorted(
            ordered,
            key=lambda doc: self.positions.get(doc.id, len(self.positions) + fallback[doc.id]),
        )


class PreparedSemanticNewsRanker:
    """Return only model-selected IDs that are eligible in this query window."""

    def __init__(self, ids, quote_offsets=None):
        self.ids = ids
        self.quote_offsets = quote_offsets or {}

    def rank(self, query, documents):
        by_id = {doc.id: doc for doc in documents}
        return [by_id[key] for key in self.ids if key in by_id]


def _rank_slots(documents, excerpt_limit):
    slots = {f"n{position}": doc for position, doc in enumerate(documents, start=1)}
    data = [
        {
            "id": slot, "title": doc.title, "excerpt": doc.text[:excerpt_limit],
            "published_at": (doc.published_at or doc.available_at).isoformat(),
        }
        for slot, doc in slots.items()
    ]
    return slots, data


async def _semantic_prefilter(ordered, gateway, *, user_id, question):
    limit = _NEWS_RANK_LIMIT * _NEWS_PREFILTER_BATCHES
    pool = ordered
    warnings = []
    if len(ordered) > limit:
        # Keep the newest batch and sample across the rest of the eligible window.
        # Leave the coverage limit visible instead of claiming a complete search.
        rest = ordered[_NEWS_RANK_LIMIT:]
        remaining = limit - _NEWS_RANK_LIMIT
        pool = ordered[:_NEWS_RANK_LIMIT] + [
            rest[i * (len(rest) - 1) // (remaining - 1)] for i in range(remaining)
        ]
        warnings.append("news_semantic_prefilter_budget")
    batches = [pool[i:i + _NEWS_RANK_LIMIT] for i in range(0, len(pool), _NEWS_RANK_LIMIT)]

    async def rank_batch(batch):
        slots, data = _rank_slots(batch, 1200)
        for item in data:
            text = slots[item["id"]].text
            if len(text) > 1200:
                item["excerpt"] = text[:850] + "\n…\n" + text[-350:]
        try:
            ids = await asyncio.wait_for(
                gateway.rank_news(question, data, user_id=user_id, select_relevant=True),
                timeout=8,
            )
        except (GeminiRateLimitError, GeminiUnavailable, TimeoutError):
            return None
        return [slots[key] for key in dict.fromkeys(ids) if key in slots]

    ranked = await asyncio.gather(*(rank_batch(batch) for batch in batches))
    failed = sum(rank is None for rank in ranked)
    if failed:
        warnings.append("news_semantic_prefilter_incomplete")
    if failed == len(batches):
        ordered_candidates = ordered
    else:
        # Compare batch winners in the final call. Interleave ranks so one
        # batch cannot exhaust the final budget before the others contribute.
        lists = [
            batch if rank is None else rank for batch, rank in zip(batches, ranked, strict=True)
        ]
        ordered_candidates = [
            doc for level in zip_longest(*lists) for doc in level if doc is not None
        ]
    return ordered_candidates, warnings, {
        "prefilter_method": "gemini_semantic_batches",
        "prefilter_examined_count": sum(
            len(batch) for batch, rank in zip(batches, ranked, strict=True) if rank is not None
        ),
        "prefilter_batches": len(batches),
        "prefilter_failed_batches": failed,
    }


async def _rank_quote_offsets(documents, gateway, *, user_id, question):
    groups = [[(doc, start, text) for start, _, text in source_quote_spans(doc)]
              for doc in documents[:3]]
    passages = [
        item for level in zip_longest(*groups) for item in level if item is not None
    ][:_NEWS_RANK_LIMIT]
    if not passages:
        return {}, "no_passages"
    slots = {f"p{i}": item for i, item in enumerate(passages, start=1)}
    candidates = [
        {"id": slot, "title": doc.title, "excerpt": text[:2200],
         "published_at": (doc.published_at or doc.available_at).isoformat()}
        for slot, (doc, _, text) in slots.items()
    ]
    try:
        ids = await asyncio.wait_for(gateway.rank_news(
            question + "\nChọn đoạn trực tiếp chứa dữ kiện được hỏi, đúng đợt hoặc thời điểm. "
            "Ưu tiên câu chứa số liệu hoặc kết quả, bỏ dữ kiện của các đợt được nhắc lại.",
            candidates, user_id=user_id, select_relevant=True,
        ), timeout=5)
    except (GeminiRateLimitError, GeminiUnavailable, TimeoutError):
        return {}, "unavailable"
    offsets = {}
    for slot in dict.fromkeys(ids):
        if slot in slots:
            doc, start, _ = slots[slot]
            offsets.setdefault(doc.id, []).append(start)
    return {doc_id: tuple(values) for doc_id, values in offsets.items()}, "ranked"


async def prepare_semantic_news_ranker(query, documents, gateway, *, user_id, question):
    if query.prior_publication_cutoff is not None:
        return PreparedSemanticNewsRanker([]), [], {"method": "structured_prior_effective"}
    if not gateway.enabled():
        return PreparedSemanticNewsRanker([]), ["news_semantic_ranking_unavailable"], {
            "method": "gemini_semantic", "status": "unavailable",
        }
    start = query.window_start if query.explicit_window else query.as_of - timedelta(days=30)
    eligible, _ = eligible_documents(
        query, documents, window_start=start, window_end=query.window_end
    )
    ordered = sorted(
        eligible,
        key=lambda doc: (doc.published_at or doc.available_at, doc.id),
        reverse=True,
    )
    warnings, prefilter = [], {}
    if len(ordered) > _NEWS_RANK_LIMIT and uses_semantic_candidate_scope(query):
        candidates, warnings, prefilter = await _semantic_prefilter(
            ordered, gateway, user_id=user_id, question=question,
        )
    else:
        candidates = ordered
    slots, data = _rank_slots(candidates[:_NEWS_RANK_LIMIT], 2000)
    if len(candidates) > len(data) or warnings:
        warnings.append("news_semantic_candidate_limit")
    trace = {
        "method": "gemini_semantic",
        "eligible_count": len(ordered),
        "candidate_ids": [doc.id for doc in slots.values()],
        **prefilter,
    }
    if not data:
        return PreparedSemanticNewsRanker([]), warnings, {**trace, "status": "no_candidates"}
    try:
        ranked_ids = await asyncio.wait_for(
            gateway.rank_news(question, data, user_id=user_id, select_relevant=True),
            timeout=12,
        )
        ranked = list(dict.fromkeys(slot for slot in ranked_ids if slot in slots))
        ids = [slots[slot].id for slot in ranked]
        quote_offsets = {}
        if prefilter and ids and requested_excerpt_details(query.question):
            quote_offsets, status = await _rank_quote_offsets(
                [slots[slot] for slot in ranked], gateway, user_id=user_id, question=question,
            )
            trace["quote_ranking_status"] = status
            trace["quote_offsets"] = quote_offsets
            if status == "unavailable":
                warnings.append("news_semantic_quote_ranking_unavailable")
        return PreparedSemanticNewsRanker(ids, quote_offsets), warnings, {
            **trace, "status": "ranked", "ranked_ids": ids,
        }
    except (GeminiRateLimitError, GeminiUnavailable, TimeoutError) as error:
        # A provider 503 is a temporary outage. Degrade only over the exact
        # already-verified semantic candidate pool sent to Gemini; other errors
        # retain the existing unavailable/empty semantic behavior.
        status_codes = tuple(getattr(error, "provider_status_codes", ()))
        terminal_status = getattr(error, "status_code", None)
        is_temporary_503 = isinstance(error, GeminiUnavailable) and (
            terminal_status == 503
            or (terminal_status is None and bool(status_codes) and status_codes[-1] == 503)
        )
        if is_temporary_503:
            # Reapply normal lexical eligibility to the bounded semantic pool:
            # semantic mode intentionally relaxes some topic/evidence gates.
            lexical_query = query.model_copy(update={"semantic_ranking": False})
            candidates, _ = eligible_documents(
                lexical_query, list(slots.values()), window_start=start, window_end=query.window_end
            )
            lexical = await asyncio.to_thread(BM25Retriever().rank, lexical_query, candidates)
            candidate_ids = {item.id for item in candidates}
            fallback_ids = [doc.id for doc in lexical if doc.id in candidate_ids]
            if fallback_ids:
                return PreparedSemanticNewsRanker(fallback_ids), [
                    *warnings, "news_semantic_provider_503_using_bm25"
                ], {
                    **trace,
                    "status": "degraded_bm25",
                    "error_type": type(error).__name__,
                    "ranked_ids": fallback_ids,
                }
        return PreparedSemanticNewsRanker([]), [*warnings, "news_semantic_ranking_unavailable"], {
            **trace, "status": "unavailable", "error_type": type(error).__name__,
        }


async def prepare_news_ranker(query, documents, base, gateway, *, user_id):
    start = query.window_start if query.explicit_window else query.as_of - timedelta(days=30)
    candidates, _ = eligible_documents(query, documents, window_start=start)
    ranked = await asyncio.to_thread(base.rank, query, candidates)
    data = [
        {
            "id": doc.id,
            "title": doc.title,
            "excerpt": doc.text[:1000],
            "published_at": doc.published_at.isoformat() if doc.published_at else "unknown",
        }
        for doc in ranked[:16]
    ]
    if not data:
        return base, []
    try:
        ids = await asyncio.wait_for(
            gateway.rank_news(query.question, data, user_id=user_id), timeout=12
        )
        return PreparedNewsRanker(base, ids), []
    except (GeminiRateLimitError, GeminiUnavailable, TimeoutError):
        return base, ["news_llm_ranking_unavailable_using_saved_evidence"]
