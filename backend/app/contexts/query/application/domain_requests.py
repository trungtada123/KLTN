"""Project confirmed task slots into domain requests without re-routing prose."""

from __future__ import annotations

import re
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.contexts.news.application.disclosure_intent import dividend_time_is_event_schedule
from app.contexts.news.application.event_scope import (
    asks_dividend_revision,
    has_only_dividend_fiscal_year,
    named_news_scope,
    saved_project_history,
)
from app.contexts.news.application.evidence_coverage import coverage_requirements, disclosure_history_requested
from app.contexts.news.application.planner import (
    news_compact_date_range,
    news_knowledge_boundary,
    news_knowledge_day,
    news_publication_month,
    news_relative_day,
    news_requested_day,
    news_rolling_hours,
    news_saved_reporting_quarter,
    news_search_focus,
    news_window_basis,
    resolve_tickers,
)
from app.contexts.news.application.search_focus import (
    bind_literal_subject,
    bind_named_event,
    bind_named_proposal,
    bind_partner_pair,
    bind_recent_topics,
    bind_scoped_event,
    bind_stake_transaction,
    fold_text,
    is_private_equity_offering,
    literal_event_focus,
    project_aliases,
)
from app.contexts.news.domain.models import NewsQuery, NewsQueryFocus
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID, requested_media_sources
from app.contexts.query.application.query_plan import QueryTask

VN = ZoneInfo("Asia/Ho_Chi_Minh")
_NAMED_EVOLUTION_LOOKBACK = timedelta(days=3 * 366)
_DISCLOSURE_LOOKBACK = timedelta(days=366)
_NEWS_REQUEST_LABELS = frozenset({"tin tuc", "tin moi", "tin moi nhat", "news", "latest news"})
_NEWS_BUSINESS_DIGEST_LABELS = frozenset({
    "tin kinh doanh", "tin tuc kinh doanh", "tin doanh nghiep", "tin tuc doanh nghiep",
    "business news", "company news", "corporate news",
})
_KNOWN_NEWS_PERSON_NAMES = ("Jensen Huang",)
_BRAND_RANKING_TERMS = re.compile(r"\b(?:vinh danh|xep hang|duoc xep|top|rank(?:ing|ed)?)\b")
_BRAND_RANKING_PROVIDERS = (
    ("Forbes Việt Nam", "Forbes"),
    ("Brand Finance",),
)


