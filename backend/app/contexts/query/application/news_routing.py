"""Recover an unambiguous News request from its original wording."""

import re
from collections.abc import Mapping
from datetime import datetime, time, timedelta

from app.contexts.news.application.disclosure_intent import (
    corporate_disclosure_requested,
    dividend_time_is_event_schedule,
)
from app.contexts.news.application.event_scope import (
    dividend_fiscal_years,
    has_only_dividend_fiscal_year,
    named_news_scope,
    saved_project_history,
)
from app.contexts.news.application.evidence_coverage import (
    coverage_requirements,
    disclosure_history_requested,
)
from app.contexts.news.application.planner import (
    VIETNAM_TZ,
    explicit_web_news_requested,
    infer_news_mode,
    news_requested_day,
    news_rolling_hours,
    plan_news_query,
    requires_market,
    resolve_tickers,
    saved_only_news_requested,
)
from app.contexts.news.application.research_intent import news_research_intent
from app.contexts.news.application.search_focus import fold_text
from app.contexts.news.infrastructure.sources import requested_media_sources
from app.contexts.query.application.query_plan import (
    EntityReference,
    QueryPlan,
    QueryTask,
    TimeScope,
)
from app.integrations.financial_intent import classify_financial_intent

_NEWS_REQUEST = re.compile(
    r"(?:^tin\b|\b(?:tin tuc|tin moi|tin kinh doanh|tin doanh nghiep|"
    r"tim (?:them )?tren web|tra tren web|chi xem kho|kho tin|(?:bai|tin) da luu|"
    r"cong bo nao|bao chi|news)\b)"
)
_ARCHIVED_ARTICLE_REQUEST = re.compile(
    r"^(?:(?:trong kho(?: tin)?|trong thu vien tin)(?: da luu)? )?"
    r"(?:(?:hay|vui long|ban) )?"
    r"(?:tim(?: kiem)?|tra(?: cuu)?|doc|xem|mo|tom tat)"
    r"(?: giup)?(?: (?:toi|tui|minh))? (?:cac |nhung )?bai\b(?! (?:toan|tap|giang)\b)"
)
_EXPLICIT_NEWS_SYMBOL = re.compile(
    r"(?i:\b(?:cổ phiếu|mã(?: chứng khoán)?|ticker)\s+)([A-Z][A-Z0-9]{2,5})(?!\w)"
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
_NEWS_BOUNDARY = re.compile(r"[,;.?!]\s*|\b(?:và|rồi|đồng thời|còn)\s+", re.I)
_RECENT_PUBLICATIONS = re.compile(r"\b(?:tin(?: tuc)?|bai(?: viet| bao)?)\b")
_OLD_EVENT = re.compile(
    r"\b(?:su kien|tin(?: tuc)?|cong bo|thong tin|viec|chuong trinh|du an) "
    r"(?:cu|truoc do|tu truoc)\b|\b(?:cac|nhung) su kien da cong bo truoc\b"
)
_CURRENT_EFFECT = re.compile(
    r"\b(?:con|van|dang) (?:con )?(?:hieu luc|anh huong|tac dong|tiep dien|"
    r"trien khai|duoc trien khai)\b"
)
_DEPENDENT_NEWS = re.compile(
    r"\b(?:tin|bai|su kien) (?:nay|do|vua neu|vua tim)|\b(?:dua vao|dua tren|tie[p] theo cua)\b"
)


_CLAUSE_JOIN = re.compile(r"\s+(?:và|còn|đồng thời|ngoài ra)\s+|[;\n]+|(?<=[?.!])\s+", re.I)
_CITATION_TAIL = re.compile(
    r"(?<=[?.!])\s+(?:vui lòng\s+)?(?:dẫn|ghi|nêu|kèm)\s+(?:riêng\s+)?"
    r"(?:nguồn|link|bài gốc|đường dẫn|đơn vị)\b[^?.!]*[?.!]?\s*$", re.I,
)
_ARTICLE_DEAL_AMOUNT = re.compile(
    r"\b(?:mua lai|chuyen nhuong|thau tom|mua sam|ban lai|ky hop dong|dau tu)\b"
    r"[^?.!]{0,160}\b(?:voi gia|tri gia|gia bao nhieu|het bao nhieu|bao nhieu tien)\b"
)
_MARKET_OBSERVATION = re.compile(
    r"\b(?:gia co phieu|gia chung khoan|gia thi truong|gia dong cua|gia mo cua|"
    r"gia cao nhat|gia thap nhat|khoi luong giao dich|ohlc|macd|rsi|p [eb])\b"
)


def mixed_publisher_news_clause(question: str, task: QueryTask) -> str | None:
    """Recover one dated publisher clause from independent user requests."""
    if len(requested_media_sources(question)) != 1 or task.depends_on or task.missing_fields:
        return None
    question = _CITATION_TAIL.sub("", question)
    for boundary in _CLAUSE_JOIN.finditer(question):
        left, right = question[:boundary.start()].strip(), question[boundary.end():].strip()
        for news, market in ((left, right), (right, left)):
            if (
                not requested_media_sources(news) or requested_media_sources(market)
                or requires_market(news) or not requires_market(market)
            ):
                continue
            day = news_requested_day(news)
            if day and (
                task.time_scope.kind == "unspecified"
                or task.time_scope.kind == "date" and task.time_scope.date == day
            ):
                return news
    return None


def archived_evidence_lookup(question: str) -> bool:
    """A saved-source request with explicit answer fields can use the literal scope."""
    return bool(
        infer_news_mode(question, assume_news=True) == "snapshot"
        and coverage_requirements(question)
        and not _CROSS_EVENT.search(fold_text(question))
    )


def dated_archived_article_requested(question: str) -> bool:
    """Recognize an explicit dated article lookup scoped to the saved corpus."""
    return bool(
        _ARCHIVED_ARTICLE_REQUEST.match(fold_text(question))
        and news_requested_day(question)
        and infer_news_mode(question, assume_news=True) == "snapshot"
    )


def explicit_archive_facts(question: str) -> bool:
    return archived_evidence_lookup(question) and any(
        target in {"land_leased_area", "brand_valuation"} or target.startswith("insider_")
        for target in coverage_requirements(question)
    )


def _saved_milestone_history(question: str) -> bool:
    scope = named_news_scope(question)
    return bool(
        scope and scope.project and saved_only_news_requested(question)
        and {"planned_milestone", "observed_milestone"} <= set(coverage_requirements(question))
    )


def should_ground_news_request(question: str) -> bool:
    return bool(corporate_disclosure_requested(question) or saved_project_history(question)
                or _saved_milestone_history(question) or archived_evidence_lookup(question))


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


def _news_subjects(clause: str, context: Mapping) -> set[str]:
    wording = fold_text(clause)
    symbols = set(resolve_tickers(clause, user_query=True))
    literal_symbols = set(re.findall(r"(?<!\w)[A-Z][A-Z0-9&]{1,7}(?!\w)", clause))
    for item in context.get("entities", ()):
        ticker = item.get("ticker")
        if ticker and (ticker in literal_symbols or any(
            phrase != fold_text(ticker) and f" {phrase} " in f" {wording} "
            for alias in item.get("aliases", ()) if (phrase := fold_text(alias))
        )):
            symbols.add(ticker)
    return symbols


def split_news_time_scopes(
    question: str, context: Mapping, *, as_of: datetime, default_mode: str,
    ticker: str | None = None,
) -> QueryPlan | None:
    """Split a literal publication window from an independent status check."""
    if (len(question) > 2000 or context.get("selected_report") or requires_market(question)
            or classify_financial_intent(question) != "ordinary"):
        return None
    folded = fold_text(question)
    if (_SENSITIVE_OR_DEPENDENT.search(folded) or _DEPENDENT_NEWS.search(folded)
            or not _OLD_EVENT.search(folded) or not _CURRENT_EFFECT.search(folded)):
        return None
    for boundary in _NEWS_BOUNDARY.finditer(question):
        left = question[:boundary.start()].strip()
        right = question[boundary.end():].strip()
        for recent, prior in ((left, right), (right, left)):
            old_text, new_text = fold_text(prior), fold_text(recent)
            if not (
                _OLD_EVENT.search(old_text) and _CURRENT_EFFECT.search(old_text)
                and _RECENT_PUBLICATIONS.search(new_text) and not _OLD_EVENT.search(new_text)
                and not _CURRENT_EFFECT.search(new_text)
            ):
                continue
            recent_symbols, prior_symbols = _news_subjects(recent, context), _news_subjects(prior, context)
            if recent_symbols and prior_symbols and recent_symbols != prior_symbols:
                continue
            symbols = recent_symbols | prior_symbols
            if not symbols and ticker:
                symbols.add(ticker.upper())
            if not 1 <= len(symbols) <= 4 or (ticker and ticker.upper() not in symbols):
                continue
            try:
                parsed = plan_news_query(recent, context_as_of=as_of)
                scope = _fallback_time(recent, parsed)
            except (TypeError, ValueError, OverflowError):
                continue
            if not parsed.explicit_window or scope is None:
                continue
            if not timedelta() < parsed.window_end - parsed.window_start <= timedelta(days=31):
                continue
            configured = context.get("source_mode")
            requested = infer_news_mode(question, assume_news=True)
            pinned = bool(context.get("as_of") or context.get("snapshot_id"))
            if not pinned and configured not in {"saved", "snapshot"} and (
                explicit_web_news_requested(prior)
                or (saved_only_news_requested(prior) and explicit_web_news_requested(recent))
            ):
                # The specialized status lookup works over a saved corpus.
                # Leave incompatible per-clause source requests to the full planner.
                continue
            recent_mode = (
                "snapshot" if pinned or saved_only_news_requested(question)
                else configured if configured in {"saved", "snapshot", "live"}
                else requested or default_mode
            )
            entities = [
                EntityReference(mention=symbol, entity_id=symbol, ticker=symbol, provenance="verified_catalog")
                for symbol in sorted(symbols)
            ]
            return QueryPlan(action="execute", original_question=question, tasks=[
                QueryTask(
                    task_id="news_publications", service="news", operation="latest",
                    interpreted_question=recent, entities=entities, time_scope=scope,
                    constraints={"source_mode": recent_mode, "news_scope": "publication"},
                ),
                QueryTask(
                    task_id="news_prior_effective", service="news", operation="impact",
                    interpreted_question=prior, entities=entities, time_scope=scope,
                    constraints={"source_mode": "snapshot", "news_scope": "prior_effective"},
                ),
            ])
    return None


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
    explicit_project = saved_project_history(question)
    disclosure = corporate_disclosure_requested(question)
    dated_article = dated_archived_article_requested(question)
    dated_publisher = (
        len(requested_media_sources(question)) == 1 and news_requested_day(question) is not None
        and not _CROSS_EVENT.search(folded)
    )
    article_deal_amount = (
        dated_publisher and _ARTICLE_DEAL_AMOUNT.search(folded) and not _MARKET_OBSERVATION.search(folded)
    )
    if (
        len(question) > 2000
        or context.get("selected_report")
        or (requires_market(question) and not article_deal_amount)
        or classify_financial_intent(question) != "ordinary"
        or _SENSITIVE_OR_DEPENDENT.search(folded)
        or not (explicit_project or disclosure or dated_article or dated_publisher or _NEWS_REQUEST.search(folded)
                or saved_only_news_requested(question))
    ):
        return None
    intent = news_research_intent(question)
    if intent.compare_previous or intent.include_impact:
        return None
    symbols = _news_subjects(question, context)
    declared = set(_EXPLICIT_NEWS_SYMBOL.findall(question)) if (
        saved_only_news_requested(question) or infer_news_mode(question) == "snapshot"
    ) else set()
    candidates = symbols | declared
    if len(candidates) > 1 or (ticker and ticker.strip().upper() not in candidates):
        return None
    symbol = next(iter(candidates), None)
    configured = context.get("source_mode")
    requested_mode = infer_news_mode(question, assume_news=True)
    mode = (
        "snapshot" if context.get("as_of") or context.get("snapshot_id")
        or saved_only_news_requested(question)
        or dated_article
        or archived_evidence_lookup(question)
        else configured if configured in {"saved", "snapshot", "live"}
        else requested_mode or default_mode
    )
    project = explicit_project if mode != "live" and symbol and not _CROSS_EVENT.search(folded) else None
    if project and fold_text(project.partner) == fold_text(symbol):
        project = None
    try:
        parsed = plan_news_query(question, context_as_of=as_of, context_ticker=symbol)
        scope = _fallback_time(question, parsed)
    except (TypeError, ValueError, OverflowError):
        return None
    if scope is None:
        return None
    if symbol:
        entity = EntityReference(mention=symbol, entity_id=symbol if symbol in symbols else None, ticker=symbol)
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
            "evolution" if intent.mode == "evolution" or project
            else "verify" if _OWNERSHIP.search(folded) and "chua" in folded.split()
            else "latest"
        ),
        interpreted_question=question,
        entities=[entity],
        time_scope=scope,
        constraints={
            "source_mode": mode,
            "event": f"{project.project} với {project.partner}" if project else None,
        },
    )
    return QueryPlan(action="execute", original_question=question, tasks=[task])


