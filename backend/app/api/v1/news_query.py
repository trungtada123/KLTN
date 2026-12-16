"""News orchestration boundary; discovery never bypasses persisted evidence."""

import asyncio
import logging
from copy import copy
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from time import monotonic
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.contexts.news.application.topic_scope import ambiguous_symbol, topic_scope
from app.contexts.news.application.discovery_policy import (
    acquisition_policy,
    assessment,
    missing_scope,
    requires_number,
)
from app.contexts.news.application.planner import (
    news_knowledge_day,
    plan_news_query,
    resolve_news_mode,
)
from app.contexts.news.application.service import NewsService
from app.contexts.news.application.source_status import discovery_outcome, ingestion_progress
from app.contexts.news.domain.models import NewsQuery
from app.contexts.news.infrastructure.discovery_cache import discovery_slot
from app.contexts.news.infrastructure.hybrid import event_window, select_candidates, supports
from app.contexts.news.infrastructure.hybrid_archive import HybridArchive
from app.contexts.news.infrastructure.llm_ranking import (
    prepare_news_ranker,
    prepare_semantic_news_ranker,
)
from app.contexts.news.infrastructure.operations_observations import NewsObservationBatch
from app.contexts.news.infrastructure.providers import LiveNewsCollector
from app.contexts.news.infrastructure.repository import (
    NewsSnapshotNotFound,
    SqlAlchemyNewsRepository,
    classify_ingestion,
)
from app.contexts.news.infrastructure.semantic_retrieval import SafeFallbackRanker, make_ranker
from app.contexts.query.application.progress import report_progress
from app.contexts.query.infrastructure.gemini_text_to_sql import gemini_text_to_sql
from app.core.config import get_settings
from app.core.gemini_pool_budget import remaining_budget
from app.db.models import DatasetSnapshotRecord

logger = logging.getLogger(__name__)


@lru_cache(maxsize=4)
def collector(searxng_url: str, max_articles: int, cache_root: str) -> LiveNewsCollector:
    return LiveNewsCollector(
        searxng_url=searxng_url, max_articles=max_articles, cache_root=cache_root
    )


def unavailable(request, warning: str, *, stage: str = "news_verification") -> dict[str, object]:
    descriptions = {
        "news_storage_unavailable": (
            "Kho tin đang gián đoạn",
            "Mình chưa đọc được kho tin trong lượt này. Đây là lỗi truy cập dữ liệu, "
            "không phải kết luận rằng không có tin phù hợp.",
        ),
        "news_snapshot_not_found": (
            "Chưa tìm thấy bộ nguồn đã chọn",
            "Không tìm thấy bộ nguồn tin tại mốc dữ liệu đã chọn. "
            "Bạn có thể chọn lại mốc hoặc dùng kho hiện có; mình không lấy tin hiện tại thay thế.",
        ),
        "news_snapshot_integrity_failed": (
            "Bộ nguồn chưa qua kiểm tra toàn vẹn",
            "Chưa thể dùng bộ nguồn trong lượt này vì kiểm tra toàn vẹn chưa đạt. "
            "Đây không phải kết luận rằng báo chí không có thông tin phù hợp.",
        ),
    }
    title, answer = descriptions.get(
        warning,
        (
            "Chưa đủ bằng chứng tin tức",
            "Chưa có đủ bằng chứng tin tức đúng nguồn và thời điểm để trả lời câu hỏi này.",
        ),
    )
    report_progress(
        stage,
        "warning",
        title,
        "Không thay bằng tin ngoài thời điểm hoặc nguồn chưa được kiểm tra.",
    )
    return {
        "trace_id": f"tr_{uuid4().hex[:12]}",
        "status": "insufficient_evidence",
        "answer": answer,
        "claims": [],
        "warnings": [warning],
        "dataset_snapshot_id": request.dataset_snapshot_id or "news-unavailable",
    }


def _elapsed(start):
    return round((monotonic() - start) * 1000)


