import asyncio
import hmac
import json
import logging
import os
import re
import time
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, get_ident
from typing import Annotated, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.v1.conversation_access import (
    ConditionalPrivateConversationRoute,
    ensure_account_session,
    request_conversation_owner,
)
from app.api.v1.credentials import Vault, request_vault, start_fcdata_session
from app.api.v1.financial_reports import Identity, conversation_report_owner
from app.api.v1.market import provider as market_provider
from app.api.v1.news_query import answer_news_request
from app.api.v1.portfolio import PortfolioAnalysisRequest, _analysis_overview
from app.contexts.news.application.topic_scope import public_symbol_news
from app.contexts.identity.application.credential_vault import ProviderService
from app.contexts.identity.application.portfolio_ai_consent import portfolio_ai_allowed
from app.contexts.market.application.price_request import parse_price_request
from app.contexts.market.application.service import MarketService
from app.contexts.market.infrastructure.live_price_data import (
    MarketPriceRequestError,
    append_price_freshness,
    attach_price_metadata,
    cache_scope,
    read_price_rows,
    request_window,
)
from app.contexts.market.infrastructure.ssi_client import SsiFcDataClient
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
from app.contexts.portfolio.application.analysis import analyze_portfolio
from app.contexts.portfolio.application.chat import (
    PLANNER_ERRORS,
    PrivatePortfolioQuestion,
    plan_portfolio_chat,
    portfolio_reply,
    run_portfolio_analysis,
)
from app.contexts.portfolio.application.chat_scenario import parse_scenario, simulate
from app.contexts.portfolio.application.chat_synthesis import (
    portfolio_model_context,
    synthesize_portfolio_chat,
)
from app.contexts.portfolio.application.holding_news import read_chat_holding_news
from app.contexts.query.application.conversation_history import (
    TURN_CONTEXT_AVAILABLE,
    ConversationConflict,
    ConversationNotFound,
    ConversationOwner,
    FollowupResolution,
    TurnInProgress,
    begin_turn,
    ensure_owned_conversation,
    finish_turn,
    history_status,
    resolve_followup,
    response_for_duplicate,
)
from app.contexts.query.application.news_synthesis import synthesize_news_result
from app.contexts.query.application.progress import progress_sink, report_progress
from app.contexts.query.application.query_plan import QueryPlan, TimeInterval
from app.contexts.query.application.service import QueryService
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    QUERY_SCHEMA,
    GeminiRateLimitError,
    GeminiUnavailable,
    execute_readonly_sql,
    gemini_text_to_sql,
)
from app.contexts.query.infrastructure.owned_query_traces import (
    OWNED_TRACE_HEADERS,
    OWNED_TRACE_PREFIX,
    owned_query_trace,
)
from app.contexts.query.infrastructure.trace_repository import (
    associate_conversation,
    load_result,
    persist_result,
)
from app.core.account_identity import account_user_id
from app.core.config import get_settings
from app.db.models import ConversationTurnRecord, DatasetSnapshotRecord
from app.db.session import get_db
from app.integrations.financial_exact_lookup import exact_date_option
from app.integrations.financial_intent import classify_financial_intent, is_new_ordinary_request
from app.integrations.financial_publication_validator import has_numeric_claim, hold_publication
from app.integrations.financial_query_tasks import FinancialTaskExecutor, has_comparison_targets
from app.integrations.financial_report_selection import (
    ANY_EDITION,
    FOLLOWUP,
    fold,
    report_period_label_dates,
)
from app.core.gemini_pool_budget import _deadline
from app.integrations.financial_reports import FinancialReports, ReportError, report_wait

router = APIRouter(
    prefix="/query", tags=["query"], route_class=ConditionalPrivateConversationRoute,
)
logger = logging.getLogger(__name__)
service = QueryService(MarketService(market_provider))
_chat_sessions: dict[str, str] = {}


@dataclass(slots=True)
class _LiveCacheEntry:
    expires_at: float
    ticker: str
    rows: list[dict[str, object]]


_live_cache: dict[tuple[str, str, str], _LiveCacheEntry] = {}
_live_locks: dict[tuple[str, str, str], asyncio.Lock] = {}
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
    ticker = service.live_ticker_for(question)
    if ticker is None:
        raise LookupError("ticker_required")
    request_window(question, datetime.now(UTC))
    session_id = _chat_sessions.get(user_id)
    token = vault.access_token(session_id, user_id, ProviderService.FCDATA) if session_id else None  # type: ignore[attr-defined]
    if token is None:
        session = await start_fcdata_session(vault, user_id)  # type: ignore[arg-type]
        session_id = session.session_id
        _chat_sessions[user_id] = session_id
        token = vault.access_token(session_id, user_id, ProviderService.FCDATA)  # type: ignore[attr-defined]
    if not token:
        raise LookupError("fcdata_session_unavailable")
    rows = await asyncio.wait_for(
        read_price_rows(SsiFcDataClient(token), ticker, question),
        timeout=28,
    )
    return ticker, rows


