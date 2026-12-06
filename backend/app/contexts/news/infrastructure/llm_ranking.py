"""Optional gateway ranking: models can select IDs, never invent factual news."""

import asyncio
from datetime import timedelta

from app.contexts.news.infrastructure.retrieval import BM25Retriever, eligible_documents
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    GeminiRateLimitError,
    GeminiUnavailable,
)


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

    def __init__(self, ids):
        self.ids = ids

    def rank(self, query, documents):
        by_id = {doc.id: doc for doc in documents}
        return [by_id[key] for key in self.ids if key in by_id]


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
    slots = {f"n{position}": doc for position, doc in enumerate(ordered[:32], start=1)}
    data = [
        {"id": slot, "title": doc.title, "excerpt": doc.text[:2000],
         "published_at": (doc.published_at or doc.available_at).isoformat()}
        for slot, doc in slots.items()
    ]
    warnings = ["news_semantic_candidate_limit"] if len(ordered) > len(data) else []
    trace = {
        "method": "gemini_semantic",
        "eligible_count": len(ordered),
        "candidate_ids": [doc.id for doc in slots.values()],
    }
    if not data:
        return PreparedSemanticNewsRanker([]), warnings, {**trace, "status": "no_candidates"}
    try:
        ranked_ids = await asyncio.wait_for(
            gateway.rank_news(question, data, user_id=user_id, select_relevant=True),
            timeout=12,
        )
        ids = list(dict.fromkeys(slots[slot].id for slot in ranked_ids if slot in slots))
        return PreparedSemanticNewsRanker(ids), warnings, {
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
