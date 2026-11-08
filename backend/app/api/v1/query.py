import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, get_ident
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.v1.credentials import Vault, request_vault, start_fcdata_session
from app.api.v1.financial_reports import Identity, conversation_report_owner
from app.api.v1.market import provider as market_provider
from app.api.v1.news_query import answer_news_request
from app.contexts.identity.application.credential_vault import ProviderService
from app.contexts.market.application.service import MarketService
from app.contexts.market.infrastructure.ssi_client import SsiFcDataClient
from app.contexts.market.infrastructure.ssi_normalizers import normalize_daily_summary
from app.contexts.news.application.planner import (
    plan_news_query,
    requires_market,
    requires_news,
    resolve_news_mode,
)
from app.contexts.news.application.research_intent import news_research_intent
from app.contexts.news.infrastructure.models import (
    NewsDocumentRecord,
    NewsSourceRecord,
    SourceDocumentRecord,
)
from app.contexts.query.application.conversation_history import (
    TURN_CONTEXT_AVAILABLE,
    ConversationConflict,
    ConversationNotFound,
    FollowupResolution,
    TurnInProgress,
    begin_turn,
    ensure_owned_conversation,
    finish_turn,
    history_status,
    owner_hash,
    resolve_followup,
    response_for_duplicate,
)
from app.contexts.query.application.news_synthesis import synthesize_news_result
from app.contexts.query.application.progress import progress_sink, report_progress
from app.contexts.query.application.service import QueryService
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    QUERY_SCHEMA,
    GeminiRateLimitError,
    GeminiUnavailable,
    execute_readonly_sql,
    gemini_text_to_sql,
)
from app.contexts.query.infrastructure.trace_repository import (
    associate_conversation,
    load_result,
    persist_result,
)
from app.core.config import get_settings
from app.db.models import ConversationTurnRecord, DatasetSnapshotRecord
from app.db.session import get_db
from app.integrations.financial_intent import classify_financial_intent, is_new_ordinary_request
from app.integrations.financial_report_selection import FOLLOWUP, fold
from app.integrations.financial_reports import FinancialReports, ReportError, report_wait

router = APIRouter(prefix="/query", tags=["query"])
logger = logging.getLogger(__name__)
service = QueryService(MarketService(market_provider))
_chat_sessions: dict[str, str] = {}


@dataclass(slots=True)
class _LiveCacheEntry:
    expires_at: float
    ticker: str
    rows: list[dict[str, object]]


_live_cache: dict[tuple[str, str], _LiveCacheEntry] = {}
_live_locks: dict[tuple[str, str], asyncio.Lock] = {}
_LIVE_CACHE_SECONDS = 15.0


def _is_greeting(question: str) -> bool:
    normalized = " ".join(question.lower().strip().split())
    return normalized in {
        "hello",
        "hi",
        "hey",
        "chào",
        "chào bạn",
        "xin chào",
        "alo",
    }


async def _load_live_rows(
    question: str,
    user_id: str,
    vault: object,
) -> tuple[str, list[dict[str, object]]]:
    ticker = service.ticker_for(question)
    if ticker is None:
        raise LookupError("ticker_required")
    session_id = _chat_sessions.get(user_id)
    token = vault.access_token(session_id, user_id, ProviderService.FCDATA) if session_id else None  # type: ignore[attr-defined]
    if token is None:
        session = await start_fcdata_session(vault, user_id)  # type: ignore[arg-type]
        session_id = session.session_id
        _chat_sessions[user_id] = session_id
        token = vault.access_token(session_id, user_id, ProviderService.FCDATA)  # type: ignore[attr-defined]
    if not token:
        raise LookupError("fcdata_session_unavailable")
    end = datetime.now(UTC)
    start = end - timedelta(days=1000)
    # securitiesSummary accepts a bounded page and, unlike the OHLC contract,
    # is available for every equity in the FCData entitlement. The first
    # 1000-row page contains the current sessions; normalize and sort below.
    payload = await asyncio.wait_for(
        SsiFcDataClient(token).securities_summary(ticker, start, end, page_index=1, page_size=1000),
        timeout=28,
    )
    rows = normalize_daily_summary(payload, ticker=ticker)
    return ticker, rows


async def _live_rows(
    question: str,
    user_id: str,
    vault: object,
    *,
    force_refresh: bool = False,
) -> tuple[str, list[dict[str, object]]]:
    ticker = service.ticker_for(question)
    if ticker is None:
        raise LookupError("ticker_required")
    cache_key = (user_id, ticker)
    lock = _live_locks.setdefault(cache_key, asyncio.Lock())
    async with lock:
        now = datetime.now(UTC).timestamp()
        cached = _live_cache.get(cache_key)
        if cached is not None and not force_refresh and cached.expires_at > now:
            return cached.ticker, cached.rows
        resolved_ticker, rows = await _load_live_rows(
            question,
            user_id,
            vault,
        )
        expired = [key for key, entry in _live_cache.items() if entry.expires_at <= now]
        for key in expired:
            _live_cache.pop(key, None)
        if len(_live_cache) >= 1024:
            _live_cache.pop(next(iter(_live_cache)))
        _live_cache[cache_key] = _LiveCacheEntry(
            expires_at=now + _LIVE_CACHE_SECONDS,
            ticker=resolved_ticker,
            rows=rows,
        )
    return resolved_ticker, rows


