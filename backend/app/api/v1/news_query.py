"""News orchestration boundary; discovery never bypasses persisted evidence."""

import asyncio
import logging
from datetime import UTC
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.application.service import NewsService
from app.contexts.news.infrastructure.llm_ranking import prepare_news_ranker
from app.contexts.news.infrastructure.providers import LiveNewsCollector
from app.contexts.news.infrastructure.repository import (
    NewsSnapshotNotFound,
    SqlAlchemyNewsRepository,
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


def unavailable(request, warning: str, *, stage: str = "news_verification") -> dict[str, object]:
    report_progress(
        stage,
        "warning",
        "Chưa đủ bằng chứng tin tức",
        "Không thay bằng tin ngoài thời điểm hoặc nguồn chưa được kiểm tra.",
    )
    return {
        "trace_id": f"tr_{uuid4().hex[:12]}",
        "status": "insufficient_evidence",
        "answer": "Chưa có đủ bằng chứng tin tức đúng nguồn và thời điểm để trả lời câu hỏi này.",
        "claims": [],
        "warnings": [warning],
        "dataset_snapshot_id": request.dataset_snapshot_id or "news-unavailable",
    }


async def answer_news_request(
    request, db: Session, user_id: str = "demo-user"
) -> dict[str, object]:
    report_progress("news_storage", "running", "News Agent đang đọc kho tin đã lưu")
    active_stage = "news_storage"
    settings = get_settings()
    mode = request.options.news_mode or settings.news_mode
    # Explicit historical/snapshot requests are isolated from all web discovery.
    if request.dataset_snapshot_id or request.context.as_of is not None:
        mode = "snapshot"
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
    query = plan_news_query(
        request.question,
        context_as_of=boundary,
        context_ticker=request.context.ticker,
        top_k=request.options.top_k,
        snapshot_id=request.dataset_snapshot_id,
        mode=mode,
        period=request.context.period,
    )
    artifact_root = Path(settings.news_artifact_dir)
    if not artifact_root.is_absolute():
        artifact_root = Path(__file__).resolve().parents[4] / artifact_root
    repository = SqlAlchemyNewsRepository(db, artifact_root=artifact_root)
    warnings: list[str] = []
    try:
        documents = repository.load_documents(request.dataset_snapshot_id)
        report_progress(
            "news_storage",
            "completed",
            "Đã đọc kho bằng chứng",
            "Các phiên bản sẽ tiếp tục được lọc theo thời điểm phân tích.",
            counts={"documents": len(documents)},
        )
        if mode == "live":
            active_stage = "news_discovery"
            report_progress(
                "news_discovery",
                "running",
                "Đang tìm và cập nhật tin liên quan",
                "Tìm qua RSS và tìm kiếm; tái sử dụng bài đã xử lý khi còn mới.",
            )
            try:
                incoming, provider_warnings = await asyncio.wait_for(
                    collector(
                        settings.news_searxng_url, settings.news_max_articles, str(artifact_root)
                    ).collect(query, existing_documents=documents),
                    timeout=settings.news_timeout_seconds,
                )
                warnings.extend(provider_warnings)
                with db.begin_nested():
                    repository.save_documents(incoming)
                documents = repository.load_documents()
                report_progress(
                    "news_discovery",
                    "warning" if provider_warnings else "completed",
                    "Đã cập nhật với một số giới hạn"
                    if provider_warnings
                    else "Đã hoàn tất lượt cập nhật",
                    (
                        f"Đã lưu {len(incoming)} bài mới. "
                        if incoming
                        else "Không có bài mới được thêm vào kho. "
                    )
                    + (
                        "Một số nguồn hoặc kết quả chưa đủ điều kiện; tiếp tục kiểm tra tin đã lưu."
                        if provider_warnings
                        else "Tiếp tục lọc mức liên quan và kiểm tra bằng chứng."
                    ),
                    counts={"documents": len(documents), "articles": len(incoming)},
                )
            except (TimeoutError, OSError, ValueError) as exc:
                warnings.append("news_discovery_unavailable")
                logger.warning("News discovery unavailable: %s", type(exc).__name__)
                report_progress(
                    "news_discovery",
                    "warning",
                    "Tạm chưa cập nhật được tin mới",
                    "Tiếp tục với bằng chứng hợp lệ đã lưu trong kho.",
                )
            # Newly captured articles only become available after quality checks.
            query = plan_news_query(
                request.question,
                context_ticker=request.context.ticker,
                top_k=request.options.top_k,
                mode=mode,
                period=request.context.period,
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
        ranker = SafeFallbackRanker(
            make_ranker(
                settings.news_retrieval,
                model=settings.news_embedding_model,
                reranker=settings.news_reranker_model,
                device=settings.news_model_device,
                qdrant_url=settings.qdrant_url if settings.news_use_qdrant else "",
            )
        )
        answer_ranker = ranker
        if settings.news_llm_ranking and gemini_text_to_sql.enabled():
            answer_ranker, ranking_warnings = await prepare_news_ranker(
                query, documents, ranker, gemini_text_to_sql, user_id=user_id
            )
            warnings.extend(ranking_warnings)
        result = await asyncio.to_thread(
            NewsService(answer_ranker).answer, query, documents, snapshot_id, warnings
        )
        # Internal handoff only: the final model needs the resolved boundary,
        # including a pinned snapshot's date when the client omitted as_of.
        result["_news_query_context"] = {
            "as_of": query.as_of.isoformat(),
            "window_start": query.window_start.isoformat(),
            "window_end": query.window_end.isoformat(),
            "explicit_window": query.explicit_window,
            "mode": query.mode,
        }
        result["warnings"] = list(dict.fromkeys([*result["warnings"], *ranker.warnings]))
        db.commit()
        selected = {
            str(evidence.get("source_document_id"))
            for claim in result.get("claims", [])
            for evidence in claim.get("evidence", [])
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