def news_request_from_task(
    task: QueryTask,
    *,
    as_of: datetime,
    snapshot_id: str | None = None,
    top_k: int = 8,
    require_literal_event: bool = False,
    literal_question: str | None = None,
) -> NewsQuery:
    """Source mode and calendar bounds come from slots, never another router."""
    if task.service != "news" or task.missing_fields or as_of.tzinfo is None:
        raise ValueError("News requires a confirmed task and aware source boundary")
    if task.operation == "lookup":
        task = task.model_copy(update={"operation": "latest"})
    window = task.time_scope
    news_scope = task.constraints.news_scope
    scope = (
        named_news_scope(literal_question)
        if literal_question and len(task.entities) == 1 and not task.unverified_hints
        else None
    )
    request_text = literal_question or task.interpreted_question
    asks_loan_amount = "loan_amount" in coverage_requirements(request_text)
    source_ids = requested_media_sources(request_text)
    scheduled_dividend = dividend_time_is_event_schedule(request_text)
    knowledge_day = news_knowledge_day(request_text)
    if knowledge_day:
        as_of = news_knowledge_boundary(knowledge_day, as_of)
    if (scheduled_dividend or knowledge_day) and window.kind in {
        "date", "date_range", "calendar_period", "relative",
    }:
        window = type(window)()
    if news_scope is None and window.kind != "comparison" and (
        compact_range := news_compact_date_range(request_text)
    ):
        window = type(window)(kind="date_range", start=compact_range[0], end=compact_range[1])
    hours = news_rolling_hours(request_text)
    requested_day = news_requested_day(request_text)
    requested_basis = news_window_basis(request_text, explicit=True)
    relative_day = news_relative_day(request_text, as_of)
    publication_month = news_publication_month(request_text)
    reporting_quarter = news_saved_reporting_quarter(request_text)
    explicit = False
    start = as_of - timedelta(days=7)
    end = as_of
    fiscal_year = scope.fiscal_year if scope else None
    fiscal_start = date(fiscal_year, 1, 1) if fiscal_year is not None else None
    fiscal_year_as_publication_window = (
        fiscal_start is not None and literal_question is not None
        and (
            window.kind == "date" and window.date == fiscal_start
            or window.kind in {"date_range", "calendar_period"}
            and window.start == fiscal_start and window.end == date(fiscal_start.year, 12, 31)
        )
        and has_only_dividend_fiscal_year(literal_question, fiscal_start.year)
    )
    if news_scope is not None:
        # Both tasks derive their boundary from the same confirmed calendar slots.
        # The prior task uses the start as an exclusive publication cutoff.
        if window.kind == "date":
            start = datetime.combine(window.date, time.min, VN).astimezone(UTC)
            end = min(start + timedelta(days=1), as_of)
        elif window.kind == "date_range":
            start = datetime.combine(window.start, time.min, VN).astimezone(UTC)
            end = min(datetime.combine(window.end + timedelta(days=1), time.min, VN).astimezone(UTC), as_of)
        elif window.kind == "rolling" and window.unit in {"hours", "calendar_days"}:
            duration = timedelta(hours=window.count) if window.unit == "hours" else timedelta(days=window.count)
            start = as_of - duration
        else:
            raise ValueError("Split News scope requires a confirmed publication window")
        requested_day = window.date if news_scope == "publication" and window.kind == "date" else None
        explicit = True
    elif hours is not None:
        # A model plan can preserve the number while changing the unit.
        start = as_of - timedelta(hours=hours)
        explicit = True
    elif (explicit_day := requested_day or relative_day) and requested_basis != "activity":
        start = datetime.combine(explicit_day, time.min, VN).astimezone(UTC)
        end = min(start + timedelta(days=1), as_of)
        explicit = True
    elif publication_month:
        first_day, last_day = publication_month
        start = datetime.combine(first_day, time.min, VN).astimezone(UTC)
        end = min(datetime.combine(last_day + timedelta(days=1), time.min, VN).astimezone(UTC), as_of)
        explicit = True
    elif fiscal_year_as_publication_window and fiscal_start is not None:
        start = min(datetime.combine(fiscal_start, time.min, VN).astimezone(UTC), as_of)
        explicit = True
    elif reporting_quarter and (
        window.kind in {"unspecified", "latest_available"}
        or (window.kind in {"date_range", "calendar_period"}
            and (window.start, window.end) == reporting_quarter)
    ):
        start = min(datetime.combine(reporting_quarter[0], time.min, VN).astimezone(UTC), as_of)
        explicit = True
    elif window.kind in {"date_range", "calendar_period"}:
        if not window.start or not window.end:
            raise ValueError("News date interval needs both boundaries")
        start = datetime.combine(window.start, time.min, VN).astimezone(UTC)
        end = min(
            datetime.combine(window.end + timedelta(days=1), time.min, VN).astimezone(UTC), as_of
        )
        explicit = True
    elif window.kind == "date":
        start = datetime.combine(window.date, time.min, VN).astimezone(UTC)
        end = min(start + timedelta(days=1), as_of)
        explicit = True
    elif window.kind == "comparison":
        dates = [interval.date or interval.start for interval in window.intervals]
        ends = [interval.date or interval.end for interval in window.intervals]
        start = datetime.combine(min(dates), time.min, VN).astimezone(UTC)
        end = min(
            datetime.combine(max(ends) + timedelta(days=1), time.min, VN).astimezone(UTC), as_of
        )
        explicit = True
    elif window.kind == "rolling":
        if window.unit not in {"calendar_days", "hours"} or not window.count:
            raise ValueError("News rolling windows require calendar days or hours")
        duration = (
            timedelta(hours=window.count) if window.unit == "hours" else timedelta(days=window.count)
        )
        start = as_of - duration
        explicit = True
    elif window.kind in {"unspecified", "latest_available"} and scope and (
        scope.fiscal_year or scope.action_year
    ):
        start_year = scope.action_year or scope.fiscal_year
        start = min(datetime.combine(date(start_year, 1, 1), time.min, VN), as_of)
        if scope.action_year:
            end = min(datetime.combine(date(start_year + 1, 1, 1), time.min, VN), as_of)
        # A fiscal year identifies the program; its disclosure/payment may be later.
        explicit = True
    elif window.kind == "unspecified" and task.operation == "verify":
        # A rumor has no confirmed event date. Use a bounded discovery horizon,
        # not an assertion that it occurred during the most recent week.
        start = as_of - timedelta(days=366)
    elif window.kind not in {"unspecified", "latest_available", "since_previous_read"}:
        raise ValueError("Unresolved News time window")
    mode = "live" if task.constraints.source_mode == "live" and not knowledge_day else "snapshot"
    if news_scope == "prior_effective":
        mode = "snapshot"
    if (
        mode == "snapshot" and window.kind in {"unspecified", "latest_available"} and not explicit
        and len(task.entities) == 1 and not task.unverified_hints
        and disclosure_history_requested(request_text)
    ):
        start = as_of - _DISCLOSURE_LOOKBACK
    if snapshot_id and mode == "live":
        raise ValueError("A pinned snapshot cannot update current web sources")
    subjects = [entity.ticker or entity.mention for entity in task.entities]
    # Generic channel labels emitted by the planner are request framing, not
    # an extra subject that every article must mention.
    request_labels = _NEWS_REQUEST_LABELS
    request_labels = request_labels | {
        label for source_id in source_ids
        for alias in (source_id, fold_text(SOURCE_BY_ID[source_id].name))
        for label in (alias, f"bao {alias}")
    }
    if task.operation == "latest" and subjects:
        request_labels = request_labels | _NEWS_BUSINESS_DIGEST_LABELS
        if any(re.search(rf"\b{label}\b", fold_text(request_text)) for label in _NEWS_BUSINESS_DIGEST_LABELS):
            request_labels = request_labels | {"kinh doanh", "doanh nghiep", "business", "company"}
    topics = [
        topic for topic in task.constraints.topics if fold_text(topic) not in request_labels
    ]
    event = task.constraints.event
    if event and fold_text(event) in request_labels:
        event = None
    if asks_loan_amount:
        literal_terms = f" {fold_text(request_text)} "
        topics = [topic for topic in topics if f" {fold_text(topic)} " in literal_terms]
        if event and f" {fold_text(event)} " not in literal_terms:
            event = None
    keywords = list(
        dict.fromkeys(
            [
                *subjects,
                *topics,
                *([event] if event else []),
                *task.unverified_hints,
            ]
        )
    )
    search_text = " ".join([task.interpreted_question, *task.unverified_hints])
    tickers = [entity.ticker for entity in task.entities if entity.ticker]
    if not tickers and len(task.entities) == 1 and literal_question and (
        is_private_equity_offering(literal_question)
    ):
        # An explicit catalog alias can survive a planner that left the ticker empty.
        mention = task.entities[0].mention
        if f" {fold_text(mention)} " in f" {fold_text(literal_question)} ":
            resolved = resolve_tickers(mention, user_query=True)
            if len(resolved) == 1:
                tickers = resolved
    focus = news_search_focus(search_text, tickers)
    brand_ranking_groups = ()
    if literal_question and mode == "snapshot" and len(tickers) >= 2 and not task.unverified_hints:
        literal = fold_text(literal_question)
        providers = tuple(
            group for group in _BRAND_RANKING_PROVIDERS
            if any(f" {fold_text(alias)} " in f" {literal} " for alias in group)
        )
        if len(providers) == 1 and "thuong hieu" in literal and _BRAND_RANKING_TERMS.search(literal):
            brand_ranking_groups = (
                ("thương hiệu", "brand"), ("vinh danh", "xếp hạng", "top", "ranked"),
                *providers,
            )
    project = (
        saved_project_history(literal_question)
        if literal_question and mode == "snapshot" and task.operation == "evolution"
        and len(tickers) == 1 and not task.unverified_hints else None
    )
    if require_literal_event and task.constraints.event:
        event = task.constraints.event
        if (
            task.operation != "verify"
            or f" {fold_text(event)} " not in f" {fold_text(search_text)} "
        ):
            raise ValueError("Literal News recovery needs an explicit event phrase")
        focus = literal_event_focus(event, topics, focus.subject_groups)
    elif project:
        search_queries = tuple(
            f'{tickers[0]} "{alias}" "{project.partner}"' for alias in project_aliases(project.project)
        )
        focus = replace(focus, event_anchors=(project.project, project.partner), search_queries=search_queries)
    elif brand_ranking_groups:
        focus = replace(focus, required_topic_groups=brand_ranking_groups, require_topic_passage=True)
    elif scope:
        focus = bind_scoped_event(
            focus, scope.label, project=scope.project, fiscal_year=scope.fiscal_year,
        )
        if scope.fiscal_year and mode == "live" and asks_dividend_revision(literal_question):
            event_query = focus.search_queries[-1]
            focus = replace(focus, search_queries=(
                f"{event_query} nghị quyết điều chỉnh phương án", *focus.search_queries,
            ))
    elif literal_question and not task.unverified_hints:
        issuer_aliases = tuple(entity.mention for entity in task.entities if entity.ticker)
        if task.operation == "latest" and len(task.entities) <= 1:
            focus = bind_named_proposal(
                focus, task.constraints.event, literal_question,
                task.entities[0].mention if task.entities else "",
            )
        if task.constraints.event and not focus.required_topic_groups:
            focus = bind_named_event(
                focus, task.constraints.event, literal_question, issuer_aliases,
            )
    if explicit and not focus.required_phrases and not focus.event_anchors and (
        literal_question and task.constraints.event and not task.unverified_hints
    ):
        # A literal equipment or product model is more selective than the issuer alone.
        identifiers = tuple(dict.fromkeys(re.findall(
            r"\b[A-Z]{2,8} [A-Z]{1,4}\d{2,5}\b", literal_question,
        )))
        if len(identifiers) == 1 and fold_text(identifiers[0]) in fold_text(task.constraints.event):
            subject = " ".join(group[0] for group in focus.subject_groups[:3])
            focus = replace(
                focus, event_anchors=identifiers,
                search_queries=(f'{subject} "{identifiers[0]}"'.strip(),),
            )
    if task.operation == "latest" and literal_question:
        if not task.unverified_hints:
            names = tuple(entity.mention for entity in task.entities)
            focus = bind_partner_pair(
                focus, literal_question, names,
            )
            focus = bind_stake_transaction(focus, literal_question, names)
        if (
            not task.unverified_hints and len(task.entities) == 1
            and not focus.subject_groups and not focus.required_phrases
        ):
            [entity] = task.entities
            if not entity.entity_id and not entity.ticker:
                focus = bind_literal_subject(
                    focus, entity.mention, literal_question, _KNOWN_NEWS_PERSON_NAMES,
                    topical=bool(topics or event),
                )
                if focus.required_phrases:
                    keywords = list(focus.required_phrases)
        issuer_aliases = tuple(
            alias for entity in task.entities for alias in (entity.mention, entity.ticker) if alias
        )
        focus = bind_recent_topics(
            focus,
            topics,
            literal_question,
            issuer_aliases,
            event=event if not task.unverified_hints else None,
        )
    if (
        not explicit and task.operation == "evolution" and not task.constraints.compare_previous
        and window.kind in {"unspecified", "latest_available"}
        and (scope or task.constraints.event or focus.event_anchors)
    ):
        start = as_of - _NAMED_EVOLUTION_LOOKBACK
    return NewsQuery(
        question=request_text if asks_loan_amount else task.interpreted_question,
        tickers=tickers,
        topics=topics,
        keywords=keywords,
        source_ids=source_ids,
        as_of=as_of,
        window_start=min(start, end),
        window_end=as_of if news_scope == "prior_effective" else end,
        explicit_window=explicit,
        window_basis=(
            "publication" if news_scope == "publication" else
            "activity" if news_scope == "prior_effective" else news_window_basis(request_text, explicit=explicit)
        ),
        requested_day=(
            None if news_scope == "prior_effective"
            else requested_day or (window.date if window.kind == "date" else None)
        ),
        mode=mode,
        snapshot_id=snapshot_id,
        top_k=top_k,
        include_background=news_scope != "publication",
        prior_publication_cutoff=min(start, as_of) if news_scope == "prior_effective" else None,
        request_operation=task.operation,
        compare_previous=task.constraints.compare_previous,
        unverified_hints=list(task.unverified_hints),
        search_focus=NewsQueryFocus(
            **{**asdict(focus), "verification": task.operation == "verify"},
        ),
    )


