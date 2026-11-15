"""Optional gateway ranking: models can select IDs, never invent factual news."""

import asyncio
from datetime import timedelta

from app.contexts.news.infrastructure.retrieval import eligible_documents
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
