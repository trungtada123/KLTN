"""News orchestration boundary; discovery never bypasses persisted evidence."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.contexts.news.application.planner import (
    explicit_web_news_requested,
    news_knowledge_day,
    plan_news_query,
    resolve_news_mode,
)
from app.contexts.news.application.service import NewsService
from app.contexts.news.application.source_status import discovery_outcome, ingestion_progress
from app.contexts.news.domain.models import NewsDocument, NewsQuery
from app.contexts.news.infrastructure.llm_ranking import prepare_news_ranker, prepare_semantic_news_ranker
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
from app.db.models import DatasetSnapshotRecord

logger = logging.getLogger(__name__)


@lru_cache(maxsize=4)
def collector(searxng_url: str, max_articles: int, cache_root: str) -> LiveNewsCollector:
    return LiveNewsCollector(
        searxng_url=searxng_url, max_articles=max_articles, cache_root=cache_root
    )


async def _has_current_saved_answer(
    query: NewsQuery, documents: list[NewsDocument], refresh_interval: int,
) -> bool:
    recent_cutoff = query.as_of - timedelta(seconds=2 * refresh_interval)
    recent_ids = {
        document.id for document in documents
        if recent_cutoff <= document.ingested_at <= query.as_of
    }
    if not recent_ids:
        return False
    # Confirm the actual request can be answered before deciding to skip discovery.
    preview = await asyncio.to_thread(NewsService().answer, query, documents)
    return preview["status"] == "success" and any(
        evidence.get("source_document_id") in recent_ids
        for claim in preview["claims"] for evidence in claim["evidence"]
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
    use_semantic_ranking = settings.news_retrieval == "semantic"
    historical = bool(
        request.dataset_snapshot_id or request.context.as_of is not None
        or news_knowledge_day(query.question)
    )
    discovery = discovery_outcome(mode=mode, historical=historical, attempted=False)
    try:
        documents = repository.load_documents(request.dataset_snapshot_id)
        previously_saved = {document.id for document in documents} if mode == "live" else set()
        collected_ids = set()
        report_progress(
            "news_storage",
            "completed",
            "Đã đọc kho bằng chứng",
            "Các phiên bản sẽ tiếp tục được lọc theo thời điểm phân tích.",
            counts={"documents": len(documents)},
        )
        use_saved_answer = (
            mode == "live" and not force_refresh
            and request.options.news_mode != "live"
            and not explicit_web_news_requested(request.question)
            and (use_semantic_ranking or await _has_current_saved_answer(
                query, documents, settings.news_worker_interval_seconds,
            ))
        )
        if mode == "live" and not use_saved_answer:
            active_stage = "news_discovery"
            report_progress(
                "news_discovery",
                "running",
                "Đang tìm và cập nhật tin liên quan",
                "Tìm qua RSS và tìm kiếm; tái sử dụng bài đã xử lý khi còn mới.",
            )
            try:
                async with NewsObservationBatch(
                    getattr(settings, "operations_status_dir", None), "live_rss"
                ):
                    collected = await asyncio.wait_for(
                        collector(
                            settings.news_searxng_url, settings.news_max_articles, str(artifact_root)
                        ).collect(query, existing_documents=documents),
                        timeout=settings.news_timeout_seconds,
                    )
                incoming, provider_warnings = collected
                ingestion = classify_ingestion(incoming, documents)
                warnings.extend(provider_warnings)
                with db.begin_nested():
                    repository.save_documents(incoming)
                collected_ids = {document.id for document in incoming}
                ingestion = getattr(repository, "last_save_stats", ingestion)
                discovery = discovery_outcome(
                    mode=mode,
                    historical=historical,
                    attempted=True,
                    warnings=provider_warnings,
                    counts=ingestion,
                    collector_stats=getattr(collected, "stats", {}),
                )
                if request.options.include_trace:
                    discovery["shortlist"] = getattr(collected, "shortlist", [])
                documents = repository.load_documents()
                report_progress(
                    "news_discovery",
                    "warning" if discovery["status"] in {"partial", "failed"} else "completed",
                    "Chưa cập nhật được các nguồn bên ngoài"
                    if discovery["status"] == "failed"
                    else "Đã cập nhật với một số giới hạn"
                    if provider_warnings
                    else "Đã hoàn tất lượt cập nhật",
                    ingestion_progress(discovery["counts"])
                    + (
                        "Một số nguồn hoặc kết quả chưa đủ điều kiện; tiếp tục kiểm tra tin đã lưu."
                        if provider_warnings
                        else "Tiếp tục lọc mức liên quan và kiểm tra bằng chứng."
                    ),
                    counts={
                        "documents": len(documents),
                        "articles": discovery["counts"]["new_urls"],
                        **discovery["counts"],
                    },
                )
            except (TimeoutError, OSError, ValueError) as exc:
                warnings.append("news_discovery_unavailable")
                discovery = discovery_outcome(
                    mode=mode,
                    historical=historical,
                    attempted=True,
                    warnings=["news_discovery_unavailable"],
                    failed=True,
                )
                logger.warning("News discovery unavailable: %s", type(exc).__name__)
                report_progress(
                    "news_discovery",
                    "warning",
                    "Tạm chưa cập nhật được tin mới",
                    "Tiếp tục với bằng chứng hợp lệ đã lưu trong kho.",
                )
            # Newly captured articles only become available after quality checks.
            if planned_query is not None:
                now = datetime.now(UTC)
                # Only the source knowledge boundary advances after refresh.
                # Keep an explicit publication interval and all typed slots.
                query = planned_query.model_copy(
                    update={
                        "as_of": now,
                        "window_end": planned_query.window_end
                        if planned_query.explicit_window
                        else now,
                    }
                )
            else:
                query = plan_news_query(
                    request.question,
                    context_ticker=request.context.ticker,
                    top_k=request.options.top_k,
                    mode=mode,
                    period=request.context.period,
                )
        elif use_saved_answer:
            report_progress(
                "news_discovery",
                "completed",
                "Đã chọn kho tin đã lưu",
                "Kiểm tra mức liên quan và bằng chứng từ các phiên bản trong kho.",
            )
        else:
            report_progress(
                "news_discovery",
                "completed",
                "Chỉ dùng bộ dữ liệu đã lưu",
                "Chế độ lịch sử/snapshot không gọi web lấy tin hiện tại.",
            )
        active_stage = "news_verification"
        report_progress(
            "news_verification",
            "running",
            "Đang chọn tin và kiểm tra bằng chứng",
            "Kiểm tra thời gian, mã/chủ đề, trùng sự kiện và đoạn nguồn chính xác.",
        )
        snapshot_id = request.dataset_snapshot_id or repository.freeze_snapshot(
            as_of=query.as_of,
            document_ids=[doc.id for doc in documents if doc.available_at <= query.as_of],
        )
        documents = repository.load_documents(snapshot_id)
        # Publish the frozen input before any asynchronous ranking. Holding a
        # snapshot/upsert lock across that await can block a second request's
        # synchronous PostgreSQL call and stall the event loop for both turns.
        db.commit()
        ranking_trace = None
        fallback_warnings = []
        if use_semantic_ranking:
            query = query.model_copy(update={"semantic_ranking": True})
            answer_ranker, ranking_warnings, ranking_trace = await prepare_semantic_news_ranker(
                query, documents, gemini_text_to_sql, user_id=user_id,
                question=ranking_question or request.question,
            )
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
                    query, documents, ranker, gemini_text_to_sql, user_id=user_id,
                )
                warnings.extend(ranking_warnings)
        result = await asyncio.to_thread(
            NewsService(answer_ranker).answer, query, documents, snapshot_id, warnings,
            include_trace=request.options.include_trace,
        )
        if "news_semantic_ranking_unavailable" in warnings:
            result["answer"] = "Tạm thời chưa xếp hạng được các bài trong kho theo câu hỏi này."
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
        if request.options.include_trace and ranking_trace is not None:
            result["_news_ranking"] = ranking_trace
        if isinstance(result.get("_news_research"), dict):
            result["_news_research"]["source_status"] = discovery
        result["warnings"] = list(dict.fromkeys([*result["warnings"], *fallback_warnings]))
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