async def _refresh_archive(
    target,
    documents,
    repository,
    *,
    artifact_root,
    settings,
    refresh,
    deadline,
    include_trace,
    times,
):
    """One bounded pass. Only the transaction that persisted accepted articles publishes IDs."""
    db = repository.session
    scope = (
        id(db.get_bind()),
        str(artifact_root),
        settings.news_searxng_url,
        settings.news_max_articles,
    )
    async with asyncio.timeout(max(0, deadline - monotonic())):
        async with discovery_slot(
            target,
            scope=scope,
            refresh=refresh,
        ) as (cached, published):
            if cached:
                documents = repository.load_documents()
                if not cached.ids.issubset({doc.id for doc in documents}):
                    cached = None
                    db.commit()
            if cached:
                discovery = discovery_outcome(mode=target.mode, historical=False, attempted=False)
                discovery["cache_hit"] = True
                discovery["counts"]["reused"] = len(cached.ids)
                if cached.status != "complete":
                    discovery["status"] = cached.status
                    discovery["warnings"] = list(cached.warnings)

                collected_ids = set(cached.ids)
            else:
                since = monotonic()
                async with NewsObservationBatch(
                    getattr(settings, "operations_status_dir", None), "live_rss"
                ):
                    provider = collector(
                        settings.news_searxng_url,
                        settings.news_max_articles,
                        str(artifact_root),
                    )
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    if isinstance(provider, LiveNewsCollector):
                        # Keep the cached collector immutable. Reserve time for
                        # admission and save even when an engine runs slowly.
                        provider = copy(provider)
                        provider.timeout_seconds = min(provider.timeout_seconds, remaining * 0.9)
                    collected = await provider.collect(target, existing_documents=documents)
                times["collect"] = _elapsed(since)
                incoming, provider_warnings = collected
                ingestion = classify_ingestion(incoming, documents)

                save_start = monotonic()
                if incoming:
                    with db.begin_nested():
                        repository.save_documents(incoming)
                    ingestion = getattr(repository, "last_save_stats", ingestion)
                    db.commit()
                collected_ids = {document.id for document in incoming}
                stats = getattr(collected, "stats", {})
                discovery = discovery_outcome(
                    mode=target.mode,
                    historical=False,
                    attempted=True,
                    warnings=provider_warnings,
                    counts=ingestion,
                    collector_stats=stats,
                )
                if include_trace:
                    discovery["shortlist"] = getattr(collected, "shortlist", [])
                    discovery["search"] = getattr(collected, "search_trace", {})
                    discovery["collector"] = dict(stats)
                documents = repository.load_documents()
                times["save_and_reload"] = _elapsed(save_start)
                published(collected_ids, discovery)
    return documents, collected_ids, discovery