async def _compare_live_tickers(
    request: "QueryRequest", user_id: str, vault: object
) -> dict[str, object] | None:
    lowered = request.question.lower()
    comparison_terms = ("so sánh", "so sanh", "đối chiếu", "compare")
    tickers = service.tickers_for(request.question)
    if len(tickers) < 2 or not any(term in lowered for term in comparison_terms):
        return None
    first_ticker = tickers[0]
    first_rows = await _live_rows(
        f"Giá gần nhất {first_ticker}",
        user_id,
        vault,
        force_refresh=request.options.force_refresh,
    )
    other_results = await asyncio.gather(
        *(
            _live_rows(
                f"Giá gần nhất {ticker}",
                user_id,
                vault,
                force_refresh=request.options.force_refresh,
            )
            for ticker in tickers[1:]
        )
    )
    live_results = [first_rows, *other_results]
    claims: list[dict[str, object]] = []
    lines: list[str] = []
    base_result: dict[str, object] | None = None
    for ticker, (_, rows) in zip(tickers, live_results, strict=True):
        ticker_request = request.model_copy(update={"question": f"Giá gần nhất {ticker}"})
        ticker_result = service.answer_from_live_rows(ticker_request, rows, ticker)
        if ticker_result.get("status") != "success":
            continue
        ticker_claims = ticker_result.get("claims", [])
        if not isinstance(ticker_claims, list) or not ticker_claims:
            continue
        claim = ticker_claims[0]
        claims.extend(ticker_claims)
        value = claim.get("value")
        if isinstance(value, dict):
            lines.append(f"- **{ticker}:** {value.get('close')} VND (phiên {value.get('date')})")
        if base_result is None:
            base_result = ticker_result
    if base_result is None:
        return service.live_unavailable(request.question, None)
    base_result["answer"] = "### So sánh giá gần nhất\n\n" + "\n".join(lines)
    base_result["claims"] = claims
    base_result["warnings"] = ["live_comparison", "ssi_securities_summary"]
    return base_result


@router.get("/gemini/status")
def gemini_status() -> dict[str, object]:
    """Expose configuration state without ever exposing the Gemini key."""
    return {
        "enabled": gemini_text_to_sql.enabled(),
        "model": get_settings().gemini_model,
        "requests_per_minute": get_settings().gemini_requests_per_minute,
        "requests_per_day": get_settings().gemini_requests_per_day,
    }


@router.get("/news/library")
def news_library(
    limit: int = Query(default=50, ge=1, le=100),
    search: str = Query(default="", max_length=100),
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, object]:
    """Browse canonical public-news metadata; full publisher text is not exposed."""
    partition = [SourceDocumentRecord.source_id, SourceDocumentRecord.canonical_url]
    versions = select(
        SourceDocumentRecord.id.label("source_id"),
        func.row_number()
        .over(
            partition_by=partition,
            order_by=[SourceDocumentRecord.available_at.desc(), SourceDocumentRecord.id.desc()],
        )
        .label("ordinal"),
        func.count().over(partition_by=partition).label("version_count"),
    ).subquery()
    try:
        total_versions = db.scalar(select(func.count()).select_from(SourceDocumentRecord)) or 0
        total_articles = (
            db.scalar(select(func.count()).select_from(versions).where(versions.c.ordinal == 1))
            or 0
        )
        statement = (
            select(
                SourceDocumentRecord,
                NewsDocumentRecord,
                NewsSourceRecord.name,
                versions.c.version_count,
            )
            .join(versions, versions.c.source_id == SourceDocumentRecord.id)
            .join(
                NewsDocumentRecord, NewsDocumentRecord.source_document_id == SourceDocumentRecord.id
            )
            .join(NewsSourceRecord, NewsSourceRecord.id == SourceDocumentRecord.source_id)
            .where(versions.c.ordinal == 1)
            .order_by(SourceDocumentRecord.published_at.desc().nulls_last())
        )
        if search.strip():
            escaped = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            statement = statement.where(
                or_(
                    SourceDocumentRecord.title.ilike(pattern, escape="\\"),
                    NewsSourceRecord.name.ilike(pattern, escape="\\"),
                    cast(NewsDocumentRecord.annotation_payload, String).ilike(pattern, escape="\\"),
                )
            )
        filtered_articles = db.scalar(select(func.count()).select_from(statement.subquery())) or 0
        rows = db.execute(statement.limit(limit)).all()
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail="news storage unavailable") from exc
    return {
        "total_articles": total_articles,
        "total_versions": total_versions,
        "filtered_articles": filtered_articles,
        "storage": "database",
        "content_policy": "excerpts_and_links",
        "items": [
            {
                "id": article.id,
                "title": article.title,
                "source": source,
                "url": article.canonical_url,
                "published_at": article.published_at,
                "updated_at": article.updated_at,
                "available_at": article.available_at,
                "version_count": count,
                "tickers": annotated.annotation_payload.get("tickers", []),
            }
            for article, annotated, source, count in rows
        ],
    }


@router.get("/schema")
def query_schema() -> dict[str, object]:
    """Describe data available to chat without exposing secrets or private tables."""
    return {
        "provider": "FinAgent",
        "capabilities": [
            "Giá OHLCV theo mã, sàn, khung thời gian và ngày",
            "Sự kiện giá/khối lượng và nguồn cung cấp",
            "Chỉ báo SMA, RSI, MACD, lợi suất và biến động",
            "Fundamentals: vốn hóa, P/E, P/B, EPS, ROE, tỷ suất cổ tức",
            "Thống kê, lọc, xếp hạng và so sánh trên dữ liệu đã lưu",
            "Tin tức theo thực thể, thời gian và bằng chứng nguồn; sự kiện còn liên quan",
        ],
        "schema": QUERY_SCHEMA,
        "private_data": (
            "Danh mục, số dư, giao dịch và thông tin xác thực không được truy vấn "
            "qua chat công khai."
        ),
    }


