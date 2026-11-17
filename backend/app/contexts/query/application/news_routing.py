"""Recover an unambiguous News request from its original wording."""

import re
from collections.abc import Mapping
from datetime import datetime, time, timedelta

from app.contexts.news.application.disclosure_intent import (
    corporate_disclosure_requested,
    dividend_time_is_event_schedule,
)
from app.contexts.news.application.event_scope import dividend_fiscal_years
from app.contexts.news.application.evidence_coverage import coverage_requirements
from app.contexts.news.application.planner import (
    VIETNAM_TZ,
    infer_news_mode,
    news_rolling_hours,
    plan_news_query,
    requires_market,
    resolve_tickers,
    saved_only_news_requested,
)
from app.contexts.news.application.research_intent import news_research_intent
from app.contexts.news.application.search_focus import fold_text
from app.contexts.query.application.query_plan import (
    EntityReference,
    QueryPlan,
    QueryTask,
    TimeScope,
)
from app.integrations.financial_intent import classify_financial_intent

_NEWS_REQUEST = re.compile(
    r"(?:^tin\b|\b(?:tin tuc|tin moi|tim tren web|tra tren web|chi xem kho|"
    r"cong bo nao|bao chi|news)\b)"
)
_OWNERSHIP = re.compile(r"\b(?:so huu|nam(?: giu)?(?: gian tiep)?|chao mua)\b")
_SENSITIVE_OR_DEPENDENT = re.compile(
    r"\b(?:(?:danh muc|tai khoan) (?:cua )?(?:toi|tui|minh|em)|"
    r"tieu khoan|mat khau|otp|o luot truoc|o cau truoc|tinh den|"
    r"as of)\b"
)
_UNRESOLVED_DATE = re.compile(
    r"\b(?:hom qua|hom kia|thang truoc|nam truoc|tuan truoc)\b"
)
_CROSS_EVENT = re.compile(
    r"\b(?:va|dong thoi|kem theo) (?:so sanh|tra cuu|xem|cho biet|thu them)\b"
)


def _fallback_time(question: str, parsed) -> TimeScope | None:
    if hours := news_rolling_hours(question):
        if parsed.requested_day:
            return None
        return TimeScope(kind="rolling", count=hours, unit="hours")
    if dividend_time_is_event_schedule(question):
        return TimeScope()
    if parsed.requested_day:
        return TimeScope(kind="date", date=parsed.requested_day)
    if not parsed.explicit_window:
        return None if _UNRESOLVED_DATE.search(fold_text(question)) else TimeScope()
    start = parsed.window_start.astimezone(VIETNAM_TZ)
    end = parsed.window_end.astimezone(VIETNAM_TZ)
    if start >= end:
        return None
    if start.time() != time.min:
        days, remainder = divmod((end - start).total_seconds(), 86400)
        return (
            TimeScope(kind="rolling", count=int(days), unit="calendar_days")
            if days > 0 and not remainder and parsed.window_end == parsed.as_of else None
        )
    last_day = (end - timedelta(microseconds=1)).date()
    if start.date() == last_day:
        return TimeScope(kind="date", date=last_day)
    return TimeScope(kind="date_range", start=start.date(), end=last_day)


def bounded_news_plan(
    question: str,
    context: Mapping,
    *,
    as_of: datetime,
    default_mode: str,
    ticker: str | None = None,
) -> QueryPlan | None:
    """Build the same typed task as the planner when the known constraints suffice."""
    folded = fold_text(question)
    if (
        len(question) > 2000
        or context.get("selected_report")
        or requires_market(question)
        or classify_financial_intent(question) != "ordinary"
        or _SENSITIVE_OR_DEPENDENT.search(folded)
        or not (corporate_disclosure_requested(question) or _NEWS_REQUEST.search(folded)
                or saved_only_news_requested(question))
    ):
        return None
    intent = news_research_intent(question)
    if intent.compare_previous or intent.include_impact:
        return None
    symbols = set(resolve_tickers(question, user_query=True))
    for item in context.get("entities", ()):
        symbol = item.get("ticker")
        if symbol and any(
            phrase and f" {phrase} " in f" {folded} "
            for name in item.get("aliases", ()) if (phrase := fold_text(name))
        ):
            symbols.add(symbol)
    if len(symbols) > 1 or (ticker and ticker.strip().upper() not in symbols):
        return None
    symbol = next(iter(symbols), None)
    configured = context.get("source_mode")
    mode = (
        "snapshot" if context.get("as_of") or context.get("snapshot_id")
        or saved_only_news_requested(question)
        else configured if configured in {"saved", "snapshot", "live"}
        else infer_news_mode(question, assume_news=True) or default_mode
    )
    try:
        parsed = plan_news_query(question, context_as_of=as_of, context_ticker=symbol)
        scope = _fallback_time(question, parsed)
    except (TypeError, ValueError, OverflowError):
        return None
    if scope is None:
        return None
    if symbol:
        entity = EntityReference(mention=symbol, entity_id=symbol, ticker=symbol)
    else:
        # An exact date and saved-only request can explicitly identify a topic
        # by an acronym that is not a traded security.
        labels = set(re.findall(r"\b[A-Z][A-Z0-9]{2,7}\b", question))
        if not (mode == "snapshot" and parsed.requested_day and len(labels) == 1
                and saved_only_news_requested(question)):
            return None
        entity = EntityReference(mention=labels.pop())
    task = QueryTask(
        task_id="news_1",
        service="news",
        operation=(
            "evolution" if intent.mode == "evolution"
            else "verify" if _OWNERSHIP.search(folded) and "chua" in folded.split()
            else "latest"
        ),
        interpreted_question=question,
        entities=[entity],
        time_scope=scope,
        constraints={"source_mode": mode},
    )
    return QueryPlan(action="execute", original_question=question, tasks=[task])


def ground_disclosure_plan(plan: QueryPlan, literal: QueryPlan) -> QueryPlan:
    """Keep one confirmed issuer's related disclosure terms in one evidence search."""
    question = plan.original_question
    if (
        plan.action != "execute"
        or plan.services != ["news"]
        or not corporate_disclosure_requested(question)
        or not coverage_requirements(question)
        or _CROSS_EVENT.search(fold_text(question))
        or len(dividend_fiscal_years(question)) > 1
    ):
        return plan
    [combined] = literal.tasks
    [target] = combined.entities
    reason_only = coverage_requirements(question) == ("merger_reason",)
    for task in plan.tasks:
        if (
            (task.operation not in {"latest", "verify", "evolution"}
             and not (reason_only and task.operation == "impact"))
            or task.constraints.compare_previous
            or task.constraints.exclude
            or task.constraints.refresh
            or any(entity.ticker and entity.ticker != target.ticker for entity in task.entities)
        ):
            return plan
    modes = {task.constraints.source_mode for task in plan.tasks} - {"auto"}
    if len(modes) > 1:
        return plan
    if modes and combined.constraints.source_mode == "live" and not infer_news_mode(question):
        [source_mode] = modes
        combined.constraints.source_mode = source_mode
    dated = [
        task.time_scope for task in plan.tasks
        if task.time_scope.kind not in {"unspecified", "latest_available"}
    ]
    if combined.time_scope.kind == "unspecified" and dated:
        if any(window != dated[0] for window in dated):
            return plan
        # Dates for a scheduled corporate action do not constrain when its
        # notice was published. Keep explicitly requested publication dates.
        if not dividend_time_is_event_schedule(question):
            combined.time_scope = dated[0]
    combined.task_id = plan.tasks[0].task_id
    return plan.model_copy(update={"tasks": [combined]})