def ground_disclosure_plan(plan: QueryPlan, literal: QueryPlan) -> QueryPlan:
    """Keep one confirmed issuer's related disclosure terms in one evidence search."""
    question = plan.original_question
    [combined] = literal.tasks
    archived = combined.constraints.source_mode in {"saved", "snapshot"}
    dividend_years = dividend_fiscal_years(question)
    event_history = archived and (
        disclosure_history_requested(question)
        or any(has_only_dividend_fiscal_year(question, year) for year in dividend_years)
        or combined.constraints.event and saved_project_history(question)
        or _saved_milestone_history(question)
    )
    archived_lookup = archived and archived_evidence_lookup(question)
    if (
        plan.action != "execute"
        or plan.services != ["news"]
        or not (event_history or archived_lookup
                or corporate_disclosure_requested(question) and coverage_requirements(question))
        or _CROSS_EVENT.search(fold_text(question))
        or len(dividend_years) > 1
    ):
        return plan
    [target] = combined.entities
    requirements = coverage_requirements(question)
    operations = {"latest", "verify", "evolution"}
    if requirements == ("merger_reason",):
        operations.add("impact")
    if archived and {"ownership_actual", "ownership_condition"} <= set(requirements):
        operations.update(("narrative", "impact"))
    if archived_lookup:
        operations.add("narrative")
    for task in plan.tasks:
        if (
            task.operation not in operations
            or task.constraints.compare_previous
            or task.constraints.exclude
            or task.constraints.refresh
            or any(entity.ticker and entity.ticker != target.ticker for entity in task.entities)
        ):
            return plan
    modes = {task.constraints.source_mode for task in plan.tasks} - {"auto"}
    requested_mode = infer_news_mode(question, assume_news=True)
    if len(modes) > 1 and not (event_history or (archived and requested_mode == "snapshot")):
        return plan
    if modes and combined.constraints.source_mode == "live" and not requested_mode:
        [source_mode] = modes
        combined.constraints.source_mode = source_mode
    dated = [
        task.time_scope for task in plan.tasks
        if task.time_scope.kind not in {"unspecified", "latest_available"}
    ]
    if not event_history and combined.time_scope.kind == "unspecified" and dated:
        if any(window != dated[0] for window in dated):
            return plan
        # Dates for a scheduled corporate action do not constrain when its
        # notice was published. Keep explicitly requested publication dates.
        if not dividend_time_is_event_schedule(question):
            combined.time_scope = dated[0]
    combined.task_id = plan.tasks[0].task_id
    return plan.model_copy(update={"tasks": [combined]})
