"""Durable conversation storage and bounded, structured follow-up resolution."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.contexts.market.application.price_request import parse_price_request
from app.contexts.news.application.disclosure_intent import corporate_disclosure_requested
from app.contexts.news.application.planner import (
    infer_news_mode,
    plan_news_query,
    requires_market,
    requires_news,
)
from app.contexts.news.application.research_intent import news_research_intent
from app.db.models import ConversationRecord, ConversationTurnRecord, QueryTraceRecord
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

DEFAULT_TITLE = "Cuộc trò chuyện mới"
TURN_CONTEXT_LIMIT = 6
STALE_TURN_AFTER = timedelta(minutes=20)
TURN_CONTEXT_AVAILABLE = (
    ConversationTurnRecord.response["financial"]["status"]
    .as_string()
    .is_distinct_from("temporarily_unavailable")
)
_CAPABILITY = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_DATE_TOKEN = re.compile(
    r"(?<!\d)(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{4}|"
    r"\d{1,2}-\d{1,2}-\d{4})(?!\d)"
)
_TOPIC_PHRASES = {
    "interest rates": "lãi suất",
    "fed policy": "chính sách Fed",
    "inflation": "lạm phát",
    "exchange rates": "tỷ giá",
    "oil": "dầu mỏ",
    "commodities": "hàng hóa",
    "trade and tariffs": "thuế quan",
    "china": "Trung Quốc",
    "global growth": "tăng trưởng toàn cầu",
    "geopolitics": "địa chính trị",
    "supply chains": "chuỗi cung ứng",
    "banking": "ngân hàng",
    "real estate": "bất động sản",
    "financial services": "dịch vụ tài chính",
    "materials": "vật liệu",
    "technology": "công nghệ",
    "consumer": "hàng tiêu dùng",
    "retail": "bán lẻ",
    "energy": "năng lượng",
    "utilities": "tiện ích",
    "industrials": "công nghiệp",
    "insurance": "bảo hiểm",
    "agriculture": "nông nghiệp",
}


class ConversationNotFound(Exception):
    pass


class ConversationConflict(Exception):
    pass


class TurnInProgress(ConversationConflict):
    pass


@dataclass(frozen=True, slots=True)
class FollowupResolution:
    resolved_question: str
    context: dict[str, object]
    dataset_snapshot_id: str | None
    clarification: str | None = None


def owner_hash(capability: str | None) -> str:
    """Validate and digest the browser capability without retaining its raw value."""
    if capability is None or _CAPABILITY.fullmatch(capability) is None:
        raise ValueError("X-Conversation-Key phải có từ 32 đến 128 ký tự URL-safe.")
    return hashlib.sha256(capability.encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class ConversationOwner:
    """An authenticated account or the holder of an existing guest capability."""

    scope: str
    user_id: str | None = None

    @classmethod
    def from_credentials(cls, key: str | None, user_id: str | None) -> ConversationOwner:
        if user_id is not None:
            scope = hashlib.sha256(f"astrofi-account-conversation:{user_id}".encode()).hexdigest()
            return cls(scope, user_id)
        return cls(owner_hash(key))

    def conditions(self):
        return (
            ConversationRecord.owner_hash == self.scope,
            ConversationRecord.user_id == self.user_id,
        )


def _now() -> datetime:
    return datetime.now(UTC)


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _owned_conversation(
    db: Session, conversation_id: str, owner: ConversationOwner
) -> ConversationRecord:
    conversation = db.scalar(
        select(ConversationRecord).where(
            ConversationRecord.id == conversation_id,
            *owner.conditions(),
        )
    )
    if conversation is None:
        raise ConversationNotFound
    return conversation


def ensure_owned_conversation(db: Session, owner: ConversationOwner, conversation_id: str) -> None:
    _owned_conversation(db, conversation_id, owner)


def _expire_stale_turns(db: Session, conversation: ConversationRecord) -> bool:
    cutoff = _now() - STALE_TURN_AFTER
    stale: list[ConversationTurnRecord] = []
    for turn in db.scalars(
        select(ConversationTurnRecord).where(
            ConversationTurnRecord.conversation_id == conversation.id,
            ConversationTurnRecord.status.in_(("accepted", "running")),
        )
    ):
        if _aware_utc(turn.started_at) < cutoff:
            stale.append(turn)
    if not stale:
        return False
    finished = _now()
    for turn in stale:
        turn.status = "cancelled"
        turn.finished_at = finished
        turn.error = "Yêu cầu bị gián đoạn trước khi hoàn tất. Hãy gửi lại câu hỏi để thử lại."
    conversation.updated_at = finished
    return True


def create_conversation(
    db: Session, owner: ConversationOwner, title: str | None = None
) -> ConversationRecord:
    now = _now()
    clean_title = (title or "").strip()[:160] or DEFAULT_TITLE
    conversation = ConversationRecord(
        id=str(uuid4()),
        owner_hash=owner.scope,
        user_id=owner.user_id,
        title=clean_title,
        created_at=now,
        updated_at=now,
    )
    db.add(conversation)
    db.commit()
    db.refresh(conversation)
    return conversation


def list_conversations(
    db: Session, owner: ConversationOwner, *, offset: int = 0, limit: int = 50
) -> tuple[list[ConversationRecord], int]:
    total = (
        db.query(ConversationRecord)
        .filter(*owner.conditions())
        .count()
    )
    conversations = list(
        db.scalars(
            select(ConversationRecord)
            .where(*owner.conditions())
            .order_by(ConversationRecord.updated_at.desc(), ConversationRecord.id.desc())
            .offset(offset)
            .limit(limit)
        )
    )
    expired = False
    for conversation in conversations:
        expired = _expire_stale_turns(db, conversation) or expired
    if expired:
        db.commit()
    return conversations, total


def get_conversation_detail(
    db: Session,
    owner: ConversationOwner,
    conversation_id: str,
    *,
    offset: int | None = None,
    limit: int = 200,
) -> dict[str, object]:
    conversation = _owned_conversation(db, conversation_id, owner)
    if _expire_stale_turns(db, conversation):
        db.commit()
    total_turns = db.query(ConversationTurnRecord).filter(
        ConversationTurnRecord.conversation_id == conversation_id
    ).count()
    page_offset = max(total_turns - limit, 0) if offset is None else min(offset, total_turns)
    turns = list(
        db.scalars(
            select(ConversationTurnRecord)
            .where(ConversationTurnRecord.conversation_id == conversation_id)
            .order_by(ConversationTurnRecord.started_at.asc(), ConversationTurnRecord.id.asc())
            .offset(page_offset)
            .limit(limit)
        )
    )
    return {
        **conversation_summary(conversation),
        "turns": [turn_detail(turn) for turn in turns],
        "turns_offset": page_offset,
        "turns_limit": limit,
        "turns_total": total_turns,
        "turns_has_more": page_offset > 0,
    }


def conversation_summary(conversation: ConversationRecord) -> dict[str, object]:
    return {
        "id": conversation.id,
        "title": conversation.title,
        "created_at": conversation.created_at,
        "updated_at": conversation.updated_at,
    }


def turn_detail(turn: ConversationTurnRecord) -> dict[str, object]:
    return {
        "id": turn.id,
        "question": turn.question,
        "resolved_question": turn.resolved_question,
        "status": turn.status,
        "started_at": turn.started_at,
        "finished_at": turn.finished_at,
        "response": turn.response,
        "error": turn.error,
        "request_context": turn.request_context,
        "request_options": turn.request_options,
        "dataset_snapshot_id": turn.dataset_snapshot_id,
    }


def delete_conversation(db: Session, owner: ConversationOwner, conversation_id: str) -> None:
    conversation = _owned_conversation(db, conversation_id, owner)
    active = db.scalar(
        select(ConversationTurnRecord.id).where(
            ConversationTurnRecord.conversation_id == conversation_id,
            ConversationTurnRecord.status.in_(("accepted", "running")),
        )
    )
    if active is not None:
        raise TurnInProgress(
            "Đang có câu trả lời được tạo. Hãy chờ hoàn tất rồi xóa cuộc trò chuyện."
        )
    turns = list(
        db.scalars(
            select(ConversationTurnRecord).where(
                ConversationTurnRecord.conversation_id == conversation.id
            )
        )
    )
    for turn in turns:
        trace_id = turn.response.get("trace_id") if isinstance(turn.response, dict) else None
        if isinstance(trace_id, str):
            trace = db.get(QueryTraceRecord, trace_id)
            if trace is not None:
                trace.conversation_id = None
                trace.conversation_turn_id = None
    # Explicit deletion also works in SQLite configurations that do not enable
    # foreign-key cascades on every connection.
    db.query(ConversationTurnRecord).filter(
        ConversationTurnRecord.conversation_id == conversation.id
    ).delete(synchronize_session=False)
    db.delete(conversation)
    db.commit()


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.casefold())
    return "".join(char for char in decomposed if unicodedata.category(char) != "Mn").replace(
        "đ", "d"
    )


def _entities_and_topics(
    question: str, context_ticker: str | None = None
) -> tuple[list[str], list[str]]:
    try:
        # Normalize only sequences of single letters for query entity lookup.
        # Ordinary lowercase words still pass through the planner's ambiguity
        # guards; article evidence extraction is unaffected.
        entity_question = re.sub(
            r"(?<=\b[A-Z])\s+(?=[A-Z]\b)", "", question, flags=re.IGNORECASE
        )
        plan = plan_news_query(entity_question, context_ticker=context_ticker)
    except (TypeError, ValueError):
        return [], []
    return list(plan.tickers), list(plan.topics)


def _detect_task(question: str) -> str | None:
    folded = _fold(question)
    news_intent = requires_news(question)
    market_intent = requires_market(question)
    if news_research_intent(question).mode != "latest":
        return "news_market" if market_intent else "news"
    _tickers, topics = _entities_and_topics(question)
    explicit_news = any(
        term in folded
        for term in ("tin tuc", "tin ve", "news", "su kien", "announcement", "bao chi")
    ) or folded.startswith("tin ")
    if explicit_news or corporate_disclosure_requested(question) or (news_intent and topics):
        return "news_market" if market_intent else "news"
    if news_intent and any(term in folded for term in ("moi nhat", "latest", "recent")):
        return "news_market" if market_intent else "news"
    if any(term in folded for term in ("so sanh", "doi chieu", "compare")):
        return "compare"
    if any(term in folded for term in ("phan tich ky thuat", "technical")):
        return "technical"
    if any(term in folded for term in ("fundamental", "co ban", "dinh gia", "valuation")):
        return "fundamental"
    if any(term in folded for term in ("tu dau thang", "trong thang", "month to date")):
        return "month_to_date"
    if any(term in folded for term in ("lich su", "history")):
        return "history"
    for key, terms in (
        ("rsi", ("rsi",)),
        ("macd", ("macd",)),
        ("sma20", ("sma20", "ma20")),
        ("sma50", ("sma50", "ma50")),
        ("sma200", ("sma200", "ma200")),
        ("pe", ("p/e", "pe ")),
        ("pb", ("p/b", "pb ")),
        ("volume", ("khoi luong", "volume")),
        ("open", ("mo cua", "open")),
        ("high", ("cao nhat", "high")),
        ("low", ("thap nhat", "low")),
    ):
        if any(term in folded for term in terms):
            return key
    price_request = parse_price_request(question)
    if price_request.explicit_close:
        return "close_price"
    if price_request.is_price_request and price_request.wants_intraday:
        return "current_price"
    if price_request.is_price_request:
        return "latest_price"
    if any(term in folded for term in ("vi sao", "why", "nguyen nhan")):
        return "why"
    if any(
        term in folded
        for term in ("anh huong the nao", "tac dong", "impact", "anh huong")
    ):
        return "impact"
    if any(term in folded for term in ("nguon dau", "nguon nao", "source", "evidence")):
        return "sources"
    return None


def _time_scope(question: str, context: dict[str, object]) -> dict[str, object]:
    folded = _fold(question)
    dates = _DATE_TOKEN.findall(question)
    if len(dates) >= 2:
        return {"kind": "date_range", "value": [dates[0], dates[1]]}
    if dates:
        return {"kind": "date", "value": dates[0]}
    days_match = re.search(r"\b(\d{1,3})\s*(?:ngay|days?)\b", folded)
    if days_match and 1 <= int(days_match.group(1)) <= 366:
        return {"kind": "relative", "value": f"{days_match.group(1)}_days"}
    if any(term in folded for term in ("dau thang", "trong thang", "month to date")):
        return {"kind": "relative", "value": "month_to_date"}
    if any(term in folded for term in ("hom nay", "today", "this week", "tuan nay")):
        scope = "today" if any(term in folded for term in ("hom nay", "today")) else "this_week"
        return {"kind": "relative", "value": scope}
    if any(term in folded for term in ("hom qua", "yesterday", "tuan truoc", "last week")):
        scope = (
            "yesterday"
            if any(term in folded for term in ("hom qua", "yesterday"))
            else "last_week"
        )
        return {"kind": "relative", "value": scope}
    if any(term in folded for term in ("bay gio", "hien tai", "right now")):
        return {"kind": "relative", "value": "now"}
    as_of = context.get("as_of")
    period = context.get("period")
    if isinstance(as_of, str) and as_of:
        return {"kind": "as_of", "value": as_of}
    if isinstance(period, str) and period.strip():
        # Preserve only the explicit structured field. Natural-language question
        # content is never copied into follow-up state.
        return {"kind": "period", "value": period[:80]}
    return {}


def _render_task(
    task: str, ticker: str, time_scope: dict[str, object], topics: list[str]
) -> str:
    topic_text = " và ".join(
        _TOPIC_PHRASES[topic]
        for topic in topics
        if isinstance(topic, str) and topic in _TOPIC_PHRASES
    )
    phrases = {
        "news": (
            f"Tin tức về {topic_text} ảnh hưởng đến {ticker}"
            if topic_text
            else f"Tin tức mới nhất về {ticker}"
        ),
        "news_market": (
            f"Tin tức về {topic_text} và giá cổ phiếu {ticker}"
            if topic_text
            else f"Tin tức và giá cổ phiếu {ticker}"
        ),
        "why": f"Tin tức có thể giải thích diễn biến của {ticker}",
        "impact": (
            f"Tin tức về {topic_text} có thể ảnh hưởng đến {ticker}"
            if topic_text
            else f"Tin tức và tác động có thể có đến {ticker}"
        ),
        "sources": f"Tin tức mới nhất về {ticker}, kèm nguồn và bằng chứng",
        "technical": f"Phân tích kỹ thuật {ticker}",
        "fundamental": f"Phân tích cơ bản {ticker}",
        "month_to_date": f"Biến động từ đầu tháng đến nay của {ticker}",
        "history": f"Lịch sử giá {ticker}",
        "rsi": f"RSI của {ticker}",
        "macd": f"MACD của {ticker}",
        "sma20": f"SMA20 của {ticker}",
        "sma50": f"SMA50 của {ticker}",
        "sma200": f"SMA200 của {ticker}",
        "pe": f"P/E của {ticker}",
        "pb": f"P/B của {ticker}",
        "volume": f"Khối lượng gần nhất của {ticker}",
        "open": f"Giá mở cửa gần nhất của {ticker}",
        "high": f"Giá cao nhất gần nhất của {ticker}",
        "low": f"Giá thấp nhất gần nhất của {ticker}",
        "latest_price": f"Giá gần nhất của {ticker}",
        "close_price": f"Giá đóng cửa gần nhất của {ticker}",
        "current_price": f"Giá hiện tại của {ticker}",
    }
    question = phrases[task]
    scope_kind = time_scope.get("kind")
    scope_value = time_scope.get("value")
    if scope_kind == "date" and isinstance(scope_value, str):
        question += f" ngày {scope_value}"
    elif scope_kind == "date_range" and isinstance(scope_value, list) and len(scope_value) == 2:
        start, end = scope_value
        if isinstance(start, str) and isinstance(end, str):
            question += f" từ {start} đến {end}"
    elif scope_kind == "relative" and isinstance(scope_value, str):
        scope_phrases = {
            "today": "hôm nay",
            "yesterday": "hôm qua",
            "now": "hiện tại",
            "this_week": "trong tuần này",
            "last_week": "trong tuần trước",
            "month_to_date": "từ đầu tháng đến nay",
        }
        relative = scope_phrases.get(scope_value)
        if relative is None and scope_value.endswith("_days"):
            relative = f"trong {scope_value.removesuffix('_days')} ngày qua"
        if relative and not (task == "current_price" and scope_value == "now"):
            question += f" {relative}"
    return question


def resolve_followup(
    db: Session,
    conversation_id: str,
    question: str,
    context: dict[str, object],
    dataset_snapshot_id: str | None,
    request_options: dict[str, object] | None = None,
) -> FollowupResolution:
    """Resolve only clear follow-ups using at most six prior structured user turns."""
    requested_options = dict(request_options or {})
    if requested_options.get("news_mode") is None:
        inferred_mode = infer_news_mode(question)
        if inferred_mode is not None:
            requested_options["news_mode"] = inferred_mode
    previous_turns = list(
        db.scalars(
            select(ConversationTurnRecord)
            .where(
                ConversationTurnRecord.conversation_id == conversation_id,
                ConversationTurnRecord.status.not_in(
                    ("accepted", "running", "cancelled", "error")
                ),
                TURN_CONTEXT_AVAILABLE,
                ConversationTurnRecord.request_options["portfolio_context"].as_string().is_(None),
            )
            .order_by(ConversationTurnRecord.started_at.desc())
            .limit(TURN_CONTEXT_LIMIT)
        )
    )
    explicit_entities, current_topics = _entities_and_topics(question)
    context_ticker = context.get("ticker")
    contextual_entities = (
        _entities_and_topics("stock", context_ticker)[0]
        if isinstance(context_ticker, str) and context_ticker
        else []
    )
    current_entities = explicit_entities or contextual_entities
    current_task = _detect_task(question)
    impact_requested = any(
        phrase in _fold(question) for phrase in ("anh huong", "tac dong", "impact")
    )
    question_time = _time_scope(question, {})
    context_time = _time_scope("", context)
    current_time = question_time or context_time
    current_folded = _fold(question)
    research_intent = news_research_intent(question)
    explicit_now = research_intent.compare_previous or (
        question_time.get("kind") == "relative" and question_time.get("value") == "now"
    )
    effective_context = dict(context)
    effective_snapshot = dataset_snapshot_id
    previous_context = previous_turns[0].request_context if previous_turns else {}
    if not isinstance(previous_context, dict):
        previous_context = {}
    previous_resolved_context = previous_context.get("resolved_context")
    if not isinstance(previous_resolved_context, dict):
        previous_resolved_context = {}
    restored_as_of = context.get("as_of") in (None, previous_resolved_context.get("as_of"))
    restored_period = context.get("period") in (None, previous_resolved_context.get("period"))
    restored_snapshot = dataset_snapshot_id in (
        None,
        previous_context.get("effective_dataset_snapshot_id"),
    )
    if explicit_now and previous_turns:
        # "Now" clears only values the browser restored from this conversation.
        # Current user-selected values remain independently authoritative.
        if restored_as_of:
            effective_context["as_of"] = None
        if restored_period:
            effective_context["period"] = None
        if restored_snapshot:
            effective_snapshot = None
    elif question_time and restored_period:
        # The question's new date window replaces a restored period selector;
        # as_of and dataset snapshot remain independent availability boundaries.
        if restored_period:
            effective_context["period"] = None
    if len(explicit_entities) == 1:
        effective_context["ticker"] = explicit_entities[0]
    followup_cue = (
        any(term in current_folded for term in ("con ", "thi sao", "what about", "and "))
        or len(current_folded.split()) <= 4
        or research_intent.compare_previous
    )
    if (
        not previous_turns
        or not followup_cue
        or (current_task is not None and current_entities)
    ):
        return FollowupResolution(
            question,
            {
                "context": effective_context,
                "followup": {
                    "task": current_task,
                    "tickers": current_entities,
                    "topics": current_topics,
                    "time_scope": current_time,
                    "impact_requested": impact_requested,
                },
                "requested_dataset_snapshot_id": dataset_snapshot_id,
                "resolved_options": requested_options,
            },
            effective_snapshot,
        )

    previous = previous_turns[0]
    previous_context = previous.request_context or {}
    previous_followup = (
        previous_context.get("followup") if isinstance(previous_context, dict) else None
    )
    if not isinstance(previous_followup, dict):
        previous_followup = {}
    previous_tickers = previous_followup.get("tickers")
    if not isinstance(previous_tickers, list):
        previous_tickers = []
    previous_tickers = [ticker for ticker in previous_tickers if isinstance(ticker, str)]
    previous_topics = previous_followup.get("topics")
    if not isinstance(previous_topics, list):
        previous_topics = []
    previous_topics = [topic for topic in previous_topics if isinstance(topic, str)]
    previous_task = previous_followup.get("task")
    if not isinstance(previous_task, str) or previous_task not in {
        "news",
        "news_market",
        "why",
        "impact",
        "sources",
        "technical",
        "fundamental",
        "month_to_date",
        "history",
        "rsi",
        "macd",
        "sma20",
        "sma50",
        "sma200",
        "pe",
        "pb",
        "volume",
        "open",
        "high",
        "low",
        "latest_price",
        "close_price",
        "current_price",
        "compare",
    }:
        return FollowupResolution(
            question,
            {
                "context": effective_context,
                "followup": {"task": current_task, "tickers": current_entities},
                "resolved_options": requested_options,
            },
            effective_snapshot,
        )

    if not current_entities and previous_task in {
        "latest_price", "close_price", "current_price", "open", "high", "low", "history",
    }:
        # A reply to "which symbol?" may name an SSI symbol outside the
        # dashboard's display universe. It remains a provider query candidate;
        # the source must prove the actual symbol before answering.
        from app.contexts.query.application.service import QueryService

        literal_reply = re.sub(r"\s+", "", question.strip())
        candidate_question = (
            "Giá " + literal_reply
            if re.fullmatch(r"[A-Za-z]{3}", literal_reply)
            else question
        )
        candidate = QueryService().live_ticker_for(candidate_question)
        if candidate:
            current_entities = [candidate]

    pronoun_only = not current_entities and any(
        token in current_folded.split()
        for token in ("no", "nay", "do", "they", "it", "them", "that", "this")
    )
    if len(previous_tickers) > 1 and (
        pronoun_only or (current_task is not None and not current_entities)
    ):
        clarification = "Bạn muốn tiếp tục với mã nào? Câu hỏi trước có nhắc đến nhiều mã cổ phiếu."
        return FollowupResolution(
            question,
            {
                "context": effective_context,
                "followup": {"task": previous_task, "tickers": [], "ambiguous": True},
                "resolved_options": requested_options,
            },
            effective_snapshot,
            clarification,
        )
    if previous_task == "compare" and current_task is None:
        clarification = "Bạn muốn so sánh mã hiện tại với mã nào?"
        return FollowupResolution(
            question,
            {
                "context": effective_context,
                "followup": {
                    "task": previous_task,
                    "tickers": current_entities,
                    "ambiguous": True,
                },
                "resolved_options": requested_options,
            },
            effective_snapshot,
            clarification,
        )

    ticker = current_entities[0] if len(current_entities) == 1 else (
        previous_tickers[0] if len(previous_tickers) == 1 else None
    )
    if ticker is None:
        return FollowupResolution(
            question,
            {
                "context": effective_context,
                "followup": {"task": previous_task, "tickers": []},
                "resolved_options": requested_options,
            },
            effective_snapshot,
        )

    inherited_context = dict(effective_context)
    inherited_time = previous_followup.get("time_scope")
    if not isinstance(inherited_time, dict):
        inherited_time = {}
    previous_as_of = previous_resolved_context.get("as_of")
    if (
        inherited_context.get("as_of") is None
        and isinstance(previous_as_of, str)
        and not explicit_now
    ):
        inherited_context["as_of"] = previous_as_of
    previous_period = previous_resolved_context.get("period")
    if (
        inherited_context.get("period") is None
        and isinstance(previous_period, str)
        and not question_time
    ):
        inherited_context["period"] = previous_period[:80]
    inherited_context["ticker"] = ticker
    topics = current_topics or previous_topics
    inherited_snapshot = effective_snapshot
    if inherited_snapshot is None and not explicit_now:
        previous_snapshot = previous_context.get("effective_dataset_snapshot_id")
        if isinstance(previous_snapshot, str):
            inherited_snapshot = previous_snapshot
    if question_time:
        time_scope = question_time
    elif context_time.get("kind") == "period" and not restored_period:
        time_scope = context_time
    elif inherited_time.get("kind") in {"date", "date_range", "relative", "period"}:
        time_scope = inherited_time
    else:
        time_scope = context_time or inherited_time
    resolved_task = current_task or previous_task
    resolved_question = (
        question if research_intent.mode != "latest"
        else _render_task(resolved_task, ticker, time_scope, topics)
    )
    if current_task is None:
        impact_requested = impact_requested or previous_followup.get("impact_requested") is True
    if (
        impact_requested
        and resolved_task in {"news", "news_market"}
        and not any(term in _fold(resolved_question) for term in ("anh huong", "tac dong"))
    ):
        resolved_question += ". Phân tích ảnh hưởng có điều kiện."
    resolved_options = dict(requested_options)
    if resolved_options.get("news_mode") is None:
        previous_options = previous_context.get("resolved_options")
        if not isinstance(previous_options, dict):
            previous_options = previous.request_options
        previous_news_mode = previous_options.get("news_mode")
        if previous_news_mode in {"live", "snapshot"}:
            resolved_options["news_mode"] = previous_news_mode
    # as_of and period are already represented by the inherited structured fields;
    # relative scopes stay relative so a live follow-up uses the current clock.
    return FollowupResolution(
        resolved_question,
        {
            "context": inherited_context,
            "followup": {
                "task": resolved_task,
                "tickers": [ticker],
                "topics": topics,
                "time_scope": time_scope,
                "impact_requested": impact_requested,
            },
            "requested_dataset_snapshot_id": dataset_snapshot_id,
            "effective_dataset_snapshot_id": inherited_snapshot,
            "context_source_turn_id": previous.id,
            "resolved_options": resolved_options,
        },
        inherited_snapshot,
    )


def _stored_request_context(
    *,
    context: dict[str, object],
    followup: dict[str, object],
    requested_snapshot_id: str | None,
    extra: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "context": context,
        "followup": followup,
        "requested_dataset_snapshot_id": requested_snapshot_id,
        **(extra or {}),
    }


def begin_turn(
    db: Session,
    *,
    owner: ConversationOwner,
    conversation_id: str,
    client_turn_id: str,
    question: str,
    context: dict[str, object],
    request_options: dict[str, object],
    requested_snapshot_id: str | None,
    resolution: FollowupResolution,
) -> tuple[ConversationTurnRecord, bool]:
    """Insert accepted then running, returning (turn, is_new)."""
    conversation = _owned_conversation(db, conversation_id, owner)
    _expire_stale_turns(db, conversation)
    db.commit()
    existing = db.scalar(
        select(ConversationTurnRecord).where(
            ConversationTurnRecord.conversation_id == conversation_id,
            ConversationTurnRecord.client_turn_id == client_turn_id,
        )
    )
    if existing is not None:
        stored_context = existing.request_context.get("context", {})
        stored_snapshot = existing.request_context.get("requested_dataset_snapshot_id")
        if (
            existing.question != question
            or stored_context != context
            or existing.request_options != request_options
            or stored_snapshot != requested_snapshot_id
        ):
            raise ConversationConflict("Mã lượt hỏi này đã được dùng cho một yêu cầu khác.")
        if existing.status in {"accepted", "running"}:
            raise TurnInProgress("Đang có một câu hỏi khác được xử lý trong cuộc trò chuyện này.")
        return existing, False

    active = db.scalar(
        select(ConversationTurnRecord).where(
            ConversationTurnRecord.conversation_id == conversation_id,
            ConversationTurnRecord.status.in_(("accepted", "running")),
        )
    )
    if active is not None:
        raise TurnInProgress("Đang có một câu hỏi khác được xử lý trong cuộc trò chuyện này.")

    now = _now()
    latest_started = db.scalar(
        select(ConversationTurnRecord.started_at)
        .where(ConversationTurnRecord.conversation_id == conversation_id)
        .order_by(ConversationTurnRecord.started_at.desc())
        .limit(1)
    )
    if latest_started is not None:
        # Keep confirmation revisions ordered even when the OS clock repeats or moves backwards.
        now = max(now, _aware_utc(latest_started) + timedelta(microseconds=1))
    followup = resolution.context.get("followup", {})
    stored_context = _stored_request_context(
        context=context,
        followup=followup if isinstance(followup, dict) else {},
        requested_snapshot_id=requested_snapshot_id,
        extra={
            "resolved_context": resolution.context.get("context", context),
            "resolved_options": resolution.context.get("resolved_options", request_options),
            "context_source_turn_id": resolution.context.get("context_source_turn_id"),
            "effective_dataset_snapshot_id": resolution.dataset_snapshot_id,
        },
    )
    turn = ConversationTurnRecord(
        id=client_turn_id,
        client_turn_id=client_turn_id,
        conversation_id=conversation_id,
        question=question,
        resolved_question=resolution.resolved_question,
        status="accepted",
        started_at=now,
        finished_at=None,
        response=None,
        error=None,
        request_context=stored_context,
        request_options=request_options,
        dataset_snapshot_id=requested_snapshot_id,
    )
    db.add(turn)
    if conversation.title == DEFAULT_TITLE:
        conversation.title = question.strip().replace("\n", " ")[:160] or DEFAULT_TITLE
    conversation.updated_at = now
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        existing = db.scalar(
            select(ConversationTurnRecord).where(
                ConversationTurnRecord.conversation_id == conversation_id,
                ConversationTurnRecord.client_turn_id == client_turn_id,
            )
        )
        active = db.scalar(
            select(ConversationTurnRecord).where(
                ConversationTurnRecord.conversation_id == conversation_id,
                ConversationTurnRecord.status.in_(("accepted", "running")),
            )
        )
        if existing is not None:
            raise ConversationConflict("Mã lượt hỏi này đã được sử dụng.") from exc
        if active is not None:
            raise TurnInProgress(
                "Đang có một câu hỏi khác được xử lý trong cuộc trò chuyện này."
            ) from exc
        global_existing = db.get(ConversationTurnRecord, client_turn_id)
        if global_existing is not None:
            raise ConversationConflict(
                "Mã lượt hỏi này đã được sử dụng. Hãy tạo mã lượt mới để gửi câu hỏi."
            ) from exc
        raise
    turn.status = "running"
    db.commit()
    db.refresh(turn)
    return turn, True


def finish_turn(
    db: Session,
    *,
    owner: ConversationOwner,
    conversation_id: str,
    turn_id: str,
    status: str,
    response: dict[str, object] | None,
    error: str | None = None,
) -> None:
    conversation = _owned_conversation(db, conversation_id, owner)
    turn = db.scalar(
        select(ConversationTurnRecord).where(
            ConversationTurnRecord.id == turn_id,
            ConversationTurnRecord.conversation_id == conversation_id,
        )
    )
    if turn is None:
        raise ConversationNotFound
    if turn.status not in {"accepted", "running"}:
        return
    finished = _now()
    turn.status = status
    turn.finished_at = finished
    turn.response = response
    turn.error = error
    if response is not None:
        snapshot_id = response.get("dataset_snapshot_id")
        turn.dataset_snapshot_id = snapshot_id if isinstance(snapshot_id, str) else None
    conversation.updated_at = finished
    db.commit()


def response_for_duplicate(turn: ConversationTurnRecord) -> dict[str, object]:
    if turn.status in {"cancelled", "error"}:
        raise ConversationConflict(
            "Lượt hỏi trước đã kết thúc mà không thể khôi phục câu trả lời. "
            "Hãy tạo mã lượt mới để thử lại."
        )
    if not isinstance(turn.response, dict):
        raise ConversationConflict(
            "Lượt hỏi cũ đã kết thúc nhưng chưa có câu trả lời để khôi phục. "
            "Hãy thử bằng mã lượt mới."
        )
    return dict(turn.response)


def history_status(query_status: str) -> str:
    if query_status == "success":
        return "success"
    if query_status in {"partial", "insufficient_evidence"}:
        return "partial"
    return "error"