def financial_question_from_task(task: QueryTask) -> str:
    """Keep confirmed source constraints explicit at the existing worker boundary.

    This does not grant worker/session access or confirm an answer. The adapter
    still must bind the authorized registered document and check worker sources.
    """
    if task.service != "financial" or task.missing_fields:
        raise ValueError("Financial request is not confirmed")
    parts = [task.interpreted_question.rstrip(". ")]
    if task.entities:
        parts.append(
            "Doanh nghiệp: "
            + ", ".join(entity.ticker or entity.mention for entity in task.entities)
        )
    constraints = task.constraints
    for label, value in [
        ("Bảng được yêu cầu", constraints.table),
        ("Mục thuyết minh", constraints.section_ref),
        ("Cột được yêu cầu", constraints.column),
        ("Mã dòng", constraints.row_code),
        ("Đơn vị đầu ra", constraints.unit),
    ]:
        if value:
            parts.append(f"{label}: {value}")
    if constraints.scope != "unspecified":
        parts.append("Phạm vi: " + ("riêng" if constraints.scope == "separate" else "hợp nhất"))
    scope = task.time_scope
    if scope.date:
        parts.append("Ngày yêu cầu: " + scope.date.strftime("%d/%m/%Y"))
    if scope.start and scope.end:
        parts.append(f"Khoảng kỳ yêu cầu: {scope.start:%d/%m/%Y} đến {scope.end:%d/%m/%Y}")
    if scope.intervals:
        for interval in scope.intervals:
            parts.append(
                "Kỳ đối chiếu: "
                + (
                    interval.date.strftime("%d/%m/%Y")
                    if interval.date
                    else f"{interval.start:%d/%m/%Y} đến {interval.end:%d/%m/%Y}"
                )
            )
    if constraints.exclude:
        parts.append("Không dùng thay thế: " + "; ".join(constraints.exclude))
    return ". ".join(parts) + "."
