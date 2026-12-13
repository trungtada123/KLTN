"""Optional gateway ranking: models can select IDs, never invent factual news."""

import asyncio
from datetime import timedelta
from itertools import zip_longest

from app.contexts.news.application.evidence_coverage import (
    TARGET_LABELS,
    coverage_requirements,
    matching_excerpt_details,
    matching_quantities,
    quantity_checks,
    quantity_spans,
    requested_excerpt_details,
)
from app.contexts.news.application.research_intent import needs_supporting_passages
from app.contexts.news.application.service import source_quote_spans
from app.contexts.news.infrastructure.retrieval import (
    BM25Retriever,
    _tokens,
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


async def _rank_quote_offsets(documents, gateway, *, user_id, question, checks=None):
    groups = []
    for doc in documents[:3]:
        spans = source_quote_spans(doc)
        if checks:
            spans = quantity_spans(doc, spans, question)
        groups.append([(doc, start, text) for start, _, text in spans])
    passages = [
        item for level in zip_longest(*groups) for item in level if item is not None
    ]
    if checks:
        # Give direct matches a place even late in a long article.
        passages = [item for item in passages if matching_quantities(checks, item[2])]
        passages.sort(key=lambda item: -len(matching_quantities(checks, item[2])))
        question += (
            "\nChọn ít đoạn nhất đủ trả lời từng ý: "
            + ", ".join(TARGET_LABELS[key] for key in checks)
            + ". Đọc nội dung excerpt, không dựa riêng vào title. Ưu tiên đoạn nêu đủ "
            "các ý cùng sự kiện. Phân biệt số liệu đã thực hiện với kế hoạch tương lai. "
            "Bỏ qua đoạn chỉ có số liệu khác. Nếu thiếu một ý vẫn chọn đoạn cho ý còn lại."
        )
    passages = passages[:_NEWS_RANK_LIMIT]
    if not passages:
        return {}, "no_passages"
    if checks and len(passages) == 1 and len(checks) == 1:
        doc, start, _ = passages[0]
        return {doc.id: (start,)}, "single_candidate"
    slots = {f"p{i}": item for i, item in enumerate(passages, start=1)}
    candidates = [
        {"id": slot, "title": doc.title[:300], "excerpt": text[:1200 if checks else 2200],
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


_HYBRID_PASSAGE_LIMIT = 1200


def _hybrid_passage(doc, hint, terms, details):
    """Anchor on the retrieved chunk, then prefer exact query terms within it.

    Only use retained text and offsets accepted by the existing quote selector.
    Neither a dense point nor an LLM can supply the text of a quote.
    """
    spans = source_quote_spans(doc)
    if not spans:
        return "", ()
    if not (
        isinstance(hint, (tuple, list)) and len(hint) == 2
        and all(type(index) is int for index in hint)
        and 0 <= hint[0] < hint[1] <= len(doc.text)
    ):
        hint = None

    def priority(span):
        left, right, text = span
        overlap = bool(hint and left < hint[1] and hint[0] < right)
        matches = matching_excerpt_details(details, text) if details else ()
        return overlap, len(matches), len(terms.intersection(_tokens(text))), -left

    anchor = max(spans, key=priority)
    start, end, _ = anchor
    if end - start > _HYBRID_PASSAGE_LIMIT:
        # A clipped sentence is a ranking hint only, not a quotation.
        pos = max(start, min(hint[0], end - _HYBRID_PASSAGE_LIMIT)) if hint else start
        return doc.text[pos:pos + _HYBRID_PASSAGE_LIMIT], ()

    # Grow over adjacent whole sentences only. Do not reinsert filtered cards
    # or instruction-like sentences between two accepted spans.
    index = spans.index(anchor)
    for i in range(index + 1, len(spans)):
        left, right, _ = spans[i]
        if right - start > _HYBRID_PASSAGE_LIMIT or doc.text[end:left].strip():
            break
        end = right
    for i in range(index - 1, -1, -1):
        left, right, _ = spans[i]
        if end - left > _HYBRID_PASSAGE_LIMIT or doc.text[right:start].strip():
            break
        start = left
    # Context helps ranking, but adjacent sentences may describe another event.
    # Leave incomplete or generic cases to the normal multi-quote selector.
    starts = ()
    if (hint or details) and set(details).issubset(matching_excerpt_details(details, anchor[2])):
        starts = (anchor[0],)
    # A sentence such as "Tuy nhiên, công ty chưa triển khai" loses its
    # subject outside the article. Keep its contiguous verified context.
    if starts and not details and index and anchor[2].casefold().startswith(
        ("tuy nhiên", "theo đó", "nhờ đó", "vì vậy", "trong đó", "do đó", "từ đó")
    ):
        previous = spans[index - 1]
        if previous[0] >= start:
            starts = (previous[0], *starts)
    return doc.text[start:end], starts


def _hybrid_slots(query, documents, hints, question):
    slots, data, offsets = {}, [], {}
    terms = set(_tokens(" ".join([question, *query.keywords, *query.topics])))
    terms.difference_update(_tokens(" ".join(query.tickers)))
    details = requested_excerpt_details(query.question)
    for doc in documents:
        excerpt, starts = _hybrid_passage(doc, hints.get(doc.id), terms, details)
        if not excerpt:
            continue
        slot = f"n{len(slots) + 1}"
        slots[slot] = doc
        if starts:
            offsets[doc.id] = starts
        data.append({
            "id": slot, "title": doc.title[:300], "excerpt": excerpt,
            "published_at": (doc.published_at or doc.available_at).isoformat(),
            "source": doc.source_id[:100], "tickers": ", ".join(doc.tickers)[:100],
        })
    return slots, data, offsets


def _hybrid_question(query, question, start):
    preferred = "" if query.explicit_window else (
        f"Ưu tiên từ {query.window_start.isoformat()}, có thể chọn tin cũ hơn nếu thiếu bài. "
    )
    return (
        f"{question}\nPhạm vi: {', '.join(query.tickers) or 'theo câu hỏi'}, "
        f"{start.isoformat()} đến {query.window_end.isoformat()}, "
        f"dữ liệu đến {query.as_of.isoformat()}. {preferred}"
        "Chọn ID đoạn có căn cứ trực tiếp, phân biệt doanh nghiệp chính với tên được nhắc "
        "tình cờ và sự kiện đã xảy ra với kế hoạch, dự báo, nhận định. Ưu tiên tin quan trọng "
        "trong kỳ, đa dạng sự kiện cho câu tổng hợp, giữ đính chính có thông tin mới. "
        "Khi hỏi kế hoạch của một tổ chức, cần hành động cụ thể được tổ chức dự kiến "
        "hoặc đề xuất. Cơ hội thị trường chung không chứng minh có kế hoạch."
    )


async def prepare_semantic_news_ranker(
    query, documents, gateway, *, user_id, question, hybrid_spans=None, event_start=None,
):
    if query.prior_publication_cutoff is not None:
        return PreparedSemanticNewsRanker([]), [], {"method": "structured_prior_effective"}
    if not gateway.enabled():
        return PreparedSemanticNewsRanker([]), ["news_semantic_ranking_unavailable"], {
            "method": "gemini_semantic", "status": "unavailable",
        }
    start = query.window_start if query.explicit_window else query.as_of - timedelta(days=30)
    if event_start is not None and not query.explicit_window:
        start = min(start, event_start)
    eligible, _ = eligible_documents(
        query, documents, window_start=start, window_end=query.window_end
    )
    passage_offsets = {}
    if hybrid_spans is not None:
        # Eligibility can reorder versions and background stories. Keep the
        # eligible copies but restore the caller's fused order before capping.
        positions = {doc.id: i for i, doc in enumerate(documents)}
        ordered = candidates = sorted(eligible, key=lambda doc: positions[doc.id])
        slots, data, passage_offsets = _hybrid_slots(
            query, ordered[:_NEWS_RANK_LIMIT], hybrid_spans, question,
        )
        question = _hybrid_question(query, question, start)
        warnings, prefilter = [], {
            "hybrid": True,
            "passage_chars": sum(len(item["excerpt"]) for item in data),
        }
    else:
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
        checks = quantity_checks(query.question) if (
            ids and not query.compare_previous and not coverage_requirements(query.question)
        ) else {}
        if checks:
            quote_offsets, status = await _rank_quote_offsets(
                [slots[slot] for slot in ranked], gateway, user_id=user_id,
                question=query.question, checks=checks,
            )
            trace.update(quote_ranking_status=status, quote_offsets=quote_offsets,
                         quantity_targets=list(checks))
            if status == "unavailable":
                warnings.append("news_semantic_quote_ranking_unavailable")
        elif hybrid_spans is not None:
            quote_offsets = {key: passage_offsets[key] for key in ids if key in passage_offsets}
            # A title can repeat the question while the explanation is several
            # sentences further down. Select only immutable sentence IDs.
            if ids and needs_supporting_passages(query.question):
                by_id = {doc.id: doc for doc in slots.values()}
                offsets, status = await _rank_quote_offsets(
                    [by_id[key] for key in ids], gateway, user_id=user_id,
                    question=(
                        question + "\nChọn câu giải thích nguyên nhân hoặc hành động cụ thể, "
                        "không chọn tiêu đề chỉ lặp lại câu hỏi. Khi cần phân biệt kế hoạch "
                        "và kết quả, chọn câu nêu rõ ai đã làm gì, bước nào mới dự kiến."
                    ),
                )
                trace["quote_ranking_status"] = status
                # Without a selected explanation, let NewsService consider several
                # verified sentences instead of forcing a single headline match.
                quote_offsets = offsets
                if status == "unavailable":
                    warnings.append("news_semantic_quote_ranking_unavailable")
            trace["quote_offsets"] = quote_offsets
        elif prefilter and ids and requested_excerpt_details(query.question):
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
        # Never interpret an empty model selection as an outage. For hybrid
        # transport failures, reuse the same bounded pool and lexical gates as 503.
        status_codes = tuple(getattr(error, "provider_status_codes", ()))
        terminal_status = getattr(error, "status_code", None)
        is_temporary_503 = isinstance(error, GeminiUnavailable) and (
            terminal_status == 503
            or (terminal_status is None and bool(status_codes) and status_codes[-1] == 503)
        )
        interrupted = hybrid_spans is not None and (
            isinstance(error, (TimeoutError, GeminiRateLimitError))
            or (not status_codes and terminal_status is None
                and bool(getattr(error, "provider_transport_errors", ())))
        )
        if is_temporary_503 or interrupted:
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
                    *warnings, "news_semantic_provider_503_using_bm25" if is_temporary_503
                    else "news_semantic_model_unavailable_using_bm25"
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