async def _live_rows(
    question: str,
    user_id: str,
    vault: object,
    *,
    force_refresh: bool = False,
) -> tuple[str, list[dict[str, object]]]:
    ticker = service.live_ticker_for(question)
    if ticker is None:
        raise LookupError("ticker_required")
    cache_key = (user_id, ticker, cache_scope(question))
    lock = _live_locks.setdefault(cache_key, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        cached = _live_cache.get(cache_key)
        refresh = force_refresh or parse_price_request(question).force_refresh
        if cached is not None and not refresh and cached.expires_at > now:
            return cached.ticker, [
                {**row, "_market_cache_hit": True} if "_market_received_at" in row else row
                for row in cached.rows
            ]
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
            expires_at=time.monotonic() + _LIVE_CACHE_SECONDS,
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

    def ticker_question(ticker: str) -> str:
        pattern = r"\b(?:" + "|".join(re.escape(item) for item in tickers) + r")\b"
        return re.sub(pattern, ticker, request.question, flags=re.I)

    first_ticker = tickers[0]
    first_rows = await _live_rows(
        ticker_question(first_ticker),
        user_id,
        vault,
        force_refresh=request.options.force_refresh,
    )
    other_results = await asyncio.gather(
        *(
            _live_rows(
                ticker_question(ticker),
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
    partial = False
    for ticker, (_, rows) in zip(tickers, live_results, strict=True):
        ticker_request = request.model_copy(update={"question": ticker_question(ticker)})
        ticker_result = service.answer_from_live_rows(ticker_request, rows, ticker)
        attach_price_metadata(ticker_result, rows)
        if ticker_result.get("status") not in {"success", "partial"}:
            partial = True
            continue
        partial = partial or ticker_result.get("status") == "partial"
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
    if partial:
        base_result["status"] = "partial"
        base_result["answer"] += (
            "\n\nMột phần nguồn hoặc thời điểm được hỏi chưa được xác minh; "
            "các số hiện có giữ đúng phiên và loại nguồn bên dưới."
        )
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
    ticker: str | None = Query(default=None, pattern=r"^[A-Za-z0-9]{1,16}$"),
    include_tickers: bool = Query(default=False),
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
    available_tickers: set[str] = set()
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
        if include_tickers or ticker is not None:
            from app.contexts.news.infrastructure.retrieval import article_matches_ticker

        if include_tickers:
            for article, annotated, _, _ in db.execute(statement.execution_options(yield_per=100)):
                symbols = annotated.annotation_payload.get("tickers", [])
                for symbol in symbols if isinstance(symbols, list) else []:
                    if (
                        isinstance(symbol, str) and re.fullmatch(r"[A-Z0-9]{1,16}", symbol)
                        and symbol not in available_tickers
                        and article_matches_ticker(article.title, article.text, symbol)
                    ):
                        available_tickers.add(symbol)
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
        if ticker is None:
            filtered_articles = (
                db.scalar(select(func.count()).select_from(statement.subquery())) or 0
            )
            rows = db.execute(statement.limit(limit)).all()
        else:
            rows, filtered_articles = [], 0
            for row in db.execute(statement.execution_options(yield_per=100)):
                if (
                    ticker.upper() in row[1].annotation_payload.get("tickers", [])
                    and article_matches_ticker(row[0].title, row[0].text, ticker)
                ):
                    filtered_articles += 1
                    if len(rows) < limit:
                        rows.append(row)
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail="news storage unavailable") from exc
    def library_time(value: datetime | None) -> datetime | None:
        # SQLite fixtures store the UTC values without an offset.
        return (
            value.replace(tzinfo=UTC) if value is not None and value.utcoffset() is None else value
        )

    return {
        "total_articles": total_articles,
        "total_versions": total_versions,
        "filtered_articles": filtered_articles,
        "latest_published_at": library_time(rows[0][0].published_at) if rows else None,
        **({"available_tickers": sorted(available_tickers)} if include_tickers else {}),
        "storage": "database",
        "content_policy": "excerpts_and_links",
        "items": [
            {
                "id": article.id,
                "title": article.title,
                "source": source,
                "url": article.canonical_url,
                "published_at": library_time(article.published_at),
                "updated_at": library_time(article.updated_at),
                "available_at": library_time(article.available_at),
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
    document_id: str | None = Field(default=None, min_length=1, max_length=128)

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


class PlanFollowup(BaseModel):
    turn_id: UUID
    option_index: int = Field(ge=0, le=2, strict=True)


class QueryOptions(BaseModel):
    include_trace: bool = True
    top_k: int = Field(default=8, ge=1, le=50)
    force_refresh: bool = False
    news_mode: Literal["live", "snapshot"] | None = None
    financial_followup: FinancialFollowup | None = None
    financial_new_question: bool = False
    plan_followup: PlanFollowup | None = None
    portfolio_account: str | None = Field(default=None, min_length=1, max_length=64)


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    context: QueryContext = Field(default_factory=QueryContext)
    dataset_snapshot_id: str | None = None
    options: QueryOptions = Field(default_factory=QueryOptions)
    channel: str = Field(default="web", pattern="^(web|telegram)$")
    conversation_id: UUID | None = None
    client_turn_id: UUID | None = None


class QuerySynthesis(BaseModel):
    answer: str
    source_refs: list[str]
    market_session_comparison: bool | None = None
    market_conclusion: str | None = None


class FinancialCalculationSummary(BaseModel):
    answer: str
    mode: Literal["ai", "fallback"]
    elapsed_ms: int
    task_ids: list[str]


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
    owner_scoped: bool | None = None
    query_plan: dict | None = None
    sections: list[dict] | None = None
    clarification: dict | None = None
    synthesis: QuerySynthesis | None = None
    financial_summary: FinancialCalculationSummary | None = None
    portfolio: dict | None = None


async def _query_market(
    request: QueryRequest,
    vault: Annotated[Vault, Depends(request_vault)],  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    x_user_id: str | None = Header(default=None),
    *,
    finalize: bool = True,
    private_trace: bool = False,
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
            result = (
                service.answer(request, store_trace=False)
                if private_trace else service.answer(request)
            )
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
            result = (
                service.answer(request, store_trace=False)
                if private_trace else service.answer(request)
            )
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
                attach_price_metadata(result, rows)
        except MarketPriceRequestError as exc:
            result = service.live_unavailable(
                request.question, service.live_ticker_for(request.question)
            )
            result["answer"] = str(exc)
            result["warnings"] = [exc.code]
        except LookupError as exc:
            if str(exc) == "ticker_required":
                result = service.live_unavailable(request.question, None)
                result["answer"] = (
                    "Bạn muốn xem giá của công ty hoặc mã cổ phiếu nào? "
                    "Bạn có thể nhập như HPG, FPT hoặc SHS."
                )
                result["warnings"] = ["ticker_required_for_live_market_query"]
            else:
                result = service.live_unavailable(request.question, None)
        except Exception:
            # Live mode must never silently substitute fixture data.
            logger.exception(
                "SSI live query failed for ticker=%s", service.live_ticker_for(request.question)
            )
            result = service.live_unavailable(
                request.question, service.live_ticker_for(request.question)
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
        result = (
            service.answer(request, store_trace=False)
            if private_trace else service.answer(request)
        )
    # Live/fixture answers are already deterministic and evidence-backed. Do
    # not ask Gemini to rewrite them: that can introduce a second, unsupported
    # answer when the provider returned no matching ticker/data.
    report_progress(
        "market",
        "completed" if result.get("status") == "success" else "warning",
        "Đã nhận dữ liệu thị trường" if result.get("claims") else "Dữ liệu thị trường chưa đủ",
        counts={"claims": len(result.get("claims", []))},
    )
    if finalize and not private_trace and (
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
    news_mode: str | None = None,
) -> dict:
    """Apply the same evidence-bound final composer to web and bot requests."""
    market_claims = result.get("claims", [])
    if market_claims and all(
        isinstance(claim.get("market_data"), dict)
        and claim.get("metric") in {"close", "open", "high", "low"}
        for claim in market_claims
    ):
        # Simple price/date answers are already complete. An extra editor can
        # change the session or confuse fetch time with trade time, and adds
        # two provider calls to a lookup that needs no generated prose.
        return append_price_freshness(result)
    artifact_root = Path(get_settings().news_artifact_dir)
    if not artifact_root.is_absolute():
        artifact_root = Path(__file__).resolve().parents[4] / artifact_root
    final = await synthesize_news_result(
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
            **({"news_mode": news_mode} if news_mode is not None else {}),
            "resolved_news_window": result.get("_news_query_context"),
            "news_research": result.get("_news_research"),
        },
    )
    return append_price_freshness(final)


async def _execute_query(
    request: QueryRequest,
    vault: Annotated[Vault, Depends(request_vault)],
    db: Session = Depends(get_db),  # noqa: B008
    x_user_id: str | None = Header(default=None),
    *,
    news_comparison_baseline: dict | None = None,
    private_trace: bool = False,
) -> QueryResponse:
    report_progress("routing", "running", "Đang xác định nhu cầu và chọn agent")
    market_intent = requires_market(request.question)
    use_news = get_settings().news_enabled and (
        requires_news(request.question)
        or (request.options.news_mode is not None and not market_intent)
    )
    if not use_news and not market_intent and not _is_greeting(request.question):
        ticker = request.question.strip().strip("?.!").upper()
        if not (re.fullmatch(r"[A-Z][A-Z0-9]{1,5}", ticker)
                and service.live_ticker_for(ticker) == ticker):
            report_progress("routing", "warning", "Chưa xác định được thông tin cần tra")
            return QueryResponse(
                trace_id=f"tr_{uuid4().hex}",
                status="partial",
                answer=(
                    "Bạn muốn tra chỉ tiêu trong báo cáo, tin tức hay dữ liệu giao dịch?"
                ),
                claims=[], warnings=["query_intent_unresolved"], dataset_snapshot_id="not_queried",
            )
    # news_mode controls where News reads its sources. A persisted source
    # preference must not turn a new price-only question into a News request.
    # Keep the setting intact for later news questions and historical guards.
    agents = ["news"] if use_news else ["market"]
    if use_news and market_intent:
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
        market_options = {"private_trace": True} if private_trace else {}
        response = await _query_market(
            request, vault, db, x_user_id, finalize=False, **market_options
        )
        result = await _compose_final_answer(
            request,
            response.model_dump(exclude_none=True),
            x_user_id,
            market_answer=response.answer,
        )
        if not private_trace and get_settings().query_trace_mode == "database":
            persist_result(
                db,
                result=result,
                question=request.question,
                user_id=x_user_id,
                as_of=request.context.as_of,
            )
            result = load_result(db, str(result["trace_id"])) or result
            report_progress("trace", "completed", "Đã lưu phiên bằng chứng")
        if not private_trace:
            service.register_result(result)
        report_progress(
            "synthesis",
            "completed",
            "Đã hoàn tất câu trả lời",
            "Kết quả giữ nguồn và giới hạn dữ liệu thực tế.",
        )
        return QueryResponse.model_validate(result)
    try:
        news_mode = resolve_news_mode(
            request.question,
            request.options.news_mode,
            get_settings().news_mode,
            historical=bool(request.dataset_snapshot_id or request.context.as_of is not None),
        )
        result = await answer_news_request(request, db, x_user_id or "demo-user")
        if news_comparison_baseline is not None:
            research = result.get("_news_research")
            if isinstance(research, dict):
                research["comparison_baseline"] = news_comparison_baseline
                boundary = datetime.fromisoformat(news_comparison_baseline["as_of"])
                research.update(_news_evidence_changes(result.get("claims", []), boundary))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    market_answer = None
    if requires_market(request.question):
        market_request = request.model_copy(update={"dataset_snapshot_id": None})
        if news_mode == "snapshot":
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
                market_request, vault, db, x_user_id, finalize=False,
                **({"private_trace": True} if private_trace else {}),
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
    result = await _compose_final_answer(
        request, result, x_user_id, market_answer=market_answer, news_mode=news_mode,
    )
    if private_trace:
        return QueryResponse.model_validate(result)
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
    document_id: str | None = None


_NEW_REPORT_QUESTION = re.compile(
    r"\b(?:bao nhieu|the nao|la gi|giai thich|cho (?:toi|minh) biet|"
    r"tinh (?:giup|chenh lech|ty le)|so sanh|"
    r"chenh lech|tom tat|co cong bo|co neu)\b"
)


def _financial_route(
    db: Session,
    request: QueryRequest,
    conversation_id: str,
    *,
    ai_dialogue: bool = False,
) -> _FinancialRoute | None:
    intent = classify_financial_intent(request.question)
    choice = request.options.financial_followup
    selected_report = request.context.document_id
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
            previous.get("status"),
            previous.get("turn_id"),
            previous.get("revision"),
        ) != ("clarify", choice.turn_id, choice.revision):
            return _FinancialRoute("stale")
        return _FinancialRoute(
            "clarify",
            choice.turn_id,
            choice.revision,
            choice.option_id,
            document_bound=bool(previous.get("document_id")),
        )
    if selected_report and (
        not isinstance(previous, dict) or previous.get("document_id") != selected_report
    ):
        return _FinancialRoute("ask", document_id=selected_report)
    text = " ".join(fold(request.question).split())
    if isinstance(previous, dict):
        previous_id, revision = previous.get("turn_id"), previous.get("revision")
        clarification = previous.get("clarification_kind")
        selection_reply = intent == "ordinary" and (
            clarification == "ai_report_dialogue"
            or (ai_dialogue and clarification == "report_selection")
        )
        selection_reply = selection_reply or (
            clarification == "report_selection"
            and (exact_date_option(text) or ANY_EDITION.fullmatch(text.strip(" .?!")))
        )
        if (
            previous.get("status") == "clarify"
            and (not request.options.financial_new_question or selection_reply)
            and (intent == "ordinary" or not _NEW_REPORT_QUESTION.search(text))
        ):
            return _FinancialRoute(
                "clarify",
                previous_id,
                revision,
                document_bound=bool(previous.get("document_id")),
            )
        if (
            previous.get("document_id")
            and previous.get("status")
            in {
                "draft",
                "partial",
                "insufficient_evidence",
                "review_required",
            }
            and FOLLOWUP.fullmatch(text)
        ):
            return _FinancialRoute("followup", previous_id, document_id=selected_report)
    return _FinancialRoute("ask", document_id=selected_report) if (
        selected_report or intent == "financial"
    ) else None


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
                turn_id=route.previous_id,
                revision=route.revision,
                option_id=route.option_id,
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
    limit = time.monotonic() + wait_seconds
    budget_token = _deadline.set(limit)
    wait_token = report_wait.set((limit, stopped))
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
                    reports.clarify,
                    owner,
                    route.previous_id,
                    route.revision,
                    route.option_id,
                    None if route.option_id else question,
                )
            else:
                ask = reports.ask_with_ai if reports.ai_dialogue_enabled else reports.ask
                financial = await asyncio.to_thread(
                    ask,
                    owner,
                    route.document_id,
                    question,
                    route.previous_id,
                )
    except TimeoutError:
        financial = _financial_unavailable(route, 504, _REPORT_ERRORS[504])
    except ReportError as exc:
        message = _REPORT_ERRORS.get(exc.status, _REPORT_ERRORS[503])
        if exc.code == "FINANCIAL_REPORT_WORKER_WARMING":
            message = "Bộ xử lý báo cáo tài chính đang khởi động. Bạn có thể thử lại khi sẵn sàng."
        if exc.code == "FINANCIAL_REPORT_AI_RATE_LIMITED":
            message = "Dịch vụ AI đang bị giới hạn lượt xử lý. Bạn có thể thử lại sau."
        if exc.code == "FINANCIAL_REPORT_AI_INTERPRETATION_TIMEOUT":
            message = "Bước phân tích câu hỏi báo cáo đã hết thời gian. Bạn có thể thử lại."
        if exc.code == "FINANCIAL_REPORT_AI_UNAVAILABLE":
            message = "Dịch vụ AI tạm gián đoạn ở bước hiểu câu hỏi. Lượt này chưa truy vấn PDF."
        if exc.code == "FINANCIAL_REPORT_AI_PLAN_INVALID":
            message = "Chưa xác định được yêu cầu báo cáo. Lượt này chưa truy vấn PDF."
        if exc.status not in {429, 503, 504}:
            raise _FinancialQueryError(exc.status, message) from None
        financial = _financial_unavailable(route, exc.status, message)
    finally:
        stopped.set()
        report_wait.reset(wait_token)
        _deadline.reset(budget_token)
    financial_status = financial["status"]
    if financial_status == "temporarily_unavailable":
        report_progress("financial", "warning", "Chưa thể hoàn tất yêu cầu báo cáo tài chính")
        status = "partial"
    elif financial_status == "partial":
        processing = financial.get("ai_processing")
        label = (
            "Đã giữ nguồn PDF. Bước diễn đạt chưa hoàn tất"
            if processing and processing.get("answer") is None
            else "Đã trả lời phần có nguồn; còn chỉ tiêu chưa xác minh"
        )
        report_progress(
            "financial",
            "warning",
            label,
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


def _news_evidence_changes(claims: list, boundary: datetime) -> dict:
    acquired, annotated = set(), set()
    for claim in claims:
        for evidence in claim.get("evidence", []):
            identity = evidence.get("source_document_id")
            if not identity or not evidence.get("available_at"):
                continue
            available = datetime.fromisoformat(str(evidence["available_at"]).replace("Z", "+00:00"))
            if available > boundary:
                acquired.add(str(identity))
            elif evidence.get("annotation_known_at"):
                known = datetime.fromisoformat(
                    str(evidence["annotation_known_at"]).replace("Z", "+00:00")
                )
                if known > boundary:
                    annotated.add(str(identity))
    return {"new_document_ids": sorted(acquired), "updated_annotation_ids": sorted(annotated)}


def _owned_news_comparison_baseline(
    db: Session,
    request: QueryRequest,
    conversation_id: str,
    owner: ConversationOwner,
) -> dict | None:
    """Only prior news evidence from this already-owned conversation is a baseline."""
    if not news_research_intent(request.question).compare_previous:
        return None
    ensure_owned_conversation(db, owner, conversation_id)
    requested = plan_news_query(request.question, context_ticker=request.context.ticker)
    previous = db.scalars(
        select(ConversationTurnRecord)
        .where(
            ConversationTurnRecord.conversation_id == conversation_id,
            ConversationTurnRecord.status.in_(("success", "partial")),
        )
        .order_by(ConversationTurnRecord.started_at.desc())
        .limit(6)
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
            "as_of": boundary.isoformat(),
            "snapshot_id": snapshot.id,
            "document_ids": sorted(
                {
                    str(e["source_document_id"])
                    for claim in claims
                    for e in claim.get("evidence", [])
                    if e.get("source_document_id")
                }
            ),
        }
    return None


def _financial_clarification_source(
    saved: dict, followup: FinancialFollowup,
) -> tuple[dict | None, dict | None]:
    sections = saved.get("sections") or []
    sources = [(None, saved.get("financial"))]
    for section in sections:
        sources.extend(
            (section, source) for source in (
                section.get("financial"), *(section.get("source_turns") or []),
            )
        )
    return next((
        (section, source) for section, source in sources
        if isinstance(source, dict)
        and source.get("status") == "clarify"
        and source.get("turn_id") == followup.turn_id
        and source.get("revision") == followup.revision
    ), (None, None))


def _financial_option_label(source: dict, followup: FinancialFollowup, text: str) -> str | None:
    options = source.get("options") or []
    if followup.option_id is not None:
        # Read the displayed value from the saved capability. Request prose is
        # never authoritative when an explicit option ID was sent.
        return next((
            option["label"] for option in options if option.get("id") == followup.option_id
        ), None)
    reply = " ".join(fold(text).strip(" .?!").split())
    return next((
        option["label"] for option in options
        if " ".join(fold(option["label"]).strip(" .?!").split()) == reply
    ), None)


def _financial_clarification_field(source: dict) -> str | None:
    field = source.get("clarification_field")
    if field in {"metric", "primary_period"}:
        return field
    # Older saved worker results do not record a semantic field.
    prompt = fold(source.get("answer", ""))
    if prompt.startswith("ban muon xem chi tieu nao?"):
        return "metric"
    if prompt.startswith("ban muon xem ky hoac ngay nao?"):
        return "primary_period"
    if prompt.startswith("minh dang hoi lai mot phan da duoc ban chon."):
        return "already_chosen"
    return None


def _same_period_option(first: str, second: str) -> bool:
    if dates := report_period_label_dates(first):
        return dates == report_period_label_dates(second)
    if day := exact_date_option(first):
        return day == exact_date_option(second)
    return fold(first).strip(" .?!") == fold(second).strip(" .?!")


def _guard_worker_clarification(
    response: QueryResponse, saved: dict, section: dict | None,
    source: dict, followup: FinancialFollowup, question: str,
) -> None:
    result = response.financial
    if result is None:
        return
    if (
        section and saved.get("query_plan")
        and any(task.get("task_id") == section.get("task_id") and task.get("operation") == "compare"
                for task in saved["query_plan"].get("tasks", []))
        and result.get("status") in {"draft", "partial"} and has_numeric_claim(result)
    ):
        result = deepcopy(result)
        hold_publication(result, "financial_comparison_continuation_unverified")
    elif (
        result.get("status") == "clarify"
        and _financial_clarification_field(result) == "primary_period"
        and _financial_clarification_field(source) == "primary_period"
        and (label := _financial_option_label(source, followup, question))
        and (options := result.get("options"))
        and all(_same_period_option(label, option["label"]) for option in options)
    ):
        result = {
            **result,
            "status": "review_required",
            "answer": (
                f"Đã ghi nhận kỳ {label}. Mình chưa xác định được cách đối chiếu số liệu "
                "cho yêu cầu này."
            ),
            "options": [],
        }
    else:
        return
    response.financial = result
    response.answer = result["answer"]
    response.status = "partial"


def _confirmed_financial_slots(
    db: Session, conversation_id: str, followup: FinancialFollowup,
) -> dict[str, str]:
    """Recover archived options only from the same owned worker exchange."""
    turns = db.scalars(
        select(ConversationTurnRecord)
        .where(
            ConversationTurnRecord.conversation_id == conversation_id,
            ConversationTurnRecord.status.in_(("success", "partial")),
        )
        .order_by(ConversationTurnRecord.started_at.desc(), ConversationTurnRecord.id.desc())
        .limit(12)
    ).all()
    replies = {}
    confirmed = {}
    for previous in turns:
        options = (previous.request_context or {}).get("resolved_options", {})
        if raw := options.get("financial_followup"):
            try:
                choice = FinancialFollowup.model_validate(raw)
            except ValidationError:
                continue
            if choice.turn_id == followup.turn_id and choice.revision < followup.revision:
                replies[choice.revision] = (choice, previous.question)
        for choice, answer in replies.values():
            _, source = _financial_clarification_source(previous.response or {}, choice)
            field = _financial_clarification_field(source) if source else None
            if field in {"metric", "primary_period"} and field not in confirmed:
                if label := _financial_option_label(source, choice, answer):
                    confirmed[field] = label
    return confirmed


def _matches_confirmed_period(label: str, interval: TimeInterval) -> bool:
    if dates := report_period_label_dates(label):
        return dates == (interval.start, interval.end)
    if day := exact_date_option(label):
        picked = datetime.strptime(day, "%d/%m/%Y").date()
        return picked in {interval.date, interval.end}
    return False


async def _resume_verified_financial_comparison(
    request: QueryRequest, db: Session, reports: FinancialReports, owner: str,
    saved: dict, section: dict | None, source: dict, followup: FinancialFollowup,
    *, now: datetime,
) -> QueryResponse | None:
    if not section or not saved.get("query_plan"):
        return None
    field = _financial_clarification_field(source)
    if field is None:
        return None
    try:
        plan = QueryPlan.model_validate(saved["query_plan"])
    except ValidationError:
        return None
    task = next((task for task in plan.tasks if task.task_id == section.get("task_id")), None)
    if (
        task is None or task.service != "financial" or task.operation != "compare"
        or task.depends_on or task.missing_fields or len(task.metrics) != 1
        or len(task.time_scope.intervals) != 2 or not task.constraints.document_id
        or task.constraints.document_id != source.get("document_id")
        or request.context.document_id not in {None, task.constraints.document_id}
    ):
        return None
    label = _financial_option_label(source, followup, request.question)
    if field in {"primary_period", "already_chosen"}:
        confirmed = _confirmed_financial_slots(db, str(request.conversation_id), followup)
        options = source.get("options") or []
        if not label and not followup.option_id and ANY_EDITION.fullmatch(
            fold(request.question).strip(" .?!"),
        ):
            label = (options[0]["label"] if len(options) == 1 else
                     confirmed.get("primary_period") if field == "already_chosen" else None)
        primary, *_ = task.time_scope.intervals
        if not label or not _matches_confirmed_period(label, primary):
            return None
        metric = confirmed.get("metric")
    elif label:
        metric = label
    else:
        return None
    if metric:
        task = task.model_copy(update={"metrics": [metric], "financial_search_query": None})
    if not has_comparison_targets(task):
        return None
    as_of = min(now, request.context.as_of or now).astimezone(ZoneInfo("Asia/Ho_Chi_Minh"))
    executor = FinancialTaskExecutor(
        reports, owner, time.monotonic() + reports.settings.financial_reports_answer_wait_seconds,
        as_of=as_of.date(),
        original_question=plan.original_question,
    )
    result = await executor(task, {})
    sections = [result if item["task_id"] == task.task_id else item for item in saved["sections"]]
    updated = plan.model_copy(update={
        "request_relation": "clarification_reply",
        "tasks": [task if item.task_id == task.task_id else item for item in plan.tasks],
    })
    return QueryResponse(
        trace_id=f"aq_{uuid4().hex}", owner_scoped=True,
        status="success" if all(item["status"] == "complete" for item in sections) else "partial",
        answer="\n\n".join(item.get("answer", "") for item in sections),
        claims=[claim for item in sections for claim in item.get("claims", [])],
        warnings=list(dict.fromkeys(
            warning for item in sections for warning in item.get("warnings", [])
        )),
        dataset_snapshot_id=saved.get("dataset_snapshot_id") or "owned-multi-source",
        query_plan=updated.model_dump(mode="json"), sections=sections,
    )


async def _execute_owned_plan(
    request, vault, db, user_id, reports, owner, turn_id, http_request, *, isolated=False,
):
    from app.contexts.query.infrastructure.ai_query_runtime import execute_owned_ai_query
    from app.contexts.query.infrastructure.market_task_service import (
        MarketRefreshCoordinator,
        MarketTaskService,
    )

    settings = get_settings()
    identity = user_id or "demo-user"
    followup = request.options.financial_followup
    if followup is not None:
        if reports is None or not reports.unified_chat_enabled:
            raise HTTPException(status_code=503, detail="Bộ xử lý báo cáo chưa sẵn sàng.")
        # A worker continuation is an explicit capability, never a second NLP
        # classification. Check the latest owned conversation response too.
        latest = db.scalar(
            select(ConversationTurnRecord)
            .where(
                ConversationTurnRecord.conversation_id == str(request.conversation_id),
                ConversationTurnRecord.id != turn_id,
                ConversationTurnRecord.status.in_(("success", "partial")),
            )
            .order_by(ConversationTurnRecord.started_at.desc(), ConversationTurnRecord.id.desc())
            .limit(1)
        )
        saved = latest.response if latest and isinstance(latest.response, dict) else {}
        section, source = _financial_clarification_source(saved, followup)
        if source is None:
            raise HTTPException(status_code=409, detail="Lượt làm rõ báo cáo đã thay đổi.")
        if followup.option_id and not _financial_option_label(source, followup, request.question):
            raise _FinancialQueryError(422, _REPORT_ERRORS[422])
        state = http_request.app.state if http_request is not None else None
        clock = getattr(state, "ai_calendar_clock", None) if state else None
        if verified := await _resume_verified_financial_comparison(
            request, db, reports, owner, saved, section, source, followup,
            now=clock() if callable(clock) else datetime.now(UTC),
        ):
            return verified
        response = await _execute_financial(
            reports,
            _FinancialRoute(
                "clarify",
                followup.turn_id,
                followup.revision,
                followup.option_id,
                document_bound=True,
            ),
            request.question,
            owner,
        )
        _guard_worker_clarification(response, saved, section, source, followup, request.question)
        response.trace_id, response.owner_scoped = f"aq_{uuid4().hex}", True
        response.query_plan = saved.get("query_plan")
        if saved.get("sections") and response.financial is not None:
            sections = deepcopy(saved["sections"])
            for section in sections:
                source = section.get("financial") or {}
                if source.get("turn_id") == followup.turn_id:
                    section.update(
                        financial=response.financial,
                        answer=response.financial["answer"],
                        status="complete" if response.status == "success" else "partial",
                    )
            # Completed independent sections retain their original source date
            # and trace. Resolving a worker choice never re-runs Market/News.
            response.sections = sections
            response.financial = None
            response.answer = "\n\n".join(section.get("answer", "") for section in sections)
            response.status = (
                "success"
                if all(section["status"] == "complete" for section in sections)
                else "partial"
            )
            response.claims = [claim for section in sections for claim in section.get("claims", [])]
            response.dataset_snapshot_id = saved.get("dataset_snapshot_id", "owned-multi-source")
        return response

    async def client_provider():
        session_id = _chat_sessions.get(identity)
        token = (
            vault.access_token(session_id, identity, ProviderService.FCDATA) if session_id else None
        )
        if token is None:
            session = await start_fcdata_session(vault, identity)
            _chat_sessions[identity] = session.session_id
            token = vault.access_token(session.session_id, identity, ProviderService.FCDATA)
        if not token:
            raise LookupError("fcdata_session_unavailable")
        from app.workers.market import _new_market_client, _protocol

        return _new_market_client(_protocol(settings), settings, token)

    # Testing hooks supply a server-owned frozen scope/clock, never an expected
    # answer or a plan. The normal application always uses its actual clock.
    state = http_request.app.state if http_request is not None else None
    coordinator = getattr(state, "ai_market_refresh_coordinator", None) if state else None
    if coordinator is None:
        coordinator = MarketRefreshCoordinator()
        if state:
            state.ai_market_refresh_coordinator = coordinator
    factory = getattr(state, "ai_market_service_factory", None) if state else None
    if factory:
        market = factory(client_provider)
    elif settings.market_data_mode == "fixture" and db.get_bind().dialect.name == "sqlite":
        from app.contexts.query.infrastructure.fixture_market_tasks import FixtureMarketTaskService

        market = FixtureMarketTaskService()
    else:
        market = MarketTaskService(
            settings=settings,
            sync_engine=db.get_bind(),
            gateway=gemini_text_to_sql,
            client_provider=client_provider,
            refresh_coordinator=coordinator,
        )
    clock = getattr(state, "ai_calendar_clock", None) if state else None
    try:
        result = await execute_owned_ai_query(
            request,
            db=db,
            reports=reports,
            owner=owner,
            user_id=identity,
            current_turn_id=turn_id,
            settings=settings,
            gateway=gemini_text_to_sql,
            market_service=market,
            now=clock() if callable(clock) else None,
            news_replay=getattr(state, "ai_news_replay", None) if state else None,
            isolated=isolated,
        )
        return QueryResponse.model_validate(result)
    finally:
        await market.close()


async def _execute_portfolio_chat(request, vault, db, reports, owner, turn_id, http_request):
    """Read SSI once, then pass only a generated public lookup to the existing plan."""
    user_id = owner.user_id
    account = request.options.portfolio_account
    private = {"status": "clarify", "answer": ""}
    context = None

    async def read_selected_portfolio():
        session_id = vault.latest_authenticated_session_id(user_id, ProviderService.TRADING)
        private["source"] = "live" if session_id else "saved"
        async with asyncio.timeout(12):
            source = await _analysis_overview(
                PortfolioAnalysisRequest(
                    source="live" if session_id else "saved",
                    session_id=session_id,
                    account_no=account,
                ),
                Response(), vault, user_id,
            )
        private["as_of"] = source["snapshot"].get("as_of")
        return source

    def mark_unavailable():
        private.update(
            status="unavailable",
            answer=("Chưa đọc được tiểu khoản đã chọn. Bạn kiểm tra tại Kết nối SSI."
                    if private.get("source") == "live"
                    else "Phiên SSI đã hết hạn và tiểu khoản này chưa có bản lưu."),
        )

    def private_response():
        return QueryResponse(
            trace_id=f"aq_{uuid4().hex}",
            status="success" if private["status"] == "complete" else "partial",
            answer="\n\n".join(filter(None, (private.get("insight"), private["answer"]))),
            claims=[], warnings=[], dataset_snapshot_id="not_queried", owner_scoped=True,
            portfolio=private,
        )

    # A bounded hypothetical never sends private numbers to planning or synthesis.
    try:
        scenario = parse_scenario(request.question)
    except ValueError as exc:
        private["answer"] = str(exc)
        return private_response()
    if scenario is not None:
        report_progress("portfolio_plan", "completed", "Đã xác định kịch bản giá", agents=["portfolio"])
        private["plan"] = {"intents": ["price_scenario"], "ticker": scenario.ticker,
                           "scope": "ticker", "news_days": 0, "status": "ready"}
        report_progress("portfolio", "running", "Đang mô phỏng trên danh mục đã chọn")
        try:
            source = await read_selected_portfolio()
            private["status"], private["answer"] = simulate(source, scenario)
        except (HTTPException, TimeoutError):
            mark_unavailable()
        report_progress("portfolio", "completed" if private["status"] == "complete" else "warning",
                        "Đã xử lý kịch bản giá")
        return private_response()

    async def add_insight(public_answer=""):
        if not context or not portfolio_ai_allowed(db, user_id):
            return
        # Standalone allocation is already answered by the computed facts.
        if set(spec.intents) == {"allocation"} and not (spec.news_days or spec.public_queries):
            return
        report_progress("portfolio_synthesis", "running", "AI đang đối chiếu với danh mục")
        try:
            insight = await synthesize_portfolio_chat(
                request.question, user_id, context,
                news=private.get("news", {}), public_answer=public_answer,
            )
        except PLANNER_ERRORS:
            insight = None
        if insight:
            private["insight"] = insight
        report_progress(
            "portfolio_synthesis", "completed" if insight else "warning",
            "Đã tổng hợp theo danh mục" if insight else "Hiển thị kết quả đã đối chiếu",
        )
    report_progress("portfolio_plan", "running", "AI đang lập kế hoạch", agents=["portfolio"])
    try:
        spec = await plan_portfolio_chat(request.question, user_id)
    except PrivatePortfolioQuestion:
        private["answer"] = (
            "Bạn hãy hỏi lại chỉ nêu nội dung muốn xem và bỏ thông tin tài khoản, "
            "số tiền hoặc số lượng cá nhân."
        )
        spec = None
    except PLANNER_ERRORS:
        private.update(
            status="unavailable",
            answer="AI chưa lập được kế hoạch. Bạn có thể thử lại hoặc mở trang Danh mục.",
        )
        spec = None
    if spec is not None:
        private["plan"] = spec.model_dump(mode="json", exclude_none=True)
        private["model"] = get_settings().gemini_model
    report_progress(
        "portfolio_plan", "completed" if spec is not None else "warning",
        "Đã lập kế hoạch" if spec is not None else "Chưa lập được kế hoạch",
        agents=["portfolio"],
    )
    if spec is not None and spec.status != "ready":
        if spec.status == "clarify":
            private["answer"] = "Bạn muốn xem phần nào của danh mục hoặc cần tra mã nào?"
        else:
            private["status"], private["answer"] = portfolio_reply({}, spec, None)
    if spec is not None and spec.status == "ready":
        ticker = spec.ticker
        if spec.uses_portfolio:
            report_progress("portfolio", "running", "Đang đọc danh mục SSI")
            try:
                source = await read_selected_portfolio()
                analysis = analyze_portfolio(source)
                snapshot = source["snapshot"]
                if spec.top_holding:
                    ticker = (analysis.get("top_holding") or {}).get("ticker")
                    if not (
                        isinstance(ticker, str) and re.fullmatch(r"[A-Z][A-Z0-9]{2,3}", ticker)
                    ):
                        ticker = None
                private["status"], private["answer"] = run_portfolio_analysis(
                    analysis, spec, ticker,
                )
                context = portfolio_model_context(analysis, spec, ticker)
                if spec.all_holdings_news:
                    report_progress(
                        "portfolio_news", "running", "Đang đọc và chọn sự kiện doanh nghiệp",
                        agents=["news"],
                    )
                    try:
                        private["news"] = await read_chat_holding_news(
                            db, snapshot, days=spec.news_days, user_id=user_id,
                        )
                    except (*PLANNER_ERRORS, SQLAlchemyError) as exc:
                        if isinstance(exc, SQLAlchemyError):
                            db.rollback()
                        private["news"] = {"status": "unavailable", "items": []}
                        if private["status"] == "complete":
                            private["status"] = "partial"
                    report_progress(
                        "portfolio_news", "completed" if private["news"]["status"] != "unavailable"
                        else "warning", "Đã kiểm tra tin theo các mã đang nắm", agents=["news"],
                    )
            except (HTTPException, TimeoutError):
                mark_unavailable()
                if spec.all_holdings_news:
                    private["news"] = {"status": "unavailable", "items": []}
                if spec.top_holding:
                    ticker = None
            report_progress(
                "portfolio", "completed" if private["status"] == "complete" else "warning",
                "Đã xử lý phần danh mục",
            )
        if spec.public_queries and ticker:
            public_context = QueryContext(
                ticker=ticker, as_of=request.context.as_of, document_id=request.context.document_id,
            )
            public_request = request.model_copy(update={
                "question": ". ".join(
                    text.format(ticker=ticker) for text in spec.public_queries
                ) + ".",
                "context": public_context,
                "options": QueryOptions(
                    include_trace=request.options.include_trace,
                    top_k=request.options.top_k,
                    news_mode=request.options.news_mode,
                ),
            })
            try:
                result = await _execute_owned_plan(
                    public_request, vault, db, user_id, reports,
                    conversation_report_owner(owner.scope, str(request.conversation_id)),
                    turn_id, http_request, isolated=True,
                )
            except (HTTPException, TimeoutError):
                result = QueryResponse(
                    trace_id=f"aq_{uuid4().hex}", status="insufficient_evidence",
                    answer="Chưa truy vấn được phần dữ liệu công khai trong lượt này.",
                    claims=[], warnings=[], dataset_snapshot_id="not_queried", owner_scoped=True,
                )
            if spec.uses_portfolio:
                await add_insight(result.answer if result.status in {"success", "partial"} else "")
                if not (
                    result.sections or result.synthesis or result.financial or result.clarification
                ):
                    private["notice"] = result.answer
                result.portfolio = private
                result.answer = "\n\n".join(filter(
                    None, (private.get("insight"), private["answer"], result.answer),
                ))
                result.status = (
                    "success" if result.status == "success" and private["status"] == "complete"
                    else "partial"
                )
            return result
        if spec.public_queries:
            notice = (
                "Chưa xác định được mã có tỷ trọng lớn nhất để tra cứu thêm."
                if spec.top_holding else "Bạn cho biết mã cổ phiếu cần tra cứu thêm."
            )
            private["answer"] = "\n\n".join(filter(None, (private["answer"], notice)))
            if private["status"] == "complete":
                private["status"] = "partial"
    if not private["answer"]:
        private["answer"] = (
            "Bạn có thể hỏi về tổng quan, tỷ trọng hoặc lãi/lỗ chưa thực hiện. "
            "Để hỏi riêng về thị trường, tin tức hoặc báo cáo tài chính, hãy tắt tùy chọn Danh mục."
        )
    await add_insight()
    return private_response()


@router.post("", response_model=QueryResponse, response_model_exclude_none=True)
async def query(
    request: QueryRequest,
    vault: Annotated[Vault, Depends(request_vault)],
    db: Session = Depends(get_db),  # noqa: B008
    x_user_id: str | None = Header(default=None),
    x_conversation_key: str | None = Header(default=None),
    reports: ReportService = None,
    http_request: Request = None,
    http_response: Response = None,
) -> QueryResponse:
    """Run the ordinary query path and optionally persist its conversation turn."""
    financial_enabled = reports is not None and reports.unified_chat_enabled
    settings = get_settings()
    ai_enabled = settings.query_router_mode == "ai"
    account_id = account_user_id(http_request, db) if http_request is not None else None
    use_portfolio = request.options.portfolio_account is not None
    if use_portfolio:
        if not account_id:
            raise HTTPException(
                401, "Đăng nhập Astro Fi để dùng danh mục.", headers=OWNED_TRACE_HEADERS,
            )
        if (
            not ai_enabled or request.channel != "web"
            or request.options.financial_followup or request.options.plan_followup
        ):
            raise HTTPException(
                422, "Tùy chọn Danh mục chỉ hỗ trợ câu hỏi mới trên Chat.",
                headers=OWNED_TRACE_HEADERS,
            )
        if not portfolio_ai_allowed(db, account_id):
            raise HTTPException(
                403, "Bạn cần đồng ý chia sẻ mã và tỷ trọng với Gemini trước.",
                headers=OWNED_TRACE_HEADERS,
            )
        if public_symbol_news(request.question):
            # Public request only, after account and consent checks. Do not pass holdings.
            use_portfolio = False
            request = request.model_copy(update={
                "options": request.options.model_copy(update={"portfolio_account": None}),
            })
    if http_response is not None and (
        request.conversation_id is not None
        or ai_enabled or financial_enabled or account_id is not None
    ):
        http_response.headers.update(OWNED_TRACE_HEADERS)
    if ai_enabled and settings.market_query_engine != "text_to_sql":
        raise HTTPException(
            status_code=503, detail="Chưa cấu hình bộ truy vấn thị trường Text-to-SQL.",
            headers=OWNED_TRACE_HEADERS,
        )
    if request.conversation_id is None:
        if request.client_turn_id is not None:
            raise HTTPException(
                status_code=422, detail="client_turn_id cần có conversation_id.",
                headers=OWNED_TRACE_HEADERS,
            )
        if ai_enabled or account_id is not None:
            raise HTTPException(
                status_code=422, detail="Hãy mở cuộc trò chuyện để sử dụng AI query.",
                headers=OWNED_TRACE_HEADERS,
            )
        if financial_enabled and classify_financial_intent(request.question) != "ordinary":
            raise HTTPException(
                status_code=422,
                detail="Hãy mở cuộc trò chuyện để hỏi báo cáo tài chính.",
                headers=OWNED_TRACE_HEADERS,
            )
        return await _execute_query(request, vault, db, x_user_id)
    if x_conversation_key is None and account_id is None:
        raise HTTPException(
            status_code=400, detail="Thiếu X-Conversation-Key.", headers=OWNED_TRACE_HEADERS
        )
    try:
        owner = request_conversation_owner(http_request, x_conversation_key, db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc), headers=OWNED_TRACE_HEADERS) from exc

    conversation_id = str(request.conversation_id)
    client_turn_id = str(request.client_turn_id or uuid4())
    raw_context = request.context.model_dump(mode="json")
    request_options = request.options.model_dump(mode="json", exclude={"portfolio_account"})
    if use_portfolio:
        key = settings.identity_session_secret.get_secret_value() or account_id
        request_options["portfolio_context"] = hmac.digest(
            key.encode(), f"{account_id}:{request.options.portfolio_account}".encode(), "sha256",
        ).hex()
    if request.options.financial_followup is None:
        request_options.pop("financial_followup", None)
    if not request.options.financial_new_question:
        request_options.pop("financial_new_question", None)
    if request.options.plan_followup is None:
        request_options.pop("plan_followup", None)
    try:
        ensure_owned_conversation(db, owner, conversation_id)
        financial_route = None
        if financial_enabled and not ai_enabled:
            financial_route = _financial_route(
                db, request, conversation_id, ai_dialogue=reports.ai_dialogue_enabled,
            )
        if ai_enabled or financial_route:
            resolution = FollowupResolution(
                request.question,
                {
                    "context": raw_context,
                    "followup": {"task": "ai_plan" if ai_enabled else "financial"},
                },
                request.dataset_snapshot_id if ai_enabled else None,
            )
        else:
            resolution = resolve_followup(
                db,
                conversation_id,
                request.question,
                raw_context,
                request.dataset_snapshot_id,
                request_options,
            )
        turn, is_new = begin_turn(
            db,
            owner=owner,
            conversation_id=conversation_id,
            client_turn_id=client_turn_id,
            question=request.question,
            context=raw_context,
            request_options=request_options,
            requested_snapshot_id=request.dataset_snapshot_id,
            resolution=resolution,
        )
    except ConversationNotFound as exc:
        raise HTTPException(
            status_code=404, detail="conversation not found", headers=OWNED_TRACE_HEADERS
        ) from exc
    except TurnInProgress as exc:
        raise HTTPException(status_code=409, detail=str(exc), headers=OWNED_TRACE_HEADERS) from exc
    except ConversationConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc), headers=OWNED_TRACE_HEADERS) from exc

    if not is_new:
        try:
            duplicate_response = response_for_duplicate(turn)
        except ConversationConflict as exc:
            raise HTTPException(
                status_code=409, detail=str(exc), headers=OWNED_TRACE_HEADERS
            ) from exc
        if "financial" not in duplicate_response and not duplicate_response.get("owner_scoped"):
            service.register_result(duplicate_response)
        ensure_account_session(http_request, db, owner.user_id)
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
        if owner.user_id is None:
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
            if use_portfolio:
                effective_request.options.portfolio_account = request.options.portfolio_account
                response = await _execute_portfolio_chat(
                    effective_request, vault, db, reports, owner, str(turn.id), http_request,
                )
            elif ai_enabled:
                response = await _execute_owned_plan(
                    effective_request,
                    vault,
                    db,
                    x_user_id,
                    reports,
                    conversation_report_owner(owner.scope, conversation_id),
                    str(turn.id),
                    http_request,
                )
            elif financial_route:
                assert reports is not None
                response = await _execute_financial(
                    reports,
                    financial_route,
                    request.question,
                    conversation_report_owner(owner.scope, conversation_id),
                )
            else:
                baseline = _owned_news_comparison_baseline(
                    db,
                    effective_request,
                    conversation_id,
                    owner,
                )
                if owner.user_id is not None:
                    response = await _execute_query(
                        effective_request,
                        vault,
                        db,
                        x_user_id,
                        news_comparison_baseline=baseline,
                        private_trace=True,
                    )
                elif baseline is None:
                    response = await _execute_query(effective_request, vault, db, x_user_id)
                else:
                    response = await _execute_query(
                        effective_request,
                        vault,
                        db,
                        x_user_id,
                        news_comparison_baseline=baseline,
                    )
        except asyncio.CancelledError:
            try:
                finish_turn(
                    db,
                    owner=owner,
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
                    owner=owner,
                    conversation_id=conversation_id,
                    turn_id=turn.id,
                    status="error",
                    response=None,
                    error=error,
                )
            except SQLAlchemyError:
                db.rollback()
                logger.warning("Could not persist failure of a conversation turn")
            if isinstance(exc, HTTPException):
                exc.headers = {**OWNED_TRACE_HEADERS, **(exc.headers or {})}
            raise

    response.conversation_id = request.conversation_id
    response.turn_id = UUID(turn.id)
    if owner.user_id is not None:
        # Account answers are retrieved through the account-owned turn, never
        # through the public legacy trace cache or trace repository.
        if not response.trace_id.startswith(OWNED_TRACE_PREFIX):
            response.trace_id = f"{OWNED_TRACE_PREFIX}{uuid4().hex}"
        response.owner_scoped = True
    response_payload = response.model_dump(mode="json", exclude_none=True)
    if response.financial is None and not response.owner_scoped:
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
            owner=owner,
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
        if response.financial is None and not response.owner_scoped:
            service.register_result(response_payload)
        logger.warning("Conversation response could not be saved")
    ensure_account_session(http_request, db, owner.user_id)
    return response


@router.post("/stream")
async def query_stream(
    request: QueryRequest,
    vault: Annotated[Vault, Depends(request_vault)],
    db: Session = Depends(get_db),  # noqa: B008
    x_user_id: str | None = Header(default=None),
    x_conversation_key: str | None = Header(default=None),
    reports: ReportService = None,
    http_request: Request = None,
) -> StreamingResponse:
    """Stream real operation events, followed by the unchanged validated result."""
    initial_account = account_user_id(http_request, db) if http_request is not None else None
    if request.options.portfolio_account is not None and initial_account is None:
        raise HTTPException(
            401, "Đăng nhập Astro Fi để dùng danh mục.", headers=OWNED_TRACE_HEADERS,
        )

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
                    request,
                    vault,
                    db,
                    x_user_id,
                    x_conversation_key,
                    reports,
                    http_request,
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
                    try:
                        ensure_account_session(http_request, db, initial_account)
                    except HTTPException as exc:
                        message = json.dumps({"message": str(exc.detail)}, ensure_ascii=False)
                        yield f"event: error\ndata: {message}\n\n"
                        break
                    yield ": keep-alive\n\n"
                    continue
                try:
                    ensure_account_session(http_request, db, initial_account)
                except HTTPException as exc:
                    event_type, payload = "error", {"message": str(exc.detail)}
                yield f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                if event_type in {"result", "error"}:
                    break
        finally:
            closed = True
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    cache_control = "no-cache, no-transform"
    if request.options.portfolio_account is not None or request.conversation_id is not None or (
        initial_account is not None
    ):
        cache_control = "private, no-store, no-transform"
    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": cache_control,
            "X-Accel-Buffering": "no",
            "Vary": OWNED_TRACE_HEADERS["Vary"],
        },
    )


@router.get("/traces/{trace_id}", response_model=QueryResponse, response_model_exclude_none=True)
def get_trace(
    trace_id: str,
    request: Request,
    response: Response,
    x_conversation_key: str | None = Header(default=None),
    db: Session = Depends(get_db),  # noqa: B008
) -> QueryResponse:
    if trace_id.startswith(OWNED_TRACE_PREFIX):
        response.headers.update(OWNED_TRACE_HEADERS)
        try:
            return QueryResponse.model_validate(
                owned_query_trace(db, trace_id, x_conversation_key, account_user_id(request, db))
            )
        except SQLAlchemyError as exc:
            db.rollback()
            raise HTTPException(
                503, "trace storage unavailable", headers=OWNED_TRACE_HEADERS
            ) from exc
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
def get_evidence(
    trace_id: str,
    request: Request,
    response: Response,
    x_conversation_key: str | None = Header(default=None),
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, object]:
    if trace_id.startswith(OWNED_TRACE_PREFIX):
        response.headers.update(OWNED_TRACE_HEADERS)
        try:
            result = owned_query_trace(
                db, trace_id, x_conversation_key, account_user_id(request, db)
            )
        except SQLAlchemyError as exc:
            db.rollback()
            raise HTTPException(
                503, "trace storage unavailable", headers=OWNED_TRACE_HEADERS
            ) from exc
        return {
            "trace_id": trace_id,
            "owner_scoped": True,
            "dataset_snapshot_id": result.get("dataset_snapshot_id"),
            "claims": result.get("claims", []),
            "warnings": result.get("warnings", []),
        }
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