class QueryContext(BaseModel):
    ticker: str | None = Field(default=None, min_length=1, max_length=16)
    period: str | None = None
    as_of: datetime | None = None
    portfolio_id: str | None = None

    @field_validator("as_of")
    @classmethod
    def aware_as_of(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("as_of phải có múi giờ")
        return value


class FinancialFollowup(BaseModel):
    turn_id: Identity
    revision: int = Field(ge=1, strict=True)
    option_id: Identity | None = None


class QueryOptions(BaseModel):
    include_trace: bool = True
    top_k: int = Field(default=8, ge=1, le=50)
    force_refresh: bool = False
    news_mode: Literal["live", "snapshot"] | None = None
    financial_followup: FinancialFollowup | None = None
    financial_new_question: bool = False


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    context: QueryContext = Field(default_factory=QueryContext)
    dataset_snapshot_id: str | None = None
    options: QueryOptions = Field(default_factory=QueryOptions)
    channel: str = Field(default="web", pattern="^(web|telegram)$")
    conversation_id: UUID | None = None
    client_turn_id: UUID | None = None


class QueryResponse(BaseModel):
    trace_id: str
    status: str
    answer: str
    claims: list[dict[str, object]]
    warnings: list[str]
    dataset_snapshot_id: str
    conversation_id: UUID | None = None
    turn_id: UUID | None = None
    financial: dict | None = None


async def _query_market(
    request: QueryRequest,
    vault: Annotated[Vault, Depends(request_vault)],  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    x_user_id: str | None = Header(default=None),
    *,
    finalize: bool = True,
) -> QueryResponse:
    report_progress(
        "market",
        "running",
        "Market Agent đang tra cứu dữ liệu",
        "Đối chiếu mã, thời gian và nguồn thị trường được cấu hình.",
    )
    user_id = x_user_id or "demo-user"
    orchestration: dict[str, object] | None = None
    if finalize and gemini_text_to_sql.enabled():
        try:
            orchestration = await asyncio.wait_for(
                gemini_text_to_sql.orchestrate(request.question, user_id=user_id),
                timeout=18,
            )
        except (TimeoutError, GeminiRateLimitError, GeminiUnavailable, json.JSONDecodeError):
            # Agent selection is an enhancement; deterministic providers still
            # answer when the orchestrator is temporarily unavailable.
            orchestration = None
    sql_mode = (
        gemini_text_to_sql.enabled()
        and os.getenv("MARKET_DATA_MODE", get_settings().market_data_mode).lower() == "database"
        and bool(os.getenv("DATABASE_URL", "").strip())
    )
    if sql_mode:
        try:
            agent_context = ""
            if orchestration:
                agent_context = (
                    "\nOrchestrator đã chọn agent: "
                    + str(orchestration.get("agents"))
                    + "; keywords: "
                    + str(orchestration.get("keywords"))
                    + "; intent: "
                    + str(orchestration.get("intent"))
                )
            plan = await gemini_text_to_sql.plan_sql(
                request.question + agent_context, user_id=user_id
            )
            rows = execute_readonly_sql(
                db, plan["sql"], max_rows=min(request.options.top_k * 10, 100)
            )
            result = service.answer(request)
            result["answer"] = (
                await gemini_text_to_sql.answer(
                    request.question, plan["sql"], rows, user_id=user_id
                )
                if finalize
                else "Dữ liệu thị trường đã truy vấn: "
                + json.dumps(rows, ensure_ascii=False, default=str)
            )
            result["status"] = "success" if rows else "insufficient_evidence"
            result["claims"] = (
                [
                    {
                        "id": f"sql_{result['trace_id']}",
                        "metric": "database_query",
                        "value": {"row_count": len(rows), "rows": rows},
                        "source": "FinAgent market database",
                    }
                ]
                if rows
                else []
            )
            result["warnings"] = ["text_to_sql", "read_only_sql", "database_mode"]
        except (
            GeminiRateLimitError,
            GeminiUnavailable,
            json.JSONDecodeError,
            ValueError,
            SQLAlchemyError,
        ) as exc:
            category = "rate_limit" if isinstance(exc, GeminiRateLimitError) else "unavailable"
            result = service.answer(request)
            result["status"] = "insufficient_evidence"
            result["answer"] = (
                "Không thể hoàn tất truy vấn dữ liệu đã lưu. Hãy thử diễn đạt lại "
                "câu hỏi hoặc kiểm tra cấu hình dịch vụ."
            )
            result["claims"] = []
            result["warnings"] = [f"text_to_sql_{category}"]
    elif get_settings().ssi_live_enabled:
        if request.context.as_of is not None or request.dataset_snapshot_id:
            report_progress(
                "market",
                "warning",
                "Chưa có dữ liệu SSI tại mốc yêu cầu",
                "Không dùng giá hiện tại thay cho bằng chứng lịch sử.",
            )
            return QueryResponse(
                trace_id=f"tr_{os.urandom(16).hex()}",
                status="insufficient_evidence",
                answer=(
                    "Nhánh SSI trực tiếp chưa có snapshot được kiểm chứng tại mốc bạn chọn. "
                    "Chưa thể kết luận bằng giá hiện tại; hãy chọn dữ liệu lịch sử phù hợp "
                    "hoặc hỏi ở chế độ hiện tại."
                ),
                claims=[],
                warnings=["market_historical_snapshot_unavailable"],
                dataset_snapshot_id=request.dataset_snapshot_id or "market-snapshot-unavailable",
            )
        try:
            if _is_greeting(request.question):
                result = {
                    "trace_id": f"tr_{os.urandom(16).hex()}",
                    "status": "success",
                    "answer": (
                        "Chào bạn, mình là FinAgent. Bạn có thể hỏi giá, OHLCV, "
                        "lịch sử, RSI/SMA/MACD hoặc so sánh các mã cổ phiếu."
                    ),
                    "claims": [],
                    "warnings": [],
                    "dataset_snapshot_id": "ssi-fcdata-live",
                }
                report_progress("market", "completed", "Đã xử lý lời chào", counts={"claims": 0})
                return QueryResponse.model_validate(result)
            result = await _compare_live_tickers(request, user_id, vault)
            if result is None:
                ticker, rows = await _live_rows(
                    request.question,
                    user_id,
                    vault,
                    force_refresh=request.options.force_refresh,
                )
                result = service.answer_from_live_rows(request, rows, ticker)
        except LookupError as exc:
            if str(exc) == "ticker_required":
                result = service.live_unavailable(request.question, None)
                result["answer"] = (
                    "Ở chế độ SSI live, hãy nêu rõ mã cổ phiếu. Truy vấn tổng quan "
                    "thị trường chưa được nối với SSI indexSummary; không thay bằng "
                    "dữ liệu mẫu."
                )
                result["warnings"] = ["ticker_required_for_live_market_query"]
            else:
                result = service.live_unavailable(request.question, None)
        except Exception:
            # Live mode must never silently substitute fixture data.
            logger.exception(
                "SSI live query failed for ticker=%s", service.ticker_for(request.question)
            )
            result = service.live_unavailable(
                request.question, service.ticker_for(request.question)
            )
        if (
            result.get("status") == "success"
            and finalize
            and gemini_text_to_sql.enabled()
            and result.get("claims")
        ):
            report_progress(
                "synthesis",
                "running",
                "Đang diễn đạt kết quả thị trường",
                "Mô hình sử dụng các dữ liệu đã được tra cứu.",
            )
            try:
                result["answer"] = await asyncio.wait_for(
                    gemini_text_to_sql.answer_live(
                        request.question,
                        str(result.get("answer") or ""),
                        [claim for claim in result.get("claims", []) if isinstance(claim, dict)],
                        user_id=user_id,
                    ),
                    timeout=18,
                )
            except (TimeoutError, GeminiRateLimitError, GeminiUnavailable):
                # Natural-language rendering is optional; preserve the verified
                # deterministic answer when the LLM is unavailable.
                pass
    else:
        result = service.answer(request)
    # Live/fixture answers are already deterministic and evidence-backed. Do
    # not ask Gemini to rewrite them: that can introduce a second, unsupported
    # answer when the provider returned no matching ticker/data.
    report_progress(
        "market",
        "completed" if result.get("status") == "success" else "warning",
        "Đã nhận dữ liệu thị trường" if result.get("claims") else "Dữ liệu thị trường chưa đủ",
        counts={"claims": len(result.get("claims", []))},
    )
    if finalize and (
        __import__("os").getenv("QUERY_TRACE_MODE", get_settings().query_trace_mode).lower()
        == "database"
    ):
        report_progress("trace", "running", "Đang lưu phiên bằng chứng")
        persist_result(
            db,
            result=result,
            question=request.question,
            user_id=x_user_id,
            as_of=request.context.as_of,
        )
        report_progress("trace", "completed", "Đã lưu phiên bằng chứng")
    return QueryResponse.model_validate(result)


async def _compose_final_answer(
    request: QueryRequest,
    result: dict,
    user_id: str | None,
    *,
    market_answer: str | None = None,
) -> dict:
    """Apply the same evidence-bound final composer to web and bot requests."""
    artifact_root = Path(get_settings().news_artifact_dir)
    if not artifact_root.is_absolute():
        artifact_root = Path(__file__).resolve().parents[4] / artifact_root
    return await synthesize_news_result(
        request.question,
        result,
        gemini_text_to_sql,
        user_id=user_id or "demo-user",
        cache_root=artifact_root / "final-synthesis" / get_settings().gemini_model,
        market_answer=market_answer,
        interpretation_context={
            "context": request.context.model_dump(mode="json", exclude_none=True),
            "dataset_snapshot_id": result.get("dataset_snapshot_id"),
            "requested_snapshot_id": request.dataset_snapshot_id,
            "news_mode": resolve_news_mode(
                request.question,
                request.options.news_mode,
                get_settings().news_mode,
                historical=bool(request.dataset_snapshot_id or request.context.as_of is not None),
            ),
            "resolved_news_window": result.get("_news_query_context"),
            "news_research": result.get("_news_research"),
        },
    )


async def _execute_query(
    request: QueryRequest,
    vault: Annotated[Vault, Depends(request_vault)],
    db: Session = Depends(get_db),  # noqa: B008
    x_user_id: str | None = Header(default=None),
    *, news_comparison_baseline: dict | None = None,
) -> QueryResponse:
    report_progress("routing", "running", "Đang xác định nhu cầu và chọn agent")
    use_news = get_settings().news_enabled and (
        requires_news(request.question) or request.options.news_mode is not None
    )
    agents = ["news"] if use_news else ["market"]
    if use_news and requires_market(request.question):
        agents.append("market")
    agents.append("synthesis")
    report_progress(
        "routing",
        "completed",
        "Đã chọn nhánh xử lý",
        "Lựa chọn theo câu hỏi, nguồn dữ liệu và thời điểm phân tích.",
        agents=agents,
    )
    if not use_news:
        response = await _query_market(request, vault, db, x_user_id, finalize=False)
        result = await _compose_final_answer(
            request,
            response.model_dump(exclude_none=True),
            x_user_id,
            market_answer=response.answer,
        )
        if get_settings().query_trace_mode == "database":
            persist_result(
                db,
                result=result,
                question=request.question,
                user_id=x_user_id,
                as_of=request.context.as_of,
            )
            result = load_result(db, str(result["trace_id"])) or result
            report_progress("trace", "completed", "Đã lưu phiên bằng chứng")
        service.register_result(result)
        report_progress(
            "synthesis",
            "completed",
            "Đã hoàn tất câu trả lời",
            "Kết quả giữ nguồn và giới hạn dữ liệu thực tế.",
        )
        return QueryResponse.model_validate(result)
    try:
        result = await answer_news_request(request, db, x_user_id or "demo-user")
        if news_comparison_baseline is not None:
            research = result.get("_news_research")
            if isinstance(research, dict):
                research["comparison_baseline"] = news_comparison_baseline
                boundary = datetime.fromisoformat(news_comparison_baseline["as_of"])
                research["new_document_ids"] = sorted({
                    str(e["source_document_id"])
                    for claim in result.get("claims", [])
                    for e in claim.get("evidence", [])
                    if e.get("source_document_id") and e.get("available_at")
                    and datetime.fromisoformat(str(e["available_at"]).replace("Z", "+00:00"))
                    > boundary
                })
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    market_answer = None
    if requires_market(request.question):
        market_request = request.model_copy(update={"dataset_snapshot_id": None})
        snapshot_only = resolve_news_mode(
            request.question,
            request.options.news_mode,
            get_settings().news_mode,
            historical=bool(request.dataset_snapshot_id or request.context.as_of is not None),
        ) == "snapshot"
        if snapshot_only:
            report_progress(
                "market",
                "warning",
                "Chưa có Market snapshot tương ứng",
                "Giữ thời điểm lịch sử; không lấy giá hiện tại để ghép vào.",
            )
            market_result = {
                "status": "insufficient_evidence",
                "claims": [],
                "answer": (
                    "Bộ dữ liệu tin tức này chưa chốt dữ liệu thị trường tương ứng; chưa "
                    "có bằng chứng giá để kết hợp tại cùng thời điểm."
                ),
                "warnings": ["market_snapshot_not_in_news_manifest"],
                "dataset_snapshot_id": "market-snapshot-unavailable",
            }
        else:
            market_response = await _query_market(
                market_request, vault, db, x_user_id, finalize=False
            )
            market_result = market_response.model_dump()
        market_claims = market_result["claims"]
        for ordinal, claim in enumerate(market_claims):
            claim["agent_claim_id"] = claim.get("id")
            claim["agent_trace_id"] = market_result.get("trace_id")
            claim["id"] = f"cl_{result['trace_id']}_market_{ordinal}"
            claim.setdefault("claim_type", "market_metric")
            claim.setdefault("support_status", "supported")
            claim.setdefault("dataset_snapshot_id", market_result["dataset_snapshot_id"])
        news_claims = result["claims"]
        result["claims"] = [*news_claims, *market_claims]
        result["answer"] = (
            f"{result['answer']}\n\n### Dữ liệu thị trường\n{market_result['answer']}"
        )
        market_answer = str(market_result["answer"])
        result["warnings"] = list(
            dict.fromkeys(
                [
                    *result["warnings"],
                    *market_result["warnings"],
                    "multi_source",
                    "market_and_news_have_separate_provenance",
                ]
            )
        )
        if result["status"] != "success" or market_result["status"] != "success":
            result["status"] = "partial" if result["claims"] else "insufficient_evidence"
    result = await _compose_final_answer(request, result, x_user_id, market_answer=market_answer)
    report_progress("trace", "running", "Đang lưu câu trả lời và bằng chứng")
    try:
        persist_result(
            db,
            result=result,
            question=request.question,
            user_id=x_user_id,
            as_of=request.context.as_of,
        )
        result = load_result(db, str(result["trace_id"])) or result
        report_progress(
            "trace",
            "completed",
            "Đã lưu phiên phân tích",
            "Có thể mở lại các nguồn và đoạn bằng chứng.",
        )
    except (SQLAlchemyError, ValueError):
        db.rollback()
        logger.warning("News trace persistence unavailable")
        result["warnings"] = list(
            dict.fromkeys([*result["warnings"], "trace_persistence_unavailable"])
        )
        report_progress("trace", "warning", "Chưa lưu được phiên bằng chứng")
    service.register_result(result)
    return QueryResponse.model_validate(result)


@dataclass(frozen=True, slots=True)
class _FinancialRoute:
    action: Literal["ask", "clarify", "followup", "mixed", "stale"]
    previous_id: str | None = None
    revision: int | None = None
    option_id: str | None = None
    document_bound: bool = False


_NEW_REPORT_QUESTION = re.compile(
    r"\b(?:bao nhieu|the nao|la gi|giai thich|cho (?:toi|minh) biet|"
    r"tinh (?:giup|chenh lech|ty le)|so sanh|"
    r"chenh lech|tom tat|co cong bo|co neu)\b"
)


def _financial_route(
    db: Session, request: QueryRequest, conversation_id: str,
) -> _FinancialRoute | None:
    intent = classify_financial_intent(request.question)
    choice = request.options.financial_followup
    if choice is None:
        if intent == "mixed":
            return _FinancialRoute("mixed")
        if intent == "ordinary" and is_new_ordinary_request(request.question):
            return None
    latest = db.scalar(
        select(ConversationTurnRecord)
        .where(
            ConversationTurnRecord.conversation_id == conversation_id,
            ConversationTurnRecord.status.in_(("success", "partial")),
            TURN_CONTEXT_AVAILABLE,
        )
        .order_by(ConversationTurnRecord.started_at.desc(), ConversationTurnRecord.id.desc())
        .limit(1)
    )
    previous = latest.response.get("financial") if latest and latest.response else None
    if choice is not None:
        if not isinstance(previous, dict) or (
            previous.get("status"), previous.get("turn_id"), previous.get("revision")
        ) != ("clarify", choice.turn_id, choice.revision):
            return _FinancialRoute("stale")
        return _FinancialRoute(
            "clarify", choice.turn_id, choice.revision, choice.option_id,
            document_bound=bool(previous.get("document_id")),
        )
    text = " ".join(fold(request.question).split())
    if isinstance(previous, dict):
        previous_id, revision = previous.get("turn_id"), previous.get("revision")
        if (
            previous.get("status") == "clarify"
            and not request.options.financial_new_question
            and (intent == "ordinary" or not _NEW_REPORT_QUESTION.search(text))
        ):
            return _FinancialRoute(
                "clarify", previous_id, revision, document_bound=bool(previous.get("document_id")),
            )
        if (
            previous.get("document_id")
            and previous.get("status") in {
                "draft", "partial", "insufficient_evidence", "review_required",
            }
            and FOLLOWUP.fullmatch(text)
        ):
            return _FinancialRoute("followup", previous_id)
    return _FinancialRoute("ask") if intent == "financial" else None


_REPORT_ERRORS = {
    404: "Không tìm thấy lượt hỏi báo cáo này. Bạn có thể đặt lại câu hỏi.",
    409: "Yêu cầu làm rõ đã thay đổi. Bạn có thể chọn lại hoặc đặt câu hỏi mới.",
    410: "Phiên hỏi báo cáo đã hết hạn. Bạn có thể đặt lại câu hỏi.",
    422: "Thông tin làm rõ chưa dùng được. Bạn có thể diễn đạt lại ngắn hơn.",
    429: "Bộ xử lý đang hoàn tất một lượt báo cáo tài chính. Bạn có thể thử lại sau.",
    503: "Dịch vụ báo cáo tài chính tạm thời chưa xử lý được câu hỏi này. Bạn có thể thử lại.",
    504: (
        "Đã hết thời gian chờ báo cáo tài chính. Lượt này có thể vẫn đang xử lý. "
        "Bạn có thể thử lại sau."
    ),
}


def _financial_unavailable(route: _FinancialRoute, status: int, message: str) -> dict:
    result = {
        "turn_id": uuid4().hex,
        "document_id": None,
        "revision": 1,
        "status": "temporarily_unavailable",
        "answer": message,
        "options": [],
        "citations": [],
    }
    if route.action == "clarify":
        assert route.previous_id is not None and route.revision is not None
        if route.document_bound and status != 429:
            # A worker can consume a clarification before the provider fails.
            # Restart from the original question if that session cannot resume.
            result["restart_from_turn_id"] = route.previous_id
            result["answer"] += " Hãy đặt lại câu hỏi gốc để tiếp tục."
        else:
            result["retry_followup"] = FinancialFollowup(
                turn_id=route.previous_id, revision=route.revision, option_id=route.option_id,
            ).model_dump(exclude_none=True)
    return result


class _FinancialQueryError(HTTPException):
    """A report error whose localized detail is safe to retain in chat history."""


async def _execute_financial(
    reports: FinancialReports, route: _FinancialRoute, question: str, owner: str
) -> QueryResponse:
    report_progress("financial", "running", "Đang kiểm tra báo cáo tài chính")
    wait_seconds = reports.settings.financial_reports_answer_wait_seconds
    stopped = Event()
    wait_token = report_wait.set((time.monotonic() + wait_seconds, stopped))
    try:
        # An in-flight IPC call keeps its slot. When it returns, a stopped
        # request may not start another worker phase.
        async with asyncio.timeout(wait_seconds):
            if route.action == "stale":
                raise ReportError(409, "FINANCIAL_REPORT_REVISION_CHANGED")
            if route.action == "mixed":
                financial = {
                    "turn_id": uuid4().hex,
                    "document_id": None,
                    "revision": 1,
                    "status": "insufficient_evidence",
                    "answer": (
                        "Bạn hãy tách câu hỏi báo cáo tài chính và câu hỏi thị trường hoặc "
                        "tin tức thành hai lượt để mình dùng đúng nguồn cho mỗi câu."
                    ),
                    "options": [],
                    "citations": [],
                }
            elif route.action == "clarify":
                assert route.previous_id is not None and route.revision is not None
                financial = await asyncio.to_thread(
                    reports.clarify, owner, route.previous_id, route.revision,
                    route.option_id, None if route.option_id else question,
                )
            else:
                financial = await asyncio.to_thread(
                    reports.ask, owner, None, question, route.previous_id,
                )
    except TimeoutError:
        financial = _financial_unavailable(route, 504, _REPORT_ERRORS[504])
    except ReportError as exc:
        message = _REPORT_ERRORS.get(exc.status, _REPORT_ERRORS[503])
        if exc.code == "FINANCIAL_REPORT_WORKER_WARMING":
            message = "Bộ xử lý báo cáo tài chính đang khởi động. Bạn có thể thử lại khi sẵn sàng."
        if exc.status not in {429, 503, 504}:
            raise _FinancialQueryError(exc.status, message) from None
        financial = _financial_unavailable(route, exc.status, message)
    finally:
        stopped.set()
        report_wait.reset(wait_token)
    financial_status = financial["status"]
    if financial_status == "temporarily_unavailable":
        report_progress("financial", "warning", "Chưa thể hoàn tất yêu cầu báo cáo tài chính")
        status = "partial"
    elif financial_status == "partial":
        report_progress(
            "financial", "warning", "Đã trả lời phần có nguồn; còn chỉ tiêu chưa xác minh",
        )
        status = "partial"
    else:
        report_progress("financial", "completed", "Đã xử lý câu hỏi báo cáo tài chính")
        status = "success" if financial_status == "draft" else "insufficient_evidence"
    return QueryResponse(
        trace_id=f"fr_{uuid4().hex}",
        status=status,
        answer=financial["answer"],
        claims=[],
        warnings=[],
        dataset_snapshot_id="financial_report",
        financial=financial,
    )


def _report_service(request: Request) -> FinancialReports | None:
    return getattr(request.app.state, "financial_reports", None)


ReportService = Annotated[FinancialReports | None, Depends(_report_service)]


def _owned_news_comparison_baseline(
    db: Session, request: QueryRequest, conversation_id: str, capability_hash: str,
) -> dict | None:
    """Only prior news evidence from this already-owned conversation is a baseline."""
    if not news_research_intent(request.question).compare_previous:
        return None
    ensure_owned_conversation(db, capability_hash, conversation_id)
    requested = plan_news_query(request.question, context_ticker=request.context.ticker)
    previous = db.scalars(
        select(ConversationTurnRecord).where(
            ConversationTurnRecord.conversation_id == conversation_id,
            ConversationTurnRecord.status.in_(("success", "partial")),
        ).order_by(ConversationTurnRecord.started_at.desc()).limit(6)
    )
    for turn in previous:
        response = turn.response or {}
        claims = [claim for claim in response.get("claims", []) if claim.get("evidence")]
        if not claims:
            continue
        issuers = {claim.get("ticker") for claim in claims if claim.get("ticker")}
        if requested.tickers and not set(requested.tickers).issubset(issuers):
            continue
        # Without a unique entity/topic context, do not compare unrelated reads.
        if not requested.tickers:
            previous_plan = plan_news_query(turn.resolved_question)
            if not requested.topics or set(requested.topics) != set(previous_plan.topics):
                continue
        snapshot = db.get(DatasetSnapshotRecord, response.get("dataset_snapshot_id"))
        if snapshot is None or snapshot.slug != "news" or snapshot.status != "published":
            continue
        boundary = snapshot.as_of
        if boundary.tzinfo is None:
            boundary = boundary.replace(tzinfo=UTC)
        if request.context.as_of is not None and boundary > request.context.as_of:
            continue
        return {
            "as_of": boundary.isoformat(), "snapshot_id": snapshot.id,
            "document_ids": sorted({
                str(e["source_document_id"])
                for claim in claims for e in claim.get("evidence", [])
                if e.get("source_document_id")
            }),
        }
    return None


@router.post("", response_model=QueryResponse, response_model_exclude_none=True)
async def query(
    request: QueryRequest,
    vault: Annotated[Vault, Depends(request_vault)],
    db: Session = Depends(get_db),  # noqa: B008
    x_user_id: str | None = Header(default=None),
    x_conversation_key: str | None = Header(default=None),
    reports: ReportService = None,
) -> QueryResponse:
    """Run the ordinary query path and optionally persist its conversation turn."""
    financial_enabled = (
        reports is not None and reports.unified_chat_enabled and request.channel == "web"
    )
    if request.conversation_id is None:
        if request.client_turn_id is not None:
            raise HTTPException(status_code=422, detail="client_turn_id cần có conversation_id.")
        if financial_enabled and classify_financial_intent(request.question) != "ordinary":
            raise HTTPException(
                status_code=422, detail="Hãy mở cuộc trò chuyện để hỏi báo cáo tài chính.",
            )
        return await _execute_query(request, vault, db, x_user_id)
    if x_conversation_key is None:
        raise HTTPException(status_code=400, detail="Thiếu X-Conversation-Key.")
    try:
        capability_hash = owner_hash(x_conversation_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    conversation_id = str(request.conversation_id)
    client_turn_id = str(request.client_turn_id or uuid4())
    raw_context = request.context.model_dump(mode="json")
    request_options = request.options.model_dump(mode="json")
    if request.options.financial_followup is None:
        request_options.pop("financial_followup", None)
    if not request.options.financial_new_question:
        request_options.pop("financial_new_question", None)
    try:
        ensure_owned_conversation(db, capability_hash, conversation_id)
        financial_route = None
        if financial_enabled:
            financial_route = _financial_route(db, request, conversation_id)
        if financial_route:
            resolution = FollowupResolution(
                request.question, {"context": raw_context, "followup": {"task": "financial"}}, None,
            )
        else:
            resolution = resolve_followup(
                db, conversation_id, request.question, raw_context,
                request.dataset_snapshot_id, request_options,
            )
        turn, is_new = begin_turn(
            db,
            capability_hash=capability_hash,
            conversation_id=conversation_id,
            client_turn_id=client_turn_id,
            question=request.question,
            context=raw_context,
            request_options=request_options,
            requested_snapshot_id=request.dataset_snapshot_id,
            resolution=resolution,
        )
    except ConversationNotFound as exc:
        raise HTTPException(status_code=404, detail="conversation not found") from exc
    except TurnInProgress as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ConversationConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if not is_new:
        try:
            duplicate_response = response_for_duplicate(turn)
        except ConversationConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if "financial" not in duplicate_response:
            service.register_result(duplicate_response)
        return QueryResponse.model_validate(duplicate_response)

    if resolution.clarification:
        result: dict[str, object] = {
            "trace_id": f"tr_{uuid4().hex}",
            "status": "insufficient_evidence",
            "answer": resolution.clarification,
            "claims": [],
            "warnings": ["ambiguous_followup_entity"],
            "dataset_snapshot_id": resolution.dataset_snapshot_id or "not_queried",
        }
        response = QueryResponse.model_validate(result)
        service.register_result(response.model_dump(exclude_none=True))
    else:
        resolved_context = resolution.context.get("context", raw_context)
        effective_request = request.model_copy(
            update={
                "question": resolution.resolved_question,
                "context": QueryContext.model_validate(resolved_context),
                "dataset_snapshot_id": resolution.dataset_snapshot_id,
                "options": QueryOptions.model_validate(
                    resolution.context.get("resolved_options", request_options)
                ),
            }
        )
        try:
            if financial_route:
                assert reports is not None
                response = await _execute_financial(
                    reports, financial_route, request.question,
                    conversation_report_owner(capability_hash, conversation_id),
                )
            else:
                baseline = _owned_news_comparison_baseline(
                    db, effective_request, conversation_id, capability_hash,
                )
                if baseline is None:
                    response = await _execute_query(effective_request, vault, db, x_user_id)
                else:
                    response = await _execute_query(
                        effective_request, vault, db, x_user_id,
                        news_comparison_baseline=baseline,
                    )
        except asyncio.CancelledError:
            try:
                finish_turn(
                    db,
                    capability_hash=capability_hash,
                    conversation_id=conversation_id,
                    turn_id=turn.id,
                    status="cancelled",
                    response=None,
                    error="Yêu cầu bị hủy trước khi hoàn tất.",
                )
            except SQLAlchemyError:
                db.rollback()
                logger.warning("Could not persist cancellation of a conversation turn")
            raise
        except Exception as exc:
            error = "Không thể hoàn tất truy vấn trước khi tạo câu trả lời."
            if isinstance(exc, _FinancialQueryError):
                error = exc.detail
            try:
                finish_turn(
                    db,
                    capability_hash=capability_hash,
                    conversation_id=conversation_id,
                    turn_id=turn.id,
                    status="error",
                    response=None,
                    error=error,
                )
            except SQLAlchemyError:
                db.rollback()
                logger.warning("Could not persist failure of a conversation turn")
            raise

    response.conversation_id = request.conversation_id
    response.turn_id = UUID(turn.id)
    response_payload = response.model_dump(mode="json", exclude_none=True)
    if response.financial is None:
        service.register_result(response_payload)
        try:
            associate_conversation(
                db,
                trace_id=response.trace_id,
                conversation_id=conversation_id,
                turn_id=turn.id,
            )
        except SQLAlchemyError:
            db.rollback()
            response.warnings = list(
                dict.fromkeys([*response.warnings, "history_trace_unavailable"])
            )
            response_payload = response.model_dump(mode="json", exclude_none=True)
            service.register_result(response_payload)
    try:
        finish_turn(
            db,
            capability_hash=capability_hash,
            conversation_id=conversation_id,
            turn_id=turn.id,
            status=history_status(response.status),
            response=response_payload,
        )
    except SQLAlchemyError:
        db.rollback()
        response.warnings = list(
            dict.fromkeys([*response.warnings, "history_persistence_unavailable"])
        )
        response_payload = response.model_dump(mode="json", exclude_none=True)
        if response.financial is None:
            service.register_result(response_payload)
        logger.warning("Conversation response could not be saved")
    return response


@router.post("/stream")
async def query_stream(
    request: QueryRequest,
    vault: Annotated[Vault, Depends(request_vault)],
    db: Session = Depends(get_db),  # noqa: B008
    x_user_id: str | None = Header(default=None),
    x_conversation_key: str | None = Header(default=None),
    reports: ReportService = None,
) -> StreamingResponse:
    """Stream real operation events, followed by the unchanged validated result."""

    async def events():
        queue: asyncio.Queue[tuple[str, dict]] = asyncio.Queue(maxsize=128)
        started = time.monotonic()
        sequence = 0
        loop = asyncio.get_running_loop()
        loop_thread = get_ident()
        closed = False

        def enqueue(event: dict) -> None:
            nonlocal sequence
            if closed:
                return
            sequence += 1
            payload = {
                **event,
                "sequence": sequence,
                "elapsed_ms": round((time.monotonic() - started) * 1000),
            }
            # Stage boundaries are bounded. Never block processing on an abandoned UI.
            if not queue.full():
                queue.put_nowait(("progress", payload))

        def publish(event: dict) -> None:
            if get_ident() == loop_thread:
                enqueue(event)
            elif not loop.is_closed():
                loop.call_soon_threadsafe(enqueue, event)

        async def run():
            token = progress_sink.set(publish)
            try:
                response = await query(
                    request, vault, db, x_user_id, x_conversation_key, reports,
                )
                await queue.put(("result", response.model_dump(mode="json", exclude_none=True)))
            except HTTPException as exc:
                await queue.put(("error", {"message": str(exc.detail)}))
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Streaming query failed")
                await queue.put(
                    ("error", {"message": "Không thể hoàn tất phân tích. Hãy thử lại."})
                )
            finally:
                progress_sink.reset(token)

        task = asyncio.create_task(run())
        try:
            while True:
                try:
                    event_type, payload = await asyncio.wait_for(queue.get(), timeout=10)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                if event_type in {"result", "error"}:
                    break
        finally:
            closed = True
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    cache_control = "no-cache, no-transform"
    if (
        reports is not None and reports.unified_chat_enabled and request.conversation_id is not None
    ):
        cache_control = "private, no-store, no-transform"
    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": cache_control,
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/traces/{trace_id}", response_model=QueryResponse, response_model_exclude_none=True)
def get_trace(trace_id: str, db: Session = Depends(get_db)) -> QueryResponse:  # noqa: B008
    result = service.trace(trace_id)
    if result is None and (
        get_settings().news_enabled
        or __import__("os").getenv("QUERY_TRACE_MODE", get_settings().query_trace_mode).lower()
        == "database"
    ):
        try:
            result = load_result(db, trace_id)
        except SQLAlchemyError as exc:
            db.rollback()
            raise HTTPException(status_code=503, detail="trace storage unavailable") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="trace not found")
    return QueryResponse.model_validate(result)


@router.get("/evidence/{trace_id}")
def get_evidence(trace_id: str, db: Session = Depends(get_db)) -> dict[str, object]:  # noqa: B008
    result = service.trace(trace_id)
    if result is None and (
        get_settings().news_enabled
        or __import__("os").getenv("QUERY_TRACE_MODE", get_settings().query_trace_mode).lower()
        == "database"
    ):
        try:
            result = load_result(db, trace_id)
        except SQLAlchemyError as exc:
            db.rollback()
            raise HTTPException(status_code=503, detail="trace storage unavailable") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="trace not found")
    claims = result.get("claims", [])
    return {
        "trace_id": trace_id,
        "dataset_snapshot_id": result.get("dataset_snapshot_id"),
        "claims": claims,
        "warnings": result.get("warnings", []),
    }