async def answer_news_request(
    request,
    db: Session,
    user_id: str = "demo-user",
    *,
    planned_query: NewsQuery | None = None,
    force_refresh: bool = False,
    ranking_question: str | None = None,
) -> dict[str, object]:
    report_progress("news_storage", "running", "News Agent đang đọc kho tin đã lưu")
    active_stage = "news_storage"
    settings = get_settings()
    mode = (
        planned_query.mode
        if planned_query is not None
        else resolve_news_mode(
            request.question,
            request.options.news_mode,
            settings.news_mode,
            historical=bool(request.dataset_snapshot_id or request.context.as_of is not None),
        )
    )
    boundary = request.context.as_of
    if request.dataset_snapshot_id and boundary is None:
        try:
            record = db.get(DatasetSnapshotRecord, request.dataset_snapshot_id)
        except SQLAlchemyError:
            db.rollback()
            return unavailable(request, "news_storage_unavailable", stage=active_stage)
        if record is None or record.slug != "news" or record.status != "published":
            return unavailable(request, "news_snapshot_not_found", stage=active_stage)
        boundary = record.as_of
        if boundary.utcoffset() is None:
            boundary = boundary.replace(tzinfo=UTC)
    query = (
        planned_query
        if planned_query is not None
        else plan_news_query(
            request.question,
            context_as_of=boundary,
            context_ticker=request.context.ticker,
            top_k=request.options.top_k,
            snapshot_id=request.dataset_snapshot_id,
            mode=mode,
            period=request.context.period,
        )
    )
    artifact_root = Path(settings.news_artifact_dir)
    if not artifact_root.is_absolute():
        artifact_root = Path(__file__).resolve().parents[4] / artifact_root
    repository = SqlAlchemyNewsRepository(db, artifact_root=artifact_root)
    warnings: list[str] = []
    mode = query.mode
    pinned = request.dataset_snapshot_id or query.snapshot_id
    literal = ranking_question or request.question
    original_scope = query
    query = topic_scope(query, literal)
    historical = bool(
        pinned
        or request.context.as_of is not None
        or news_knowledge_day(query.question)
        or news_knowledge_day(literal)
    )
    policy = acquisition_policy(
        query,
        request,
        settings,
        historical=historical,
        literal=literal,
        force_refresh=force_refresh,
    )
    if policy in {"historical", "archive_only"}:
        mode = "snapshot"
    query = query.model_copy(
        update={"mode": mode, "semantic_ranking": settings.news_retrieval == "semantic"}
    )
    retrieval_mode = getattr(settings, "news_retrieval_mode", "legacy")
    event_start = None
    if retrieval_mode == "hybrid" and not historical and query.semantic_ranking:
        widened = event_window(original_scope, literal)
        if widened.window_start < query.window_start:
            event_start = widened.window_start
            query = query.model_copy(update={"window_start": event_start})
    if retrieval_mode != "legacy" and not supports(query):
        retrieval_mode = "legacy"
    legacy_archive = repository
    if retrieval_mode == "hybrid":
        repository = HybridArchive(db, artifact_root=artifact_root)
    discovery = discovery_outcome(mode=mode, historical=historical, attempted=False)
    started = monotonic()
    deadline = started + remaining_budget(settings.news_timeout_seconds)
    times = {}

    async def shortlist(archive, query, snapshot_id, retained=()):
        allowance = min(settings.news_hybrid_timeout, deadline - monotonic())
        if allowance <= 0:
            raise TimeoutError
        async with asyncio.timeout(allowance):
            return await select_candidates(
                archive, query, snapshot_id, limit=settings.news_hybrid_candidates,
                retained=retained,
            )

    async def evaluate(documents, warnings, retained=()):
        nonlocal query
        since = monotonic()
        snapshot_id = pinned or repository.freeze_snapshot(
            as_of=query.as_of,
            document_ids=[doc.id for doc in documents if doc.available_at <= query.as_of],
        )
        hints = diagnostics = None
        if retrieval_mode == "hybrid":
            db.commit()
            try:
                if ambiguous_symbol(query, literal) and not repository.candidates(query, snapshot_id):
                    query = topic_scope(query, literal, empty_issuer=True)
                documents, hints, diagnostics = await shortlist(
                    repository, query, snapshot_id, retained
                )
            except Exception as exc:
                # The original immutable manifest is also the fallback boundary.
                db.rollback()
                diagnostics = {"fallback": type(exc).__name__}
                logger.info("News hybrid fallback: %s", type(exc).__name__)
        if hints is None:
            documents = legacy_archive.load_documents(snapshot_id)
            if ambiguous_symbol(query, literal):
                from app.contexts.news.infrastructure.retrieval import eligible_documents

                candidates, _ = eligible_documents(query, documents)
                if not candidates:
                    query = topic_scope(query, literal, empty_issuer=True)
        # Publish the frozen input before any asynchronous ranking. Holding a
        # snapshot/upsert lock across that await can block a second request's
        # synchronous PostgreSQL call and stall the event loop for both turns.
        db.commit()
        ranking_trace = None
        fallback_warnings = []
        if settings.news_retrieval == "semantic":
            ranking_start = monotonic()
            answer_ranker, ranking_warnings, ranking_trace = await prepare_semantic_news_ranker(
                query,
                documents,
                gemini_text_to_sql,
                user_id=user_id,
                question=ranking_question or request.question,
                **({"event_start": event_start} if event_start else {}),
                **({"hybrid_spans": hints} if hints is not None else {}),
            )
            if diagnostics is not None:
                diagnostics["ranking_ms"] = _elapsed(ranking_start)
                ranking_trace["retrieval"] = diagnostics
            # Preserve previously verified parts of a multi-part request. The
            # ranker still intersects them with the new eligible snapshot.
            if retained and ranking_trace.get("status") in {"ranked", "unavailable"}:
                answer_ranker.ids = list(dict.fromkeys([*answer_ranker.ids, *retained]))
            if ranking_trace["method"] == "gemini_semantic":
                ranking_trace["model"] = settings.gemini_model
            warnings.extend(ranking_warnings)
        else:
            ranker = SafeFallbackRanker(
                make_ranker(
                    settings.news_retrieval,
                    model=settings.news_embedding_model,
                    reranker=settings.news_reranker_model,
                    device=settings.news_model_device,
                    qdrant_url=settings.qdrant_url if settings.news_use_qdrant else "",
                )
            )
            fallback_warnings = ranker.warnings
            answer_ranker = ranker
            if settings.news_llm_ranking and gemini_text_to_sql.enabled():
                answer_ranker, ranking_warnings = await prepare_news_ranker(
                    query,
                    documents,
                    ranker,
                    gemini_text_to_sql,
                    user_id=user_id,
                )
                warnings.extend(ranking_warnings)
        result = await asyncio.to_thread(
            NewsService(answer_ranker).answer,
            query,
            documents,
            snapshot_id,
            warnings,
            include_trace=request.options.include_trace,
        )
        result["warnings"] = list(dict.fromkeys([*result["warnings"], *fallback_warnings]))
        if "news_semantic_ranking_unavailable" in warnings:
            result["answer"] = "Tạm thời chưa xếp hạng được các bài trong kho theo câu hỏi này."
        times["reranking" if "ranking" in times else "ranking"] = _elapsed(since)
        return result, ranking_trace, documents

    try:
        documents = repository.load_documents(pinned)
        times["read_archive"] = _elapsed(started)
        previously_saved = {doc.id for doc in documents}
        collected_ids = set()
        report_progress(
            "news_storage",
            "completed",
            "Đã đọc kho bằng chứng",
            "Các phiên bản sẽ tiếp tục được lọc theo thời điểm phân tích.",
            counts={"documents": len(documents)},
        )
        result = ranking_trace = None
        reason, missing = policy, []
        retained = []
        archive_input = documents
        before = {doc.id: doc for doc in documents}
        if policy == "evaluate_archive":
            if documents:
                result, ranking_trace, documents = await evaluate(documents, [])
                reason, missing = assessment(query, result, documents, settings)
                if missing or reason in {"incomplete_coverage", "missing_source", "missing_topic"}:
                    retained = list(
                        dict.fromkeys(
                            item["source_document_id"]
                            for claim in result["claims"]
                            for item in claim["evidence"]
                            if item.get("source_document_id")
                        )
                    )
            else:
                reason = "empty_archive"
        evaluated_documents = documents
        archive_trace = {
            "documents": len(archive_input) if retrieval_mode == "hybrid" else len(documents),
            "eligible": (ranking_trace or {}).get("eligible_count", 0 if not documents else None),
            "verified": len(
                {
                    item.get("source_document_id")
                    for claim in (result or {}).get("claims", [])
                    for item in claim["evidence"]
                    if item.get("source_document_id")
                }
            ),
        }
        if policy == "explicit_refresh" or (
            policy == "evaluate_archive"
            and reason not in {"verified_archive", "ranking_unavailable"}
        ):
            active_stage = "news_discovery"
            report_progress(
                "news_discovery",
                "running",
                "Đang tìm và cập nhật tin liên quan",
                "Tìm qua RSS và tìm kiếm; tái sử dụng bài đã xử lý khi còn mới.",
            )
            # Never hold a read transaction or a write lock over network I/O.
            db.commit()
            since = monotonic()
            try:
                target = missing_scope(query, missing, result)
                if retrieval_mode == "hybrid":
                    # Discovery needs the URL inventory, not just the Gemini shortlist.
                    documents = archive_input
                documents, collected_ids, discovery = await _refresh_archive(
                    target,
                    documents,
                    repository,
                    artifact_root=artifact_root,
                    settings=settings,
                    refresh=policy == "explicit_refresh",
                    deadline=deadline,
                    include_trace=request.options.include_trace,
                    times=times,
                )
                warnings.extend(discovery["warnings"])
                report_progress(
                    "news_discovery",
                    "warning" if discovery["status"] in {"partial", "failed"} else "completed",
                    "Chưa cập nhật được các nguồn bên ngoài"
                    if discovery["status"] == "failed"
                    else "Đã cập nhật với một số giới hạn"
                    if warnings
                    else "Đã hoàn tất lượt cập nhật",
                    ingestion_progress(discovery["counts"]),
                    counts={
                        "documents": len(documents),
                        "articles": discovery["counts"]["new_urls"],
                        **discovery["counts"],
                    },
                )
            except (TimeoutError, OSError, ValueError) as exc:
                db.rollback()
                warnings.append("news_discovery_unavailable")
                discovery = discovery_outcome(
                    mode=mode,
                    historical=historical,
                    attempted=True,
                    warnings=["news_discovery_unavailable"],
                    failed=True,
                )
                discovery["error_type"] = type(exc).__name__
                logger.warning("News discovery unavailable: %s", type(exc).__name__)
                report_progress(
                    "news_discovery",
                    "warning",
                    "Tạm chưa cập nhật được tin mới",
                    "Tiếp tục với bằng chứng hợp lệ đã lưu trong kho.",
                )
            times["discovery"] = _elapsed(since)
            if result is None or {doc.id: doc for doc in documents} != before:
                now = datetime.now(UTC)
                query = query.model_copy(
                    update={
                        "as_of": now,
                        "window_end": query.window_end if query.explicit_window else now,
                    }
                )
                result = None
            else:
                if retrieval_mode == "hybrid":
                    documents = evaluated_documents
                result["warnings"] = list(dict.fromkeys([*result["warnings"], *warnings]))
                db.commit()
        else:
            report_progress(
                "news_discovery",
                "completed",
                "Đã chọn kho tin đã lưu",
                "Kiểm tra mức liên quan và bằng chứng từ các phiên bản trong kho.",
            )
        active_stage = "news_verification"
        report_progress(
            "news_verification",
            "running",
            "Đang chọn tin và kiểm tra bằng chứng",
            "Kiểm tra thời gian, mã/chủ đề, trùng sự kiện và đoạn nguồn chính xác.",
        )
        if result is None:
            result, ranking_trace, documents = await evaluate(documents, warnings, retained)
        if mode == "live" and result["status"] == "success":
            final_reason, _ = assessment(query, result, documents, settings)
            if final_reason in {
                "missing_issuer",
                "missing_source",
                "missing_topic",
                "incomplete_coverage",
            } or (final_reason == "missing_detail" and requires_number(query.question)):
                result["status"] = "partial"
                result["warnings"].append("news_answer_coverage_incomplete")
            discovery["coverage"] = final_reason
        discovery["reason"] = reason
        if request.options.include_trace:
            if not discovery["attempted"]:
                discovery["search"] = {"searxng_called": False, "queries": [], "requests": []}
            discovery["archive"] = archive_trace
            discovery["timings_ms"] = {**times, "total": _elapsed(started)}
            discovery["evidence_status"] = result["status"]
            discovery["missing_tickers"] = missing
        # Internal handoff only: the final model needs the resolved boundary,
        # including a pinned snapshot's date when the client omitted as_of.
        result["_news_query_context"] = {
            "as_of": query.as_of.isoformat(),
            "window_start": query.window_start.isoformat(),
            "window_end": query.window_end.isoformat(),
            "window_basis": query.window_basis,
            "source_ids": list(query.source_ids),
            "requested_day": query.requested_day.isoformat() if query.requested_day else None,
            "explicit_window": query.explicit_window,
            "mode": query.mode,
        }
        selected = {
            str(evidence.get("source_document_id"))
            for claim in result.get("claims", [])
            for evidence in claim.get("evidence", [])
            if evidence.get("source_document_id")
        }
        if mode == "live":
            discovery["cited_versions"] = {
                "previously_saved": len(selected & previously_saved),
                "collected_this_turn": len(selected & (collected_ids - previously_saved)),
                "total": len(selected),
            }
        result["_news_discovery"] = discovery
        if retrieval_mode == "shadow" and ranking_trace is not None:
            # Run only after every legacy decision, including any live refresh.
            # No candidate, warning or quote from this call enters the answer.
            try:
                async with asyncio.timeout(max(0, deadline - monotonic())):
                    sample, spans, info = await shortlist(
                        HybridArchive(db), query, result["dataset_snapshot_id"], retained
                    )
                    rank_started = monotonic()
                    _, _, comparison = await prepare_semantic_news_ranker(
                        query, sample, gemini_text_to_sql, user_id=user_id,
                        question=literal, hybrid_spans=spans,
                    )
                    ranking_trace["shadow"] = {
                        **info, "ranking_ms": _elapsed(rank_started),
                        "status": comparison["status"],
                        "ranked_ids": comparison.get("ranked_ids", []),
                    }
            except Exception as exc:
                db.rollback()
                ranking_trace["shadow"] = {"fallback": type(exc).__name__}
        if request.options.include_trace and ranking_trace is not None:
            result["_news_ranking"] = ranking_trace
        if isinstance(result.get("_news_research"), dict):
            # The editor needs coverage, not engine diagnostics or search terms.
            result["_news_research"]["source_status"] = {
                key: discovery[key] for key in ("effective_mode", "attempted", "status", "counts")
            }
        report_progress(
            "news_verification",
            "completed" if selected else "warning",
            "Đã chọn các tin có bằng chứng" if selected else "Chưa đủ bài phù hợp để kết luận",
            "Giữ nguyên nguồn và mức xác minh của từng nhận định.",
            counts={"articles": len(selected), "claims": len(result.get("claims", []))},
        )
        return result
    except NewsSnapshotNotFound:
        return unavailable(request, "news_snapshot_not_found", stage=active_stage)
    except ValueError:
        db.rollback()
        return unavailable(request, "news_snapshot_integrity_failed", stage=active_stage)
    except SQLAlchemyError:
        db.rollback()
        logger.exception("News repository unavailable")
        return unavailable(request, "news_storage_unavailable", stage=active_stage)
